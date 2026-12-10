"""Testes de seguranca dos scripts SQL e HTMLs gerados.

Cobrem: escape de aspas, transacao com XACT_ABORT, trava contra IDs de regra
ja existentes, sequencia de IDs entre scripts da mesma execucao, soft delete
restrito a regra removida e JSON seguro dentro de <script>.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import config
from src.html_admin import generate_admin_html
from src.html_utils import json_for_script_tag
from src.menu_generator import CanonicalMenuGenerator
from src.organizational_privileges import OrganizationalPrivilegeGenerator, generate_delta_sql
from src.privilege_generator import PrivilegeGenerator
from src.report_privilege_generator import ReportPrivilegeGenerator
from src.sql_utils import (
    id_collision_guard,
    max_auto_rule_sequence,
    next_rule_sequence,
    reserve_rule_sequence,
    sql_literal,
)
from tests.test_privilege_sql import SCHEMA, build_report


def _sqlite_with_rules(*rule_ids):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE SYS_RULES (RL__ID TEXT, RL__CODIGO TEXT)")
    conn.executemany("INSERT INTO SYS_RULES VALUES (?, ?)", [(rid, f"R_{rid}") for rid in rule_ids])
    return conn


class SqlLiteralTest(unittest.TestCase):
    def test_escapes_single_quotes(self):
        self.assertEqual(sql_literal("NF D'AGUA"), "'NF D''AGUA'")

    def test_null_numbers_and_bool(self):
        self.assertEqual(sql_literal(None), "NULL")
        self.assertEqual(sql_literal(5), "5")
        self.assertEqual(sql_literal(True), "1")


class TransactionTest(unittest.TestCase):
    def assert_safe_transaction(self, sql):
        self.assertIn("SET XACT_ABORT ON;", sql)
        self.assertLess(sql.index("SET XACT_ABORT ON;"), sql.index("BEGIN TRANSACTION;"))
        self.assertIn("COMMIT TRANSACTION;", sql)

    def test_per_user_generator(self):
        sql = PrivilegeGenerator(build_report(), SCHEMA).generate_sql("P_TESTE")
        self.assert_safe_transaction(sql)

    def test_report_generator(self):
        report = build_report()
        report["menus"] = []
        sql = ReportPrivilegeGenerator([report], SCHEMA).generate_sql()
        self.assert_safe_transaction(sql)

    def test_menu_generator(self):
        sql = CanonicalMenuGenerator([build_report() | {"routines_summary": [{"routine": "MATA010", "module": "SIGACOM"}]}], {}).generate_sql()
        self.assert_safe_transaction(sql)

    def test_delta_generator(self):
        sql = generate_delta_sql({"rules": [], "deleted_bindings": []}, SCHEMA, "TESTE")
        self.assert_safe_transaction(sql)

    def test_organizational_generator(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch("src.organizational_privileges.OUTPUT_DIR", tmpdir):
            generator = OrganizationalPrivilegeGenerator([build_report()], SCHEMA, "TESTE", conn=None)
            generator.tier1_routines = {"MATA010"}
            generator._generate_sql()
            sql = Path(tmpdir, "TESTE_organizacional.sql").read_text(encoding="utf-8")
        self.assert_safe_transaction(sql)
        self.assertIn("IF EXISTS (SELECT 1 FROM SYS_RULES WHERE RL__ID IN ('A00001'))", sql)


class RuleIdSequenceTest(unittest.TestCase):
    def test_reads_alphanumeric_max_ignoring_non_sequence_ids(self):
        conn = _sqlite_with_rules("A00003", "A00012", "ADMIN1", "000077", "B99999")
        self.assertEqual(max_auto_rule_sequence(conn, "SYS_RULES", "RL__ID"), 12)

    def test_organizational_generator_continues_after_existing_rules(self):
        # Antes: int('A00012') falhava e o organizacional sempre comecava em A00001.
        conn = _sqlite_with_rules("A00012")
        with tempfile.TemporaryDirectory() as tmpdir, patch("src.organizational_privileges.OUTPUT_DIR", tmpdir):
            generator = OrganizationalPrivilegeGenerator([build_report()], SCHEMA, "TESTE", conn=conn)
            generator.tier1_routines = {"MATA010"}
            generator._generate_sql()
            sql = Path(tmpdir, "TESTE_organizacional.sql").read_text(encoding="utf-8")
        self.assertIn("'A00013'", sql)
        self.assertNotIn("'A00001'", sql)

    def test_per_user_scripts_in_same_run_get_distinct_ids(self):
        # Antes: todos os scripts do lote recebiam o mesmo ID (MAX do banco + 1).
        conn = _sqlite_with_rules("A00005")
        first = build_report() | {"_conn": conn}
        second = build_report() | {"_conn": conn, "user": "usr002", "user_id": "000002"}
        sql1 = PrivilegeGenerator(first, SCHEMA).generate_sql("P_UM")
        sql2 = PrivilegeGenerator(second, SCHEMA).generate_sql("P_DOIS")
        self.assertIn("VALUES ('A00006'", sql1)
        self.assertIn("VALUES ('A00007'", sql2)

    def test_report_rules_continue_after_reserved_ids(self):
        reserve_rule_sequence(20)
        self.assertEqual(next_rule_sequence(5), 21)
        self.assertEqual(next_rule_sequence(30), 31)

    def test_guard_aborts_when_planned_id_exists(self):
        lines = id_collision_guard("SYS_RULES", "RL__ID", ["A00013", "A00014", "A00013"])
        text = "\n".join(lines)
        self.assertIn("IF EXISTS (SELECT 1 FROM SYS_RULES WHERE RL__ID IN ('A00013', 'A00014'))", text)
        self.assertIn("THROW 50001", text)

    def test_guard_is_empty_without_new_ids(self):
        self.assertEqual(id_collision_guard("SYS_RULES", "RL__ID", []), [])


class DeltaSqlTest(unittest.TestCase):
    def _delta(self, inventory, conn=None):
        inventory.setdefault("rules", [])
        inventory.setdefault("deleted_bindings", [])
        return generate_delta_sql(inventory, SCHEMA, "TESTE", conn=conn)

    def test_soft_delete_by_rule_only_when_no_user(self):
        sql = self._delta({"deleted_bindings": [{"rule_name": "P_X", "rule_id": "A00004", "table": "SYS_RULES_USR_RULES"}]})
        self.assertIn("UPDATE SYS_RULES_USR_RULES SET D_E_L_E_T_ = '*' WHERE USR_RL_ID = 'A00004' AND D_E_L_E_T_ = ' ';", sql)
        self.assertNotIn("WHERE USER_ID", sql)

    def test_soft_delete_without_rule_id_is_skipped(self):
        sql = self._delta({"deleted_bindings": [{"rule_name": "P_X", "user_id": "000001"}]})
        self.assertNotIn("UPDATE SYS_RULES_USR_RULES", sql)
        self.assertIn("IGNORADO: vinculo sem rule_id", sql)

    def test_soft_delete_rejects_unknown_table(self):
        sql = self._delta({"deleted_bindings": [{"rule_name": "P_X", "rule_id": "A00004", "table": "SYS_USR; DROP TABLE X"}]})
        self.assertNotIn("UPDATE", sql)
        self.assertNotIn("DROP TABLE X;", sql.replace("-- IGNORADO", ""))

    def test_new_rules_start_after_inventory_and_database_ids(self):
        rules = [
            {"rule_id": "A00009", "rule_name": "P_EXISTE", "source": "EXISTENTE", "action": "MANTER", "users": [], "routines": []},
            {"rule_id": None, "rule_name": "P_NOVA", "source": "NOVO", "action": "CRIAR", "users": [], "routines": []},
        ]
        sql = self._delta({"rules": rules}, conn=_sqlite_with_rules("A00015"))
        self.assertIn("VALUES ('A00016', 'P_NOVA'", sql)
        self.assertIn("IF EXISTS (SELECT 1 FROM SYS_RULES WHERE RL__ID IN ('A00016'))", sql)

    def test_complement_is_idempotent_and_continues_item_numbering(self):
        rules = [{
            "rule_id": "A00002", "rule_name": "P_PARCIAL", "source": "EXISTENTE", "action": "COMPLEMENTAR",
            "users": [{"user_id": "000001", "login": "usr001"}],
            "routines": [{"routine": "MATA010", "description": "Produtos", "features": [
                {"feature": "Incluir", "access": "1", "menu_oper": 3, "status": "FALTANTE"},
            ]}],
        }]
        sql = self._delta({"rules": rules})
        self.assertIn("IF NOT EXISTS (SELECT 1 FROM SYS_RULES_USR_RULES WHERE USER_ID = '000001' AND USR_RL_ID = 'A00002'", sql)
        self.assertIn("IF NOT EXISTS (SELECT 1 FROM SYS_RULES_TRANSACT WHERE RL__ID = 'A00002' AND RL__ROTINA = 'MATA010'", sql)
        self.assertIn("(SELECT ISNULL(MAX(TRY_CAST(RL__ITEM AS INT)), 0) + 1 FROM SYS_RULES_FEATURES WHERE RL__ID = 'A00002')", sql)

    def test_complement_without_rule_id_is_skipped(self):
        rules = [{"rule_id": None, "rule_name": "P_X", "source": "EXISTENTE", "action": "COMPLEMENTAR",
                  "users": [{"user_id": "000001"}], "routines": []}]
        sql = self._delta({"rules": rules})
        self.assertIn("IGNORADO: regra para complementar sem rule_id", sql)
        self.assertNotIn("INSERT INTO SYS_RULES_USR_RULES", sql)

    def test_newlines_in_names_do_not_escape_sql_comments(self):
        rules = [{"rule_id": None, "rule_name": "P_X\nDROP TABLE SYS_RULES", "source": "NOVO", "action": "CRIAR",
                  "users": [], "routines": []}]
        sql = self._delta({"rules": rules})
        # O comentario fica numa linha so; a quebra so aparece dentro do literal '...'.
        self.assertIn("-- NOVA REGRA: P_X DROP TABLE SYS_RULES\n", sql)
        self.assertNotIn("\nDROP TABLE SYS_RULES\n", sql)


class HtmlSafetyTest(unittest.TestCase):
    def test_json_for_script_tag_cannot_close_the_tag(self):
        text = json_for_script_tag({"d": "</script><script>alert(1)</script>"})
        self.assertNotIn("</script>", text)
        self.assertEqual(json.loads(text)["d"], "</script><script>alert(1)</script>")

    def _admin_html(self, rules, next_rule_seq=None):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "admin.html")
            generate_admin_html({"rules": rules}, path, "TESTE", next_rule_seq=next_rule_seq)
            return Path(path).read_text(encoding="utf-8")

    def test_admin_next_rule_seq_uses_database_and_inventory(self):
        html = self._admin_html([{"rule_id": "A00030", "rule_name": "P_X"}], next_rule_seq=12)
        self.assertIn("const NEXT_RULE_SEQ=31;", html)
        html = self._admin_html([], next_rule_seq=12)
        self.assertIn("const NEXT_RULE_SEQ=12;", html)

    @unittest.skipUnless(shutil.which("node"), "node nao disponivel")
    def test_admin_generated_sql_escapes_quotes_and_uses_free_ids(self):
        rules = [{
            "rule_id": None, "rule_name": "P_D'AGUA", "rule_description": "", "source": "NOVO", "tier": "TIER3",
            "action": "CRIAR", "has_excess": False, "groups": [], "_marked_for_delete": False,
            "users": [{"user_id": "000001", "login": "usr001"}],
            "routines": [{"routine": "MATA010", "description": "NF D'AGUA", "features": [
                {"feature": "Incluir", "access": "1", "status": "FALTANTE"}]}],
        }]
        html = self._admin_html(rules, next_rule_seq=40)
        script = html.split("<script>", 1)[1].split("</script>", 1)[0]
        data = html.split('<script id="rules-data" type="application/json">', 1)[1].split("</script>", 1)[0]
        harness = (
            "const el={textContent:'',value:'',innerHTML:'',classList:{add(){},remove(){},toggle(){}}};"
            f"const document={{getElementById:(id)=>id==='rules-data'?{{textContent:{json.dumps(data)}}}:el,createElement:()=>el}};"
            "const window={};function setTimeout(){}\n"
            + script
            + "\ngenSQL();process.stdout.write(sqlCache);"
        )
        result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        sql = result.stdout
        self.assertIn("'P_D''AGUA'", sql)
        self.assertIn("'NF D''AGUA'", sql)
        self.assertIn("'A00040'", sql)
        self.assertNotIn("'A00001'", sql)
        self.assertIn("SET XACT_ABORT ON;", sql)
        self.assertIn("IF EXISTS (SELECT 1 FROM SYS_RULES WHERE RL__ID IN ('A00040'))", sql)


class ConfigLoadTest(unittest.TestCase):
    def test_corrupt_config_warns_and_keeps_defaults(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "config_user.json"
            path.write_text("{ isto nao e json", encoding="utf-8")
            with patch("src.config.CONFIG_USER_PATH", str(path)), patch("sys.stderr") as stderr:
                loaded = config.load_user_config()
            self.assertFalse(loaded)
            self.assertIn("config_user.json", config.CONFIG_LOAD_ERROR)
            self.assertTrue(stderr.write.called)
            config.CONFIG_LOAD_ERROR = None

    def test_save_after_corrupt_load_keeps_backup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "config_user.json"
            path.write_text("{ quebrado", encoding="utf-8")
            with patch("src.config.CONFIG_USER_PATH", str(path)), patch("sys.stderr"):
                config.load_user_config()
                config.save_user_config()
            self.assertEqual(Path(str(path) + ".bak").read_text(encoding="utf-8"), "{ quebrado")
            json.loads(path.read_text(encoding="utf-8"))

    def test_env_secrets_override_and_are_not_saved(self):
        original = (config.DB_CONFIG["password"], config.LLM_API_KEY)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                path = Path(tmpdir) / "config_user.json"
                env = {"POLPREV_DB_PASSWORD": "senha-env", "POLPREV_LLM_API_KEY": "chave-env"}
                with patch("src.config.CONFIG_USER_PATH", str(path)), patch.dict(os.environ, env):
                    config.load_user_config()
                    self.assertEqual(config.DB_CONFIG["password"], "senha-env")
                    self.assertEqual(config.LLM_API_KEY, "chave-env")
                    config.save_user_config()
                saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["db"]["password"], "")
            self.assertEqual(saved["llm_api_key"], "")
        finally:
            config.DB_CONFIG["password"], config.LLM_API_KEY = original


if __name__ == "__main__":
    unittest.main()

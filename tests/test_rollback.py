"""Scripts de desfazer (_rollback.sql) gerados junto de cada script."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.menu_generator import CanonicalMenuGenerator
from src.organizational_privileges import OrganizationalPrivilegeGenerator, generate_delta_sql
from src.privilege_generator import PrivilegeGenerator
from src.report_privilege_generator import ReportPrivilegeGenerator
from src.sql_utils import RollbackPlan, rollback_path_for
from tests.test_menu_generator import SCHEMA as MENU_SCHEMA, FakeCanonicalMenuGenerator, build_reports as build_menu_reports
from tests.test_privilege_sql import SCHEMA, build_report
from tests.test_report_privilege_generator import FakeReportPrivilegeGenerator, SCHEMA as REPORT_SCHEMA, build_report as build_menu_report


def executable_part(sql):
    """Linhas que nao sao comentario: o que de fato roda no SQL Server."""
    return [line for line in sql.splitlines() if line.strip() and not line.strip().startswith("--")]


class RollbackPlanTest(unittest.TestCase):
    def test_deletes_children_before_rule_and_guards_by_name(self):
        plan = RollbackPlan("teste")
        plan.add_new_rules([("A00013", "P_D'AGUA")], {
            "rules_pk": "RL__ID", "rules_name": "RL__CODIGO",
            "usr_rul": "USR_RL_ID", "fet_rul": "RL__ID", "trn_rul": "RL__ID",
        })
        sql = plan.render()
        self.assertIn("IF EXISTS (SELECT 1 FROM SYS_RULES WHERE RL__ID = 'A00013' AND RL__CODIGO <> 'P_D''AGUA')", sql)
        order = [sql.index(f"DELETE FROM {t} ") for t in ("SYS_RULES_USR_RULES", "SYS_RULES_FEATURES", "SYS_RULES_TRANSACT", "SYS_RULES WHERE")]
        self.assertEqual(order, sorted(order))
        self.assertLess(sql.index("THROW 50002"), sql.index("DELETE FROM"))
        self.assertIn("SET XACT_ABORT ON;", sql)

    def test_manual_section_is_fully_commented(self):
        plan = RollbackPlan("teste")
        plan.add_manual("Grupo *", ["DELETE FROM SYS_USR_GROUPS WHERE USR_ID = '000001' AND USR_GRUPO = '*';"])
        sql = plan.render()
        self.assertEqual(executable_part(sql), [])
        self.assertIn("-- DELETE FROM SYS_USR_GROUPS", sql)

    def test_rollback_path(self):
        self.assertEqual(rollback_path_for(os.path.join("output", "a_privileges.sql")), os.path.join("output", "a_privileges_rollback.sql"))


class GeneratorRollbackTest(unittest.TestCase):
    def test_per_user_rollback_file(self):
        generator = PrivilegeGenerator(build_report(), SCHEMA)
        sql = generator.generate_sql("P_TESTE")
        with tempfile.TemporaryDirectory() as tmpdir, patch("src.privilege_generator.OUTPUT_DIR", tmpdir):
            path = generator.save_sql(sql, "usr001_privileges.sql")
            rollback = Path(rollback_path_for(path)).read_text(encoding="utf-8")
        self.assertIn("DELETE FROM SYS_RULES WHERE RL__ID IN ('A00001');", rollback)
        self.assertIn("RL__CODIGO <> 'P_TESTE'", rollback)
        self.assertIn("-- DELETE FROM SYS_USR_GROUPS WHERE USR_ID = '000001' AND USR_GRUPO = '*';", rollback)

    def test_organizational_rollback_file(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch("src.organizational_privileges.OUTPUT_DIR", tmpdir):
            generator = OrganizationalPrivilegeGenerator([build_report()], SCHEMA, "TESTE", conn=None)
            generator.tier1_routines = {"MATA010"}
            generator._generate_sql()
            rollback = Path(tmpdir, "TESTE_organizacional_rollback.sql").read_text(encoding="utf-8")
        self.assertIn("DELETE FROM SYS_RULES_USR_RULES WHERE USR_RL_ID IN ('A00001');", rollback)
        self.assertIn("DELETE FROM SYS_RULES WHERE RL__ID IN ('A00001');", rollback)
        self.assertIn("RL__CODIGO <> 'P_TESTE'", rollback)

    def test_report_rollback_separates_new_and_updated_rules(self):
        generator = FakeReportPrivilegeGenerator([build_menu_report()], REPORT_SCHEMA)
        generator.generate_sql(existing_rule_ids={"REL_CTB": "A00005"})
        rollback = generator.rollback_sql
        executable = "\n".join(executable_part(rollback))
        self.assertIn("'A00001'", executable)
        self.assertNotIn("A00005", executable)
        self.assertIn("-- DELETE FROM SYS_RULES_TRANSACT WHERE RL__ID = 'A00005'", rollback)

    def test_delta_rollback(self):
        inventory = {
            "rules": [
                {"rule_id": None, "rule_name": "P_NOVA", "source": "NOVO", "action": "CRIAR", "users": [], "routines": []},
                {"rule_id": "A00002", "rule_name": "P_PARCIAL", "source": "EXISTENTE", "action": "COMPLEMENTAR",
                 "users": [{"user_id": "000001"}],
                 "routines": [{"routine": "MATA010", "features": [{"feature": "Incluir", "status": "FALTANTE"}]}]},
            ],
            "deleted_bindings": [{"rule_name": "P_VELHA", "rule_id": "A00004", "user_id": "000009"}],
        }
        _, rollback = generate_delta_sql(inventory, SCHEMA, "TESTE", return_rollback=True)
        executable = "\n".join(executable_part(rollback))
        self.assertIn("DELETE FROM SYS_RULES WHERE RL__ID IN ('A00005');", executable)
        self.assertNotIn("A00002", executable)
        self.assertIn("-- DELETE FROM SYS_RULES_FEATURES WHERE RL__ID = 'A00002' AND RL__ROTINA = 'MATA010' AND RL__DESMDEF IN ('Incluir');", rollback)
        self.assertIn("-- UPDATE SYS_RULES_USR_RULES SET D_E_L_E_T_ = ' ' WHERE USR_RL_ID = 'A00004' AND USER_ID = '000009' AND D_E_L_E_T_ = '*';", rollback)

    def test_delta_without_flag_keeps_returning_text(self):
        self.assertIsInstance(generate_delta_sql({"rules": []}, SCHEMA, "TESTE"), str)

    def test_menu_rollback(self):
        generator = FakeCanonicalMenuGenerator(build_menu_reports(), MENU_SCHEMA)
        generator.generate_sql(link_mode="replace")
        rollback = generator.rollback_sql
        executable = "\n".join(executable_part(rollback))
        com, fin = generator._hex_id("CANON_MENU_SIGACOM"), generator._hex_id("CANON_MENU_SIGAFIN")
        self.assertIn(f"DELETE FROM MPMENU_MENU WHERE M_ID IN ('{com}', '{fin}');", executable)
        self.assertIn("M_NAME <> 'SIGACOM_CANONICO'", executable)
        self.assertLess(executable.index("DELETE FROM MPMENU_I18N"), executable.index("DELETE FROM MPMENU_ITEM"))
        # 000001 ja tinha o modulo: volta ao menu anterior; 000002 nao tinha: vinculo removido.
        self.assertIn(f"UPDATE SYS_USR_MODULE SET USR_ARQMENU = 'STDMENU' WHERE USR_ID = '000001' AND USR_MODULO = 2 AND USR_ARQMENU = '{com}';", executable)
        self.assertIn(f"DELETE FROM SYS_USR_MODULE WHERE USR_ID = '000002' AND USR_MODULO = 2 AND USR_ARQMENU = '{com}';", executable)
        self.assertLess(executable.index("SYS_USR_MODULE"), executable.index("DELETE FROM MPMENU_MENU"))

    def test_menu_rollback_without_link_snapshot_is_manual(self):
        class NoSnapshot(FakeCanonicalMenuGenerator):
            def _load_user_menu_links(self, user_ids):
                return None

        generator = NoSnapshot(build_menu_reports(), MENU_SCHEMA)
        generator.generate_sql(link_mode="replace")
        executable = "\n".join(executable_part(generator.rollback_sql))
        self.assertNotIn("SYS_USR_MODULE", executable)
        self.assertIn("menu anterior de cada usuario", generator.rollback_sql)

if __name__ == "__main__":
    unittest.main()

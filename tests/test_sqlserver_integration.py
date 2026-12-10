"""Executa os scripts gerados num SQL Server de verdade.

Opt-in: so roda com POLPREV_IT_SERVER definido (ex.: "localhost" ou
"localhost,1433"). O teste cria um banco descartavel polprev_it_<aleatorio>,
com tabelas que reproduzem a estrutura do Protheus (tipos, defaults,
R_E_C_N_O_ identity e indices unicos), e apaga o banco no final. Nunca usa o
banco configurado no config_user.json.

Variaveis:
  POLPREV_IT_SERVER  servidor SQL Server (obrigatoria)
  POLPREV_IT_UID     usuario SQL (opcional; sem ela usa autenticacao do Windows)
  POLPREV_IT_PWD     senha SQL
  POLPREV_IT_DRIVER  driver ODBC (padrao: ODBC Driver 18 for SQL Server)
"""

import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

SERVER = os.environ.get("POLPREV_IT_SERVER", "").strip()

if SERVER:
    import pyodbc

from src.discovery import discover_columns_for_tables
from src.config import SCHEMA_TABLES
from src.menu_generator import CanonicalMenuGenerator
from src.organizational_privileges import OrganizationalPrivilegeGenerator, generate_delta_sql
from src.privilege_generator import PrivilegeGenerator
from src.report_privilege_generator import ReportPrivilegeGenerator
from tests.test_privilege_sql import build_report
from tests.test_report_privilege_generator import build_report as build_menu_report


def _v(n):
    return f"varchar({n}) NOT NULL DEFAULT ''"


def _f():
    return "float NOT NULL DEFAULT 0"


_PROTHEUS_TAIL = "D_E_L_E_T_ varchar(1) NOT NULL DEFAULT ' ', R_E_C_N_O_ bigint IDENTITY(1,1) PRIMARY KEY, R_E_C_D_E_L_ bigint NOT NULL DEFAULT 0"

# Estrutura lida de uma base Protheus (INFORMATION_SCHEMA + sys.indexes).
DDL = [
    f"CREATE TABLE SYS_RULES (RL__ID {_v(6)}, RL__CODIGO {_v(50)}, RL__DESCRI {_v(150)}, RL__CHKSUM {_v(40)}, {_PROTHEUS_TAIL})",
    "CREATE UNIQUE INDEX SYS_RULES_UNQ ON SYS_RULES (RL__ID, R_E_C_D_E_L_)",
    f"CREATE TABLE SYS_RULES_FEATURES (RL__ID {_v(6)}, RL__ROTINA {_v(128)}, RL__ITEM {_f()}, RL__ACESSO {_v(1)}, RL__MENUID {_v(40)}, "
    f"RL__CHKSUM {_v(40)}, RL__DESMDEF {_v(40)}, RL__MENUOPER {_f()}, RL__MENUDEF {_v(50)}, RL__RELATION {_v(40)}, {_PROTHEUS_TAIL})",
    f"CREATE TABLE SYS_RULES_TRANSACT (RL__ID {_v(6)}, RL__ROTINA {_v(128)}, RL__DESROT {_v(40)}, RL__ACESSO {_v(1)}, RL__CHKSUM {_v(40)}, {_PROTHEUS_TAIL})",
    f"CREATE TABLE SYS_RULES_USR_RULES (USER_ID {_v(6)}, USR_RL_ID {_v(6)}, USR_RL_CODIGO {_v(50)}, USR_RL_OWNER {_v(1)}, USR_RL_DTEXP {_v(8)}, "
    f"USR_RL_GRPEMP {_v(2)}, USR_RL_FILIAL {_v(12)}, USR_RL_CHKSUM {_v(40)}, {_PROTHEUS_TAIL})",
    f"CREATE TABLE SYS_RULES_GRP_RULES (GR__ID {_v(6)}, GR__RL_ID {_v(6)}, {_PROTHEUS_TAIL})",
    f"CREATE TABLE SYS_USR_GROUPS (USR_ID {_v(6)}, USR_GRUPO {_v(6)}, USR_CHKSUM {_v(40)}, USR_PRIORIZA {_v(1)}, {_PROTHEUS_TAIL})",
    "CREATE UNIQUE INDEX SYS_USR_GROUPS_UNQ ON SYS_USR_GROUPS (USR_ID, USR_GRUPO, R_E_C_D_E_L_)",
    f"CREATE TABLE SYS_USR_MODULE (USR_ID {_v(6)}, USR_ACESSO {_v(1)}, USR_MODULO {_f()}, USR_CODMOD {_v(10)}, USR_NIVEL {_f()}, "
    f"USR_CHKSUM {_v(40)}, USR_ARQMENU {_v(80)}, {_PROTHEUS_TAIL})",
    "CREATE UNIQUE INDEX SYS_USR_MODULE_UNQ ON SYS_USR_MODULE (USR_ID, USR_MODULO, R_E_C_D_E_L_)",
    f"CREATE TABLE MPMENU_MENU (M_ID {_v(32)}, M_NAME {_v(50)}, M_VERSION {_v(10)}, M_MODULE {_f()}, M_MD5_FILE {_v(32)}, M_DEFAULT {_v(1)}, "
    f"M_ARQMENU {_v(80)}, {_PROTHEUS_TAIL})",
    "CREATE UNIQUE INDEX MPMENU_MENU_UNQ ON MPMENU_MENU (M_ID, R_E_C_D_E_L_)",
    f"CREATE TABLE MPMENU_FUNCTION (F_ID {_v(32)}, F_FUNCTION {_v(128)}, F_DEFAULT {_v(1)}, {_PROTHEUS_TAIL})",
    "CREATE UNIQUE INDEX MPMENU_FUNCTION_UNQ ON MPMENU_FUNCTION (F_FUNCTION, R_E_C_D_E_L_)",
    f"CREATE TABLE MPMENU_ITEM (I_ID_MENU {_v(32)}, I_ID {_v(32)}, I_FATHER {_v(32)}, I_ORDER {_f()}, I_ITEMID {_v(32)}, I_TP_MENU {_v(1)}, "
    f"I_STATUS {_v(1)}, I_ID_FUNC {_v(32)}, I_RESNAME {_v(10)}, I_TYPE {_f()}, I_TABLES {_v(254)}, I_ACCESS {_v(10)}, I_OWNER {_v(10)}, "
    f"I_MODULE {_f()}, I_DEFAULT {_v(1)}, {_PROTHEUS_TAIL})",
    "CREATE UNIQUE INDEX MPMENU_ITEM_UNQ ON MPMENU_ITEM (I_ID_MENU, I_ID, R_E_C_D_E_L_)",
    f"CREATE TABLE MPMENU_I18N (N_PAREN_TP {_v(1)}, N_PAREN_ID {_v(32)}, N_LANG {_v(1)}, N_DESC {_v(250)}, N_DEFAULT {_v(1)}, {_PROTHEUS_TAIL})",
    "CREATE UNIQUE INDEX MPMENU_I18N_UNQ ON MPMENU_I18N (N_PAREN_TP, N_PAREN_ID, N_LANG, R_E_C_D_E_L_)",
]


def _conn_str(database):
    driver = os.environ.get("POLPREV_IT_DRIVER", "ODBC Driver 18 for SQL Server")
    parts = [f"DRIVER={{{driver}}}", f"SERVER={SERVER}", f"DATABASE={database}", "TrustServerCertificate=yes"]
    uid = os.environ.get("POLPREV_IT_UID")
    if uid:
        parts += [f"UID={uid}", f"PWD={os.environ.get('POLPREV_IT_PWD', '')}"]
    else:
        parts.append("Trusted_Connection=yes")
    return ";".join(parts) + ";"


@unittest.skipUnless(SERVER, "defina POLPREV_IT_SERVER para rodar os testes contra SQL Server")
class SqlServerScriptsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database = f"polprev_it_{uuid.uuid4().hex[:10]}"
        cls.master = pyodbc.connect(_conn_str("master"), autocommit=True)
        cls.master.execute(f"CREATE DATABASE [{cls.database}]")
        cls.conn = pyodbc.connect(_conn_str(cls.database), autocommit=True)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.master.execute(f"ALTER DATABASE [{cls.database}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE")
        cls.master.execute(f"DROP DATABASE [{cls.database}]")
        cls.master.close()

    def setUp(self):
        cursor = self.conn.cursor()
        tables = [row[0] for row in cursor.execute("SELECT name FROM sys.tables").fetchall()]
        for table in tables:
            cursor.execute(f"DROP TABLE [{table}]")
        for statement in DDL:
            cursor.execute(statement)
        self.schema = discover_columns_for_tables(SCHEMA_TABLES, self.conn)

    # ---------------------------------------------------------------- helpers
    def run_script(self, sql):
        """Executa o script inteiro (um batch). Retorna a mensagem de erro ou None."""
        cursor = self.conn.cursor()
        try:
            cursor.execute(sql)
            while cursor.nextset():
                pass
        except pyodbc.Error as exc:
            return str(exc)
        finally:
            if self.conn.execute("SELECT @@TRANCOUNT").fetchone()[0]:
                self.conn.execute("ROLLBACK")
        return None

    def assert_runs(self, sql):
        error = self.run_script(sql)
        self.assertIsNone(error, error)

    def scalar(self, sql, *params):
        return self.conn.execute(sql, *params).fetchone()[0]

    def count(self, table, where="1=1", *params):
        return self.scalar(f"SELECT COUNT(*) FROM {table} WHERE {where}", *params)

    def seed_rule(self, rule_id, name):
        self.conn.execute("INSERT INTO SYS_RULES (RL__ID, RL__CODIGO) VALUES (?, ?)", rule_id, name)

    # ------------------------------------------------------------------ tests
    def test_per_user_script_rerun_and_rollback(self):
        self.seed_rule("A00012", "P_EXISTENTE")
        self.conn.execute("INSERT INTO SYS_USR_GROUPS (USR_ID, USR_GRUPO) VALUES ('000001', '*')")
        report = build_report() | {"_conn": self.conn}
        report["routines_summary"][0]["description"] = "NF D'AGUA"
        generator = PrivilegeGenerator(report, self.schema)
        sql = generator.generate_sql("P_TESTE")

        self.assert_runs(sql)
        self.assertEqual(self.scalar("SELECT RTRIM(RL__CODIGO) FROM SYS_RULES WHERE RL__ID = 'A00013'"), "P_TESTE")
        self.assertEqual(self.scalar("SELECT RTRIM(RL__DESROT) FROM SYS_RULES_TRANSACT WHERE RL__ID = 'A00013'"), "NF D'AGUA")
        self.assertEqual(self.count("SYS_RULES_FEATURES", "RL__ID = 'A00013'"), 1)
        self.assertEqual(self.count("SYS_USR_GROUPS"), 1, "grupo * ja existia: nao pode duplicar")

        error = self.run_script(sql)
        self.assertIn("50001", error or "", "segunda execucao deve ser barrada pela trava de IDs")
        self.assertEqual(self.count("SYS_RULES_FEATURES", "RL__ID = 'A00013'"), 1)

        self.assert_runs(generator.rollback_sql)
        self.assertEqual(self.count("SYS_RULES", "RL__ID = 'A00013'"), 0)
        self.assertEqual(self.count("SYS_RULES_FEATURES"), 0)
        self.assertEqual(self.count("SYS_RULES_TRANSACT"), 0)
        self.assertEqual(self.count("SYS_RULES", "RL__ID = 'A00012'"), 1)

    def test_stale_script_aborts_without_partial_writes(self):
        report = build_report() | {"_conn": self.conn}
        generator = PrivilegeGenerator(report, self.schema)
        sql = generator.generate_sql("P_TESTE")
        self.seed_rule("A00001", "P_OUTRA")  # alguem criou a regra depois da geracao

        error = self.run_script(sql)
        self.assertIn("50001", error or "")
        self.assertEqual(self.count("SYS_RULES_TRANSACT"), 0)
        self.assertEqual(self.count("SYS_RULES_FEATURES"), 0)
        self.assertEqual(self.count("SYS_USR_GROUPS"), 0)

        error = self.run_script(generator.rollback_sql)
        self.assertIn("50002", error or "", "rollback nao pode apagar a regra de outra pessoa")
        self.assertEqual(self.count("SYS_RULES", "RL__ID = 'A00001'"), 1)

    def test_organizational_script_and_rollback(self):
        self.seed_rule("A00040", "P_EXISTENTE")
        with tempfile.TemporaryDirectory() as tmpdir, patch("src.organizational_privileges.OUTPUT_DIR", tmpdir):
            generator = OrganizationalPrivilegeGenerator([build_report()], self.schema, "TESTE", conn=self.conn)
            generator.tier1_routines = {"MATA010"}
            generator._generate_sql()
            sql = Path(tmpdir, "TESTE_organizacional.sql").read_text(encoding="utf-8")
            rollback = Path(tmpdir, "TESTE_organizacional_rollback.sql").read_text(encoding="utf-8")

        self.assert_runs(sql)
        self.assertEqual(self.scalar("SELECT RTRIM(RL__CODIGO) FROM SYS_RULES WHERE RL__ID = 'A00041'"), "P_TESTE")
        self.assertEqual(self.count("SYS_RULES_USR_RULES", "USR_RL_ID = 'A00041' AND USER_ID = '000001'"), 1)
        self.assert_runs(rollback)
        self.assertEqual(self.count("SYS_RULES"), 1)
        self.assertEqual(self.count("SYS_RULES_USR_RULES"), 0)

    def test_report_script_is_idempotent_when_regenerated(self):
        self.seed_rule("A00003", "P_EXISTENTE")
        generator = ReportPrivilegeGenerator([build_menu_report()], self.schema, conn=self.conn)
        self.assert_runs(generator.generate_sql())
        rules_after_first = self.count("SYS_RULES")
        transacts_after_first = self.count("SYS_RULES_TRANSACT")
        links_after_first = self.count("SYS_RULES_USR_RULES")
        self.assertGreater(transacts_after_first, 0)

        # Nova geracao le as regras REL_ criadas e entra no modo "Atualizar".
        again = ReportPrivilegeGenerator([build_menu_report()], self.schema, conn=self.conn)
        self.assert_runs(again.generate_sql())
        self.assertEqual(self.count("SYS_RULES"), rules_after_first)
        self.assertEqual(self.count("SYS_RULES_TRANSACT"), transacts_after_first)
        self.assertEqual(self.count("SYS_RULES_USR_RULES"), links_after_first)

    def test_delta_complement_soft_delete_and_rerun(self):
        self.seed_rule("A00002", "P_PARCIAL")
        self.seed_rule("A00004", "P_VELHA")
        self.seed_rule("A00007", "P_MANTIDA")
        for item in (1, 2, 3):
            self.conn.execute("INSERT INTO SYS_RULES_FEATURES (RL__ID, RL__ROTINA, RL__ITEM, RL__DESMDEF, RL__ACESSO) VALUES ('A00002', 'MATA010', ?, 'Visualizar', '1')", item)
        self.conn.execute("INSERT INTO SYS_RULES_TRANSACT (RL__ID, RL__ROTINA, RL__ACESSO) VALUES ('A00002', 'MATA010', '1')")
        self.conn.execute("INSERT INTO SYS_RULES_USR_RULES (USER_ID, USR_RL_ID) VALUES ('000009', 'A00004'), ('000009', 'A00007'), ('000001', 'A00002')")
        inventory = {
            "rules": [
                {"rule_id": None, "rule_name": "P_NOVA", "rule_description": "Nova", "source": "NOVO", "action": "CRIAR",
                 "users": [{"user_id": "000005"}],
                 "routines": [{"routine": "FINA010", "description": "Titulos", "features": [{"feature": "Incluir", "access": "1", "menu_oper": 3}]}]},
                {"rule_id": "A00002", "rule_name": "P_PARCIAL", "source": "EXISTENTE", "action": "COMPLEMENTAR",
                 "users": [{"user_id": "000001"}, {"user_id": "000002"}],
                 "routines": [{"routine": "MATA010", "description": "Produtos",
                               "features": [{"feature": "Incluir", "access": "1", "menu_oper": 3, "status": "FALTANTE"}]}]},
            ],
            "deleted_bindings": [{"rule_name": "P_VELHA", "rule_id": "A00004", "user_id": "000009"}],
        }
        sql, rollback = generate_delta_sql(inventory, self.schema, "TESTE", conn=self.conn, return_rollback=True)
        self.assert_runs(sql)

        self.assertEqual(self.scalar("SELECT RTRIM(RL__CODIGO) FROM SYS_RULES WHERE RL__ID = 'A00008'"), "P_NOVA")
        self.assertEqual(self.scalar("SELECT RL__ITEM FROM SYS_RULES_FEATURES WHERE RL__ID = 'A00002' AND RL__DESMDEF = 'Incluir'"), 4)
        self.assertEqual(self.count("SYS_RULES_TRANSACT", "RL__ID = 'A00002'"), 1, "rotina ja estava na regra")
        self.assertEqual(self.count("SYS_RULES_USR_RULES", "USR_RL_ID = 'A00002'"), 2, "000001 ja estava vinculado")
        self.assertEqual(self.count("SYS_RULES_USR_RULES", "USER_ID = '000009' AND D_E_L_E_T_ = '*'"), 1)
        self.assertEqual(self.count("SYS_RULES_USR_RULES", "USR_RL_ID = 'A00007' AND D_E_L_E_T_ = ' '"), 1, "outro vinculo do usuario foi mantido")

        self.assert_runs(rollback)
        self.assertEqual(self.count("SYS_RULES", "RL__ID = 'A00008'"), 0)
        self.assertEqual(self.count("SYS_RULES", "RL__ID IN ('A00002', 'A00004', 'A00007')"), 3)

        # Rodar um delta novo com o mesmo inventario nao duplica complementos.
        sql_again = generate_delta_sql(inventory | {"rules": inventory["rules"][1:]}, self.schema, "TESTE", conn=self.conn)
        features_before = self.count("SYS_RULES_FEATURES", "RL__ID = 'A00002'")
        self.assert_runs(sql_again)
        self.assertEqual(self.count("SYS_RULES_FEATURES", "RL__ID = 'A00002'"), features_before)
        self.assertEqual(self.count("SYS_RULES_USR_RULES", "USR_RL_ID = 'A00002'"), 2)

    def seed_standard_menu(self):
        """Menu padrao SIGACOM com MATA010 (traduzida) e usuarios 000001 (com o modulo) e 000002 (sem)."""
        c = self.conn
        c.execute("INSERT INTO MPMENU_MENU (M_ID, M_NAME, M_VERSION, M_MODULE, M_DEFAULT) VALUES ('STDMENU', 'SIGACOM', '10.1', 2, '1')")
        c.execute("INSERT INTO MPMENU_FUNCTION (F_ID, F_FUNCTION, F_DEFAULT) VALUES ('STDF010', 'MATA010', '1')")
        c.execute("INSERT INTO MPMENU_ITEM (I_ID_MENU, I_ID, I_FATHER, I_ORDER, I_TP_MENU, I_STATUS, I_ID_FUNC, I_TYPE, I_TABLES, I_ACCESS, I_OWNER, I_MODULE, I_DEFAULT) "
                  "VALUES ('STDMENU', 'STDI010', 'STDMENU', 1, '2', '1', 'STDF010', 1, 'SB1', 'xxxxxxxxxx', '5', 2, '1')")
        for lang, desc in (("1", "Produtos"), ("2", "Productos"), ("3", "Products")):
            c.execute("INSERT INTO MPMENU_I18N (N_PAREN_TP, N_PAREN_ID, N_LANG, N_DESC, N_DEFAULT) VALUES ('2', 'STDI010', ?, ?, '1')", lang, desc)
        c.execute("INSERT INTO SYS_USR_MODULE (USR_ID, USR_MODULO, USR_CODMOD, USR_ACESSO, USR_NIVEL, USR_ARQMENU) "
                  "VALUES ('000001', 2, 'SIGACOM', 'T', 5, 'STDMENU')")

    def canonical_reports(self):
        return [
            {"user": "usr001", "user_id": "000001", "routines_summary": [
                {"routine": "MATA010", "description": "", "module": "SIGACOM"},
                {"routine": "U_XCOMPRA", "description": "Compra especial", "module": "SIGACOM"},
            ]},
            {"user": "usr002", "user_id": "000002", "routines_summary": [
                {"routine": "MATA010", "description": "", "module": "SIGACOM"},
                {"routine": "XPTO", "description": "Sem modulo conhecido", "module": "SIGAXYZ"},
            ]},
        ]

    def test_canonical_menu_replace_mode_and_rollback(self):
        self.seed_standard_menu()
        generator = CanonicalMenuGenerator(self.canonical_reports(), self.schema, conn=self.conn)
        sql = generator.generate_sql(link_mode="replace")
        self.assertEqual(generator.skipped_modules, ["SIGAXYZ"])
        self.assert_runs(sql)

        menu_id = self.scalar("SELECT M_ID FROM MPMENU_MENU WHERE M_NAME = 'SIGACOM_CANONICO'")
        self.assertEqual(self.scalar("SELECT M_MODULE FROM MPMENU_MENU WHERE M_ID = ?", menu_id), 2)
        self.assertEqual(self.scalar("SELECT RTRIM(M_DEFAULT) + '|' + RTRIM(M_VERSION) FROM MPMENU_MENU WHERE M_ID = ?", menu_id), "2|10.1")
        self.assertEqual(self.count("MPMENU_I18N", "N_PAREN_TP = '1' AND N_PAREN_ID = ?", menu_id), 1)
        folder = self.conn.execute("SELECT I_ID FROM MPMENU_ITEM WHERE I_ID_MENU = ? AND I_FATHER = ? AND I_TP_MENU = '1'", menu_id, menu_id).fetchall()
        self.assertEqual(len(folder), 1, "uma pasta raiz pendurada no menu")
        folder_id = folder[0][0]
        self.assertEqual(self.count("MPMENU_ITEM", "I_ID_MENU = ? AND I_FATHER = ? AND I_TP_MENU = '2'", menu_id, folder_id), 2)

        # MATA010 reaproveita a funcao e copia atributos e traducoes do item padrao.
        row = self.conn.execute(
            "SELECT I_ID, I_ID_FUNC, RTRIM(I_TABLES), RTRIM(I_OWNER), I_MODULE FROM MPMENU_ITEM WHERE I_ID_MENU = ? AND I_ID_FUNC = 'STDF010'", menu_id
        ).fetchone()
        self.assertEqual(tuple(row[1:]), ("STDF010", "SB1", "5", 2))
        descs = [r[0] for r in self.conn.execute("SELECT RTRIM(N_DESC) FROM MPMENU_I18N WHERE N_PAREN_ID = ? ORDER BY N_LANG", row[0]).fetchall()]
        self.assertEqual(descs, ["Produtos", "Productos", "Products"])

        # U_XCOMPRA nao existia: cria a funcao e usa valores neutros.
        self.assertEqual(self.count("MPMENU_FUNCTION", "F_FUNCTION = 'U_XCOMPRA'"), 1)
        self.assertEqual(self.scalar(
            "SELECT RTRIM(n.N_DESC) FROM MPMENU_I18N n JOIN MPMENU_ITEM i ON i.I_ID = n.N_PAREN_ID JOIN MPMENU_FUNCTION f ON f.F_ID = i.I_ID_FUNC "
            "WHERE f.F_FUNCTION = 'U_XCOMPRA' AND n.N_LANG = '3'"), "Compra especial")

        # replace: 000001 passa a usar o menu canonico; 000002 ganha o modulo.
        self.assertEqual(self.scalar("SELECT RTRIM(USR_ARQMENU) FROM SYS_USR_MODULE WHERE USR_ID = '000001'"), menu_id)
        self.assertEqual(self.scalar("SELECT RTRIM(USR_CODMOD) + '|' + RTRIM(USR_ARQMENU) FROM SYS_USR_MODULE WHERE USR_ID = '000002'"),
                         f"SIGACOM|{menu_id}")
        self.assertEqual(self.count("SYS_USR_MODULE"), 2)

        error = self.run_script(sql)
        self.assertIn("50001", error or "", "segunda execucao deve ser barrada")

        self.assert_runs(generator.rollback_sql)
        self.assertEqual(self.scalar("SELECT RTRIM(USR_ARQMENU) FROM SYS_USR_MODULE WHERE USR_ID = '000001'"), "STDMENU")
        self.assertEqual(self.count("SYS_USR_MODULE"), 1)
        self.assertEqual(self.count("MPMENU_MENU"), 1)
        self.assertEqual(self.count("MPMENU_ITEM"), 1)
        self.assertEqual(self.count("MPMENU_I18N"), 3)
        self.assertEqual(self.count("MPMENU_FUNCTION"), 1)

    def test_canonical_menu_add_mode_keeps_existing_links(self):
        self.seed_standard_menu()
        generator = CanonicalMenuGenerator(self.canonical_reports(), self.schema, conn=self.conn)
        self.assert_runs(generator.generate_sql(link_mode="add"))
        self.assertEqual(self.scalar("SELECT RTRIM(USR_ARQMENU) FROM SYS_USR_MODULE WHERE USR_ID = '000001'"), "STDMENU")
        self.assertEqual(self.count("SYS_USR_MODULE", "USR_ID = '000002'"), 1)
        self.assert_runs(generator.rollback_sql)
        self.assertEqual(self.count("SYS_USR_MODULE"), 1)
        self.assertEqual(self.count("MPMENU_MENU"), 1)

if __name__ == "__main__":
    unittest.main()

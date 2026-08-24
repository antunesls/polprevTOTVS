import unittest

from src.report_privilege_generator import (
    ReportPrivilegeGenerator,
    collect_report_routines,
    extract_report_routines,
)


SCHEMA = {
    "SYS_RULES": [
        {"COLUMN_NAME": "RL__ID", "CHARACTER_MAXIMUM_LENGTH": None},
        {"COLUMN_NAME": "RL__CODIGO", "CHARACTER_MAXIMUM_LENGTH": 10},
        {"COLUMN_NAME": "RL__DESCRI", "CHARACTER_MAXIMUM_LENGTH": 60},
        {"COLUMN_NAME": "RUL_TYPE", "CHARACTER_MAXIMUM_LENGTH": 1},
    ],
    "SYS_RULES_TRANSACT": [
        {"COLUMN_NAME": "RL__ID", "CHARACTER_MAXIMUM_LENGTH": None},
        {"COLUMN_NAME": "RL__ROTINA", "CHARACTER_MAXIMUM_LENGTH": 10},
        {"COLUMN_NAME": "RL__DESROT", "CHARACTER_MAXIMUM_LENGTH": 40},
        {"COLUMN_NAME": "RL__ACESSO", "CHARACTER_MAXIMUM_LENGTH": 1},
        {"COLUMN_NAME": "RL__CHKSUM", "CHARACTER_MAXIMUM_LENGTH": 32},
        {"COLUMN_NAME": "D_E_L_E_T_", "CHARACTER_MAXIMUM_LENGTH": 1},
    ],
    "SYS_RULES_USR_RULES": [
        {"COLUMN_NAME": "USER_ID", "CHARACTER_MAXIMUM_LENGTH": None},
        {"COLUMN_NAME": "USR_RL_ID", "CHARACTER_MAXIMUM_LENGTH": None},
    ],
}


def build_report(user="usr001", user_id="000001"):
    return {
        "user": user,
        "user_id": user_id,
        "menus": [
            {
                "menu_name": "SIGACTB",
                "items": [
                    {"item_id": "1", "father_id": None, "function_code": "", "description": "Cadastros", "tp_menu": "1"},
                    {"item_id": "2", "father_id": None, "function_code": "", "description": "&Relatórios", "tp_menu": "1"},
                    {"item_id": "3", "father_id": "2", "function_code": "CTBA010", "description": "Cadastro em pasta relatorio", "tp_menu": "2"},
                    {"item_id": "4", "father_id": "1", "function_code": "CTBR010", "description": "Plano de Contas", "tp_menu": "2"},
                    {"item_id": "5", "father_id": "1", "function_code": "CTBA020", "description": "Centro de Custo", "tp_menu": "2"},
                    {"item_id": "6", "father_id": None, "function_code": "FINR355", "description": "Relatorio Financeiro", "tp_menu": "2"},
                ],
            }
        ],
    }


class FakeReportPrivilegeGenerator(ReportPrivilegeGenerator):
    def _get_max_auto_rule_sequence(self):
        return 1


class ReportPrivilegeGeneratorTest(unittest.TestCase):
    def test_collect_report_routines_uses_reports_folder_and_r_prefix(self):
        routines = collect_report_routines(build_report())

        codes = sorted(item["routine"] for item in routines)

        self.assertEqual(["CTBA010", "CTBR010", "FINR355"], codes)

    def test_collect_report_routines_returns_empty_without_menus(self):
        report = {
            "user": "JOAO",
            "user_id": "000001",
            "menus": [],
            "routines_summary": [
                {"routine": "MATA103", "description": "Documento de Entrada"},
                {"routine": "MATR120", "description": "Relacao de Notas"},
            ],
        }

        routines = collect_report_routines(report)

        self.assertEqual(routines, [])

    def test_extract_report_routines_partitions_summary_and_annotates(self):
        report = {
            "user": "JOAO",
            "user_id": "000001",
            "menus": [],
            "total_routines": 3,
            "routines_summary": [
                {"routine": "MATA103", "description": "Documento de Entrada", "features": {"Incluir": {"access_raw": "1"}}},
                {"routine": "MATR120", "description": "Relacao de Notas", "features": {"Visualizar": {"access_raw": "1"}}},
                {"routine": "MATR240", "description": "Onde e Usado", "features": {"Visualizar": {"access_raw": "1"}}},
            ],
            "_telemetry_source": {"enabled": True, "routines_count": 3},
        }

        filtered, removed = extract_report_routines([report], report_routine_codes={"MATR120", "MATR240"})

        self.assertEqual(removed, 2)
        self.assertEqual(report["total_routines"], 3)
        self.assertEqual(len(report["routines_summary"]), 3)

        filtered_report = filtered[0]
        self.assertIsNot(filtered_report, report)
        self.assertEqual([r["routine"] for r in filtered_report["routines_summary"]], ["MATA103"])
        self.assertEqual(filtered_report["total_routines"], 1)
        self.assertEqual(filtered_report["_telemetry_source"]["report_routines_removed"], 2)
        self.assertEqual(filtered_report["_telemetry_source"]["routines_count"], 1)

    def test_extract_report_routines_keeps_reports_without_report_routines(self):
        report = {
            "user": "MARIA",
            "menus": [],
            "routines_summary": [{"routine": "MATA103", "description": "Documento de Entrada"}],
            "_telemetry_source": {"enabled": True, "routines_count": 1},
        }

        filtered, removed = extract_report_routines([report])

        self.assertEqual(removed, 0)
        self.assertEqual([r["routine"] for r in filtered[0]["routines_summary"]], ["MATA103"])
        self.assertNotIn("report_routines_removed", filtered[0]["_telemetry_source"])

    def test_extract_report_routines_handles_report_without_telemetry_source(self):
        report = {
            "user": "PEDRO",
            "menus": [{"menu_name": "SIGACOM", "items": []}],
            "routines_summary": [{"routine": "MATR120", "description": "Relacao"}],
        }

        filtered, removed = extract_report_routines([report], report_routine_codes={"MATR120"})

        self.assertEqual(removed, 1)
        self.assertEqual(filtered[0]["routines_summary"], [])
        self.assertEqual(filtered[0]["total_routines"], 0)

    def test_build_catalog_groups_by_first_three_function_letters_and_users(self):
        report_one = build_report("usr001", "000001")
        report_two = build_report("usr002", "000002")
        report_two["menus"][0]["items"].append(
            {"item_id": "7", "father_id": None, "function_code": "MATR400", "description": "Onde e Usado", "tp_menu": "2"}
        )
        generator = FakeReportPrivilegeGenerator([report_one, report_two], SCHEMA)

        catalog = generator.build_catalog()

        self.assertEqual(["CTB", "FIN", "MAT"], sorted(catalog.keys()))
        self.assertEqual(["000001", "000002"], catalog["CTB"]["user_ids"])
        self.assertEqual(["CTBA010", "CTBR010"], sorted(catalog["CTB"]["routines"].keys()))
        self.assertEqual(["MATR400"], sorted(catalog["MAT"]["routines"].keys()))

    def test_build_catalog_groups_reports_by_menu_module_not_function_prefix(self):
        report = {
            "user": "usr001",
            "user_id": "000001",
            "menus": [
                {
                    "menu_name": "COMPRAS_COMPRAS",
                    "module": "SIGACOM",
                    "items": [
                        {"item_id": "1", "father_id": None, "function_code": "", "description": "Relatorios", "tp_menu": "1"},
                        {"item_id": "2", "father_id": "1", "function_code": "MATR080", "description": "Relacao das NFs", "tp_menu": "2"},
                    ],
                }
            ],
        }
        generator = FakeReportPrivilegeGenerator([report], SCHEMA)

        catalog = generator.build_catalog()

        self.assertEqual(["COM"], sorted(catalog.keys()))
        self.assertEqual(["MATR080"], sorted(catalog["COM"]["routines"].keys()))

    def test_generate_sql_uses_short_module_code_for_rule_name(self):
        report = {
            "user": "usr001",
            "user_id": "000001",
            "menus": [
                {
                    "menu_name": "COMPRAS_COMPRAS",
                    "module": "SIGACOM",
                    "items": [
                        {"item_id": "1", "father_id": None, "function_code": "MATR080", "description": "Relacao das NFs", "tp_menu": "2"},
                    ],
                }
            ],
        }
        generator = FakeReportPrivilegeGenerator([report], SCHEMA)

        sql = generator.generate_sql()

        self.assertIn("'REL_COM'", sql)
        self.assertNotIn("'REL_MAT'", sql)

    def test_generate_sql_creates_transact_only_rules_and_user_links(self):
        generator = FakeReportPrivilegeGenerator([build_report()], SCHEMA)

        sql = generator.generate_sql()

        self.assertIn("INSERT INTO SYS_RULES", sql)
        self.assertIn("'REL_CTB'", sql)
        self.assertIn("'REL_FIN'", sql)
        self.assertIn("INSERT INTO SYS_RULES_TRANSACT", sql)
        self.assertIn("'CTBR010'", sql)
        self.assertIn("'FINR355'", sql)
        self.assertIn("'1'", sql)
        self.assertIn("INSERT INTO SYS_RULES_USR_RULES", sql)
        self.assertIn("VALUES ('000001', 'A00001');", sql)
        self.assertNotIn("SYS_RULES_FEATURES", sql)

    def test_generate_sql_reuses_existing_rule_and_generates_delta_guards(self):
        generator = FakeReportPrivilegeGenerator([build_report()], SCHEMA)

        sql = generator.generate_sql(existing_rule_ids={"REL_CTB": "A00005"})

        ctb_section = sql.split("-- Modulo FIN", 1)[0]
        self.assertIn("-- Modulo CTB | Regra REL_CTB | Atualizar A00005", ctb_section)
        self.assertNotIn("VALUES ('A00005', 'REL_CTB'", ctb_section)
        self.assertIn("IF NOT EXISTS (SELECT 1 FROM SYS_RULES_TRANSACT WHERE RL__ID = 'A00005' AND RL__ROTINA = 'CTBR010' AND D_E_L_E_T_ = ' ')", ctb_section)
        self.assertIn("IF NOT EXISTS (SELECT 1 FROM SYS_RULES_USR_RULES WHERE USER_ID = '000001' AND USR_RL_ID = 'A00005')", ctb_section)
        self.assertIn("VALUES ('000001', 'A00005');", ctb_section)
        self.assertIn("VALUES ('A00001', 'REL_FIN'", sql)


if __name__ == "__main__":
    unittest.main()

import unittest

from src.report_privilege_generator import ReportPrivilegeGenerator, collect_report_routines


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


if __name__ == "__main__":
    unittest.main()

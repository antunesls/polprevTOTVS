import unittest

import run
from src.report_privilege_generator import collect_report_routines, extract_report_routines


def _menu_report(user="JOAO", user_id="000001"):
    # LERDA e um relatorio identificado APENAS pela pasta "Relatorios" (sem 'R' na 4a posicao)
    return {
        "user": user,
        "user_id": user_id,
        "menus": [
            {
                "menu_name": "SIGAEST",
                "module": "SIGAEST",
                "items": [
                    {"item_id": "1", "father_id": None, "function_code": "", "description": "Cadastros", "tp_menu": "1"},
                    {"item_id": "2", "father_id": None, "function_code": "", "description": "&Relatorios", "tp_menu": "1"},
                    {"item_id": "3", "father_id": "2", "function_code": "LERDA", "description": "Lista de Relatorios", "tp_menu": "2"},
                    {"item_id": "4", "father_id": "1", "function_code": "MATA010", "description": "Produtos", "tp_menu": "2"},
                ],
            }
        ],
    }


class MenuReportCatalogTest(unittest.TestCase):
    def test_menu_report_codes_includes_folder_and_prefix_reports(self):
        menu_reports = [_menu_report("JOAO", "000001")]

        codes = run._menu_report_codes(menu_reports)

        self.assertIn("LERDA", codes)
        self.assertNotIn("MATA010", codes)

    def test_extract_report_routines_for_tiers_prunes_folder_only_report(self):
        telemetry_report = {
            "user": "JOAO",
            "menus": [],
            "total_routines": 2,
            "routines_summary": [
                {"routine": "MATA010", "description": "Produtos"},
                {"routine": "LERDA", "description": "Lista de Relatorios"},
            ],
            "_telemetry_source": {"enabled": True, "routines_count": 2},
        }
        report_codes = {"LERDA"}

        filtered, removed = run._extract_report_routines_for_tiers([telemetry_report], report_routine_codes=report_codes)

        self.assertEqual(removed, 1)
        self.assertEqual([r["routine"] for r in filtered[0]["routines_summary"]], ["MATA010"])
        self.assertEqual(filtered[0]["_telemetry_source"]["report_routines_removed"], 1)

    def test_extract_uses_menus_when_no_external_codes(self):
        report = _menu_report("MARIA", "000002")
        report["routines_summary"] = [
            {"routine": "MATA010", "description": "Produtos"},
            {"routine": "LERDA", "description": "Lista de Relatorios"},
        ]

        filtered, removed = extract_report_routines([report])

        self.assertEqual(removed, 1)
        self.assertEqual([r["routine"] for r in filtered[0]["routines_summary"]], ["MATA010"])


if __name__ == "__main__":
    unittest.main()

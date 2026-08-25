import json
import tempfile
import unittest
from pathlib import Path

from src.telemetry_analyzer import (
    analyze_telemetry,
    build_reports_from_telemetry,
    filter_reports_by_telemetry,
    load_prometheus_metrics,
    normalize_routine_code,
)


class _FakeMapper:
    def __init__(self, users, descriptions=None):
        self.users = users
        self._users = {str(u["login"]).strip().lower(): u for u in users}
        self._descriptions = descriptions or {}

    def find_user(self, login):
        return self._users.get(str(login or "").strip().lower())

    def list_non_blocked_users(self):
        return list(self.users)

    def find_routine_description(self, routine):
        return self._descriptions.get(str(routine or "").strip().upper(), "")


class TelemetryAnalyzerTest(unittest.TestCase):
    def test_normalizes_routine_code_removing_parentheses_and_spaces(self):
        self.assertEqual(normalize_routine_code(" MATA103() "), "MATA103")

    def test_loads_prometheus_routine_and_user_metrics(self):
        content = """
# HELP protheus_routine_calls_total Total
protheus_routine_calls_total{branch="01",company="01",environment="OFICIAL",module="COM",routine="MATA103()"} 12.0
protheus_routine_user_calls_total{branch="01",company="01",environment="OFICIAL",module="COM",routine="MATA103()",user="JOAO",user_name="Joao Silva"} 5.0
protheus_routine_user_calls_total{branch="01",company="01",environment="OFICIAL",module="COM",routine="MATA103()",user="MARIA",user_name="Maria Souza"} 7.0
""".strip()

        with tempfile.TemporaryDirectory() as tmpdir:
            metrics_path = Path(tmpdir) / "metrics.txt"
            metrics_path.write_text(content, encoding="utf-8")

            metrics = load_prometheus_metrics(str(metrics_path))

        self.assertEqual(metrics["routine_totals"]["MATA103"]["calls"], 12)
        self.assertEqual(metrics["routine_users"]["MATA103"]["joao"]["calls"], 5)
        self.assertEqual(metrics["routine_users"]["MATA103"]["maria"]["user_name"], "Maria Souza")

    def test_analyzes_usage_against_effective_user_access(self):
        content = """
protheus_routine_calls_total{module="COM",routine="MATA103()"} 12.0
protheus_routine_calls_total{module="COM",routine="MATA999()"} 3.0
protheus_routine_user_calls_total{module="COM",routine="MATA103()",user="JOAO",user_name="Joao Silva"} 12.0
protheus_routine_user_calls_total{module="COM",routine="MATA999()",user="MARIA",user_name="Maria Souza"} 3.0
""".strip()
        reports = [
            {
                "user": "JOAO",
                "user_name": "Joao Silva",
                "user_depto": "COMERCIAL",
                "routines_summary": [
                    {"routine": "MATA103", "description": "Documento Entrada", "effective_access": "PERMITIDO"},
                    {"routine": "MATA010", "description": "Produtos", "effective_access": "PERMITIDO"},
                ],
            },
            {
                "user": "MARIA",
                "user_name": "Maria Souza",
                "user_depto": "FINANCEIRO",
                "routines_summary": [
                    {"routine": "MATA103", "description": "Documento Entrada", "effective_access": "NAO_PERMITIDO"},
                ],
            },
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            metrics_path = Path(tmpdir) / "metrics.txt"
            output_path = Path(tmpdir) / "analysis.json"
            metrics_path.write_text(content, encoding="utf-8")

            result = analyze_telemetry(str(metrics_path), reports=reports, output_json_path=str(output_path))

            saved = json.loads(output_path.read_text(encoding="utf-8"))

        self.assertEqual(result["summary"]["routines_used"], 2)
        self.assertEqual(result["top_routines"][0]["routine"], "MATA103")
        self.assertEqual(result["top_users_by_routine"]["MATA103"][0]["user"], "joao")
        self.assertEqual(result["unused_allowed_routines"][0]["routine"], "MATA010")
        self.assertEqual(result["used_without_effective_access"][0]["routine"], "MATA999")
        self.assertEqual(result["used_without_effective_access"][0]["user"], "maria")
        self.assertEqual(saved["summary"], result["summary"])

    def test_filters_reports_by_telemetry_before_rule_generation(self):
        reports = [
            {
                "user": "JOAO",
                "routines_summary": [
                    {"routine": "MATA103", "description": "Usada"},
                    {"routine": "MATA010", "description": "Sem uso"},
                ],
            }
        ]
        metrics = {
            "routine_totals": {
                "MATA103": {"routine": "MATA103", "calls": 3},
                "MATA010": {"routine": "MATA010", "calls": 0},
            },
            "routine_users": {},
        }

        filtered, summary = filter_reports_by_telemetry(reports, metrics=metrics, min_calls=1)

        self.assertEqual([r["routine"] for r in filtered[0]["routines_summary"]], ["MATA103"])
        self.assertEqual(summary["removed_routines"], 1)
        self.assertEqual(filtered[0]["_telemetry_filter"]["removed_routines"], ["MATA010"])
        self.assertEqual(reports[0]["routines_summary"][1]["routine"], "MATA010")

    def test_filter_keeps_routine_when_user_metric_exists_even_without_aggregate_metric(self):
        reports = [{"user": "MARIA", "routines_summary": [{"routine": "FINA050"}]}]
        metrics = {
            "routine_totals": {},
            "routine_users": {"FINA050": {"MARIA": {"calls": 2}}},
        }

        filtered, summary = filter_reports_by_telemetry(reports, metrics=metrics, min_calls=1)

        self.assertEqual(filtered[0]["routines_summary"][0]["routine"], "FINA050")
        self.assertEqual(summary["removed_routines"], 0)


class BuildReportsFromTelemetryTest(unittest.TestCase):
    def _metrics(self):
        return {
            "routine_totals": {
                "MATA103": {"routine": "MATA103", "module": "COM", "calls": 12},
                "FINA050": {"routine": "FINA050", "module": "FIN", "calls": 4},
            },
            "routine_users": {
                "MATA103": {"JOAO": {"user": "JOAO", "user_name": "Joao Silva", "module": "COM", "calls": 12}},
                "FINA050": {"MARIA": {"user": "MARIA", "user_name": "Maria Souza", "module": "FIN", "calls": 4}},
            },
        }

    def _mapper(self):
        return _FakeMapper(
            [
                {"id": "1", "login": "JOAO", "depto": "COMERCIAL", "name": "Joao Silva"},
                {"id": "2", "login": "MARIA", "depto": "FINANCEIRO", "name": "Maria Souza"},
                {"id": "3", "login": "PEDRO", "depto": "COMERCIAL", "name": "Pedro Sem Uso"},
            ],
            descriptions={"MATA103": "Documento de Entrada", "FINA050": "Bordero"},
        )

    def test_builds_report_per_user_with_only_own_used_routines(self):
        reports, summary = build_reports_from_telemetry(self._metrics(), self._mapper())

        by_user = {rep["user"]: rep for rep in reports}
        self.assertEqual(set(by_user), {"joao", "maria"})
        self.assertEqual([i["routine"] for i in by_user["joao"]["routines_summary"]], ["MATA103"])
        self.assertEqual([i["routine"] for i in by_user["maria"]["routines_summary"]], ["FINA050"])
        self.assertEqual(by_user["joao"]["user_id"], "1")
        self.assertEqual(by_user["joao"]["user_depto"], "COMERCIAL")
        self.assertEqual(by_user["joao"]["user_name"], "Joao Silva")
        self.assertEqual(by_user["joao"]["total_routines"], 1)
        self.assertEqual(summary["users_with_usage"], 2)

    def test_report_mirrors_full_report_contract(self):
        reports, _ = build_reports_from_telemetry(self._metrics(), self._mapper())
        report = reports[0]

        for key in (
            "user", "user_id", "user_depto", "user_name", "total_menus",
            "total_routines", "groups", "access_codes", "menus",
            "routines_summary", "privileges_raw", "existing_privilege_sets",
            "privilege_recommendations",
        ):
            self.assertIn(key, report)
        self.assertEqual(report["total_menus"], 0)
        self.assertEqual(report["groups"], [])
        self.assertEqual(report["menus"], [])
        self.assertEqual(report["privilege_recommendations"], {})

    def test_routine_item_fields_for_privilege_generators(self):
        reports, _ = build_reports_from_telemetry(self._metrics(), self._mapper())
        item = reports[0]["routines_summary"][0]

        self.assertEqual(item["routine"], "MATA103")
        self.assertEqual(item["description"], "Documento de Entrada")
        self.assertEqual(item["module"], "COM")
        self.assertEqual(item["effective_access"], "PERMITIDO")
        self.assertEqual(item["telemetry_calls"], 12)
        self.assertTrue(item["features"])
        self.assertTrue(item["has_explicit_privilege"])

    def test_synthesizes_default_browse_features_when_no_existing_rule(self):
        from src.user_mapper import BROWSE_FEATURES

        reports, _ = build_reports_from_telemetry(self._metrics(), self._mapper())
        features = reports[0]["routines_summary"][0]["features"]

        self.assertEqual(sorted(features.keys()), sorted(BROWSE_FEATURES))
        for index, name in enumerate(BROWSE_FEATURES, start=1):
            info = features[name]
            self.assertEqual(info["access"], "PERMITIDO")
            self.assertEqual(info["access_raw"], "1")
            self.assertEqual(info["menu_oper"], index)
        self.assertEqual(reports[0]["_telemetry_source"]["features_synthetic"], 1)
        self.assertEqual(reports[0]["_telemetry_source"]["features_from_existing_rules"], 0)

    def test_uses_existing_rule_features_when_available(self):
        existing_rules = {
            "REGRA_ENTRADA": {"MATA103()": {"Visualizar", "Incluir"}},
        }

        reports, _ = build_reports_from_telemetry(
            self._metrics(), self._mapper(), existing_rules=existing_rules
        )
        features = reports[0]["routines_summary"][0]["features"]

        self.assertEqual(sorted(features.keys()), ["Incluir", "Visualizar"])
        self.assertEqual(features["Visualizar"]["rule_name"], "REGRA_ENTRADA")
        self.assertEqual(features["Visualizar"]["menu_oper"], 2)
        self.assertEqual(reports[0]["_telemetry_source"]["features_from_existing_rules"], 1)
        self.assertEqual(reports[0]["_telemetry_source"]["features_synthetic"], 0)

    def test_skips_users_without_usage_and_unknown_logins(self):
        metrics = self._metrics()
        metrics["routine_users"]["MATA103"]["FANTASMA"] = {
            "user": "FANTASMA", "user_name": "Nao Existe", "module": "COM", "calls": 9,
        }

        reports, summary = build_reports_from_telemetry(metrics, self._mapper())

        users = [rep["user"] for rep in reports]
        self.assertNotIn("pedro", users)
        self.assertNotIn("fantasma", users)
        self.assertEqual(summary["users_skipped_no_usage"], 1)
        self.assertEqual(summary["unknown_logins"], ["fantasma"])

    def test_respects_min_calls_per_user(self):
        reports, summary = build_reports_from_telemetry(
            self._metrics(), self._mapper(), min_calls=5
        )

        users = [rep["user"] for rep in reports]
        self.assertIn("joao", users)
        self.assertNotIn("maria", users)

    def test_limits_to_requested_logins(self):
        reports, summary = build_reports_from_telemetry(
            self._metrics(), self._mapper(), logins=["maria"]
        )

        self.assertEqual([rep["user"] for rep in reports], ["maria"])
        self.assertEqual(summary["users_with_usage"], 1)

    def test_progress_callback_is_invoked(self):
        calls = []

        build_reports_from_telemetry(
            self._metrics(), self._mapper(), progress=lambda index, total, login: calls.append(login)
        )

        self.assertEqual(calls, ["joao", "maria", "pedro"])


if __name__ == "__main__":
    unittest.main()

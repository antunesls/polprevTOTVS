import unittest

from src.telemetry_statistics import (
    UNMAPPED_DEPARTMENT,
    aggregate_by_department,
    aggregate_by_module,
    aggregate_by_user,
    build_statistics,
    build_usage_histogram,
    classify_user_profile,
    compute_concentration,
    compute_descriptive_stats,
    cross_department_module,
    gini_coefficient,
    hhi,
    pareto,
)


def _metrics():
    return {
        "routine_totals": {
            "MATA103": {"routine": "MATA103", "module": "COM", "calls": 12},
            "FINA050": {"routine": "FINA050", "module": "FIN", "calls": 4},
            "MATA410": {"routine": "MATA410", "module": "COM", "calls": 2},
        },
        "routine_users": {
            "MATA103": {
                "joao": {"user": "joao", "user_name": "Joao Silva", "module": "COM", "calls": 12},
            },
            "FINA050": {
                "maria": {"user": "maria", "user_name": "Maria Souza", "module": "FIN", "calls": 4},
            },
            "MATA410": {
                "pedro": {"user": "pedro", "user_name": "Pedro Rocha", "module": "COM", "calls": 2},
            },
        },
    }


def _reports():
    return [
        {"user": "JOAO", "user_name": "Joao Silva", "user_depto": "COMERCIAL"},
        {"user": "MARIA", "user_name": "Maria Souza", "user_depto": "FINANCEIRO"},
        {"user": "PEDRO", "user_name": "Pedro Rocha", "user_depto": "COMERCIAL"},
    ]


class DescriptiveStatsTest(unittest.TestCase):
    def test_computes_mean_median_and_percentiles(self):
        stats = compute_descriptive_stats([1, 2, 3, 4, 5])

        self.assertEqual(stats["count"], 5)
        self.assertEqual(stats["sum"], 15)
        self.assertEqual(stats["mean"], 3.0)
        self.assertEqual(stats["median"], 3.0)
        self.assertEqual(stats["min"], 1.0)
        self.assertEqual(stats["max"], 5.0)
        self.assertAlmostEqual(stats["stddev"], 1.41, places=2)

    def test_returns_empty_stats_for_empty_values(self):
        stats = compute_descriptive_stats([])

        self.assertEqual(stats["count"], 0)
        self.assertEqual(stats["sum"], 0)

    def test_percentiles_use_linear_interpolation(self):
        stats = compute_descriptive_stats([10, 20, 30, 40])

        self.assertEqual(stats["p25"], 17.5)
        self.assertEqual(stats["p75"], 32.5)


class ConcentrationTest(unittest.TestCase):
    def test_gini_zero_for_uniform_distribution(self):
        self.assertEqual(gini_coefficient([5, 5, 5, 5]), 0.0)

    def test_gini_max_for_single_holder_is_n_minus_1_over_n(self):
        self.assertEqual(gini_coefficient([100, 0, 0, 0]), 0.75)

    def test_hhi_normalized_range(self):
        self.assertEqual(hhi([1]), 1.0)
        self.assertEqual(hhi([5, 5, 5, 5]), 0.0)

    def test_pareto_share_of_top(self):
        result = pareto([10, 10, 10, 10, 10])
        self.assertEqual(result["top_count"], 1)
        self.assertEqual(result["share"], 0.2)

    def test_concentration_consolidates(self):
        result = compute_concentration([1, 2, 3, 4])
        self.assertIn("gini", result)
        self.assertIn("hhi", result)
        self.assertIn("pareto", result)


class HistogramTest(unittest.TestCase):
    def test_buckets_count_values(self):
        histogram = build_usage_histogram([0, 5, 20, 200, 2000])

        by_label = {item["label"]: item["count"] for item in histogram}
        self.assertEqual(by_label["0"], 1)
        self.assertEqual(by_label["1-10"], 1)
        self.assertEqual(by_label["11-50"], 1)
        self.assertEqual(by_label["101-500"], 1)
        self.assertEqual(by_label["1001+"], 1)


class ProfileClassificationTest(unittest.TestCase):
    def test_classifies_below_threshold_as_light(self):
        self.assertEqual(classify_user_profile(5, 10, 50), "leve")

    def test_classifies_above_threshold_as_heavy(self):
        self.assertEqual(classify_user_profile(80, 10, 50), "pesado")

    def test_classifies_between_as_medium(self):
        self.assertEqual(classify_user_profile(30, 10, 50), "medio")

    def test_equal_thresholds_returns_medium(self):
        self.assertEqual(classify_user_profile(30, 30, 30), "medio")


class AggregationTest(unittest.TestCase):
    def test_aggregates_by_department(self):
        departments = aggregate_by_department(_metrics(), _reports())

        by_dept = {item["depto"]: item for item in departments}
        self.assertIn("COMERCIAL", by_dept)
        self.assertIn("FINANCEIRO", by_dept)
        self.assertEqual(by_dept["COMERCIAL"]["calls"], 14)
        self.assertEqual(by_dept["COMERCIAL"]["active_users"], 2)
        self.assertEqual(by_dept["FINANCEIRO"]["calls"], 4)
        self.assertEqual(by_dept["FINANCEIRO"]["active_users"], 1)

    def test_groups_unmapped_users_under_nao_mapeado(self):
        reports = [{"user": "JOAO", "user_depto": "COMERCIAL"}]
        departments = aggregate_by_department(_metrics(), reports)

        by_dept = {item["depto"]: item for item in departments}
        self.assertIn(UNMAPPED_DEPARTMENT, by_dept)
        self.assertEqual(by_dept[UNMAPPED_DEPARTMENT]["active_users"], 2)

    def test_aggregates_by_user_with_profile_and_concentration(self):
        users, thresholds = aggregate_by_user(_metrics(), _reports())

        self.assertEqual(len(users), 3)
        self.assertEqual(users[0]["user"], "joao")
        self.assertEqual(users[0]["total_calls"], 12)
        self.assertEqual(users[0]["depto"], "COMERCIAL")
        self.assertEqual(users[0]["top_routine"], "MATA103")
        self.assertEqual(users[0]["concentration_top5"], 1.0)
        self.assertIn("profile", users[0])
        self.assertIn("p33", thresholds)
        self.assertIn("p67", thresholds)

    def test_aggregates_by_module(self):
        modules = aggregate_by_module(_metrics())

        by_module = {item["module"]: item for item in modules}
        self.assertEqual(by_module["COM"]["calls"], 14)
        self.assertEqual(by_module["FIN"]["calls"], 4)
        self.assertEqual(by_module["COM"]["distinct_routines"], 2)

    def test_cross_department_module_matrix(self):
        result = cross_department_module(_metrics(), _reports())

        self.assertIn("COMERCIAL", result["departments"])
        self.assertIn("FINANCEIRO", result["departments"])
        self.assertEqual(result["matrix"]["COMERCIAL"]["COM"], 14)
        self.assertEqual(result["matrix"]["FINANCEIRO"]["FIN"], 4)


class BuildStatisticsTest(unittest.TestCase):
    def test_builds_complete_statistics_block(self):
        result = build_statistics(_metrics(), _reports())

        self.assertEqual(result["global"]["total_calls"], 18)
        self.assertEqual(result["global"]["distinct_users"], 3)
        self.assertEqual(result["global"]["distinct_routines"], 3)
        self.assertEqual(result["global"]["distinct_departments"], 2)
        self.assertIn("routine_distribution", result)
        self.assertIn("user_distribution", result)
        self.assertIn("concentration_routines", result)
        self.assertIn("concentration_users", result)
        self.assertIn("usage_histogram", result)
        self.assertIn("profile_thresholds", result)
        self.assertIn("by_department", result)
        self.assertIn("by_user", result)
        self.assertIn("by_module", result)
        self.assertIn("cross_department_module", result)
        self.assertIn("unknown_users", result)
        self.assertIn("top_routines_detail", result)

    def test_unknown_users_contains_unmapped_logins(self):
        metrics = _metrics()
        metrics["routine_users"]["MATA103"]["FANTASMA"] = {
            "user": "FANTASMA", "user_name": "Nao Existe", "module": "COM", "calls": 9,
        }

        result = build_statistics(metrics, _reports())

        self.assertIn("fantasma", result["unknown_users"])

    def test_handles_empty_metrics(self):
        result = build_statistics({"routine_totals": {}, "routine_users": {}}, _reports())

        self.assertEqual(result["global"]["total_calls"], 0)
        self.assertEqual(result["by_user"], [])
        self.assertEqual(result["by_department"], [])


if __name__ == "__main__":
    unittest.main()

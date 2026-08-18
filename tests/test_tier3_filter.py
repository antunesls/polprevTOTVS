import unittest
from unittest.mock import patch

from src.consolidated_inventory import build_consolidated_inventory
from src.organizational_privileges import TIER3_MIN_ROUTINE_USERS, OrganizationalPrivilegeGenerator
from src.tier3 import routine_code


def _build_reports(shared_users=6, rare_users=3):
    reports = []
    for i in range(shared_users):
        routines = [{"routine": "SHARED"}]
        if i < rare_users:
            routines.append({"routine": "RARE"})
        reports.append({"user": f"u{i}", "user_depto": "D1", "routines_summary": routines})
    return reports


class Tier3MinRoutineUsersTest(unittest.TestCase):
    def test_constant_is_six_users(self):
        self.assertEqual(TIER3_MIN_ROUTINE_USERS, 6)

    def test_routine_with_fewer_than_six_users_is_dropped_from_tier3(self):
        gen = OrganizationalPrivilegeGenerator(_build_reports(), None, "TESTE", None)
        gen.tier3_routines = {
            "P_CJ_MISTO": {"routines": ["SHARED", "RARE"], "members": [f"u{i}" for i in range(6)]},
        }

        gen._enforce_tier3_min_routine_users()

        self.assertIn("P_CJ_MISTO", gen.tier3_routines)
        self.assertEqual(gen.tier3_routines["P_CJ_MISTO"]["routines"], ["SHARED"])

    def test_tier3_set_emptied_by_filter_is_removed(self):
        gen = OrganizationalPrivilegeGenerator(_build_reports(), None, "TESTE", None)
        gen.tier3_routines = {
            "P_CJ_RARO": {"routines": ["RARE"], "members": ["u0", "u1", "u2"]},
        }

        gen._enforce_tier3_min_routine_users()

        self.assertNotIn("P_CJ_RARO", gen.tier3_routines)

    def test_dropped_routine_falls_to_tier4(self):
        gen = OrganizationalPrivilegeGenerator(_build_reports(), None, "TESTE", None)
        gen.tier3_routines = {
            "P_CJ_MISTO": {"routines": ["SHARED", "RARE"], "members": [f"u{i}" for i in range(6)]},
        }

        gen._enforce_tier3_min_routine_users()
        gen._compute_tier4()

        self.assertEqual(gen.tier4_routines["u0"], {"RARE"})
        self.assertNotIn("u3", gen.tier4_routines)

    def test_routine_with_six_users_remains_in_tier3(self):
        gen = OrganizationalPrivilegeGenerator(_build_reports(), None, "TESTE", None)
        gen.tier3_routines = {
            "P_CJ_OK": {"routines": ["SHARED"], "members": [f"u{i}" for i in range(6)]},
        }

        gen._enforce_tier3_min_routine_users()

        self.assertEqual(gen.tier3_routines["P_CJ_OK"]["routines"], ["SHARED"])


class Tier3MajorityDeptPromotionTest(unittest.TestCase):
    def _gen(self, users):
        reports = [
            {"user": login, "user_depto": dept,
             "routines_summary": [{"routine": rt} for rt in routines]}
            for login, dept, routines in users
        ]
        return OrganizationalPrivilegeGenerator(reports, None, "TESTE", None)

    def test_all_same_dept_set_is_promoted_to_tier2(self):
        users = [(f"u{i}", "RH", ["ROT1"]) for i in range(6)]
        gen = self._gen(users)
        gen.tier3_routines = {
            "P_CJ_X": {"routines": ["ROT1"], "members": [f"u{i}" for i in range(6)]},
        }

        gen._promote_majority_department_tier3_to_tier2()

        self.assertNotIn("P_CJ_X", gen.tier3_routines)
        self.assertIn("ROT1", gen.tier2_routines.get("RH", set()))

    def test_ninety_percent_majority_promoted_and_minority_to_tier4(self):
        users = [(f"rh{i}", "RH", ["ROT1"]) for i in range(9)]
        users.append(("extra", "OUTRO", ["ROT1"]))
        gen = self._gen(users)
        members = [f"rh{i}" for i in range(9)] + ["extra"]
        gen.tier3_routines = {
            "P_CJ_Y": {"routines": ["ROT1"], "members": members},
        }

        gen._promote_majority_department_tier3_to_tier2()
        gen._compute_tier4()

        self.assertNotIn("P_CJ_Y", gen.tier3_routines)
        self.assertIn("ROT1", gen.tier2_routines.get("RH", set()))
        self.assertIn("ROT1", gen.tier4_routines.get("extra", set()))

    def test_below_threshold_set_stays_in_tier3(self):
        users = [(f"rh{i}", "RH", ["ROT1"]) for i in range(6)]
        users += [(f"ot{i}", "OUTRO", ["ROT1"]) for i in range(4)]
        gen = self._gen(users)
        members = [f"rh{i}" for i in range(6)] + [f"ot{i}" for i in range(4)]
        gen.tier3_routines = {
            "P_CJ_Z": {"routines": ["ROT1"], "members": members},
        }

        gen._promote_majority_department_tier3_to_tier2()

        self.assertIn("P_CJ_Z", gen.tier3_routines)
        self.assertEqual(gen.tier2_routines.get("RH", set()), set())

    def test_sem_departamento_majority_is_not_promoted(self):
        users = [(f"u{i}", "", ["ROT1"]) for i in range(6)]
        gen = self._gen(users)
        gen.tier3_routines = {
            "P_CJ_W": {"routines": ["ROT1"], "members": [f"u{i}" for i in range(6)]},
        }

        gen._promote_majority_department_tier3_to_tier2()

        self.assertIn("P_CJ_W", gen.tier3_routines)
        self.assertEqual(gen.tier2_routines, {})


class Tier3ConsolidationTest(unittest.TestCase):
    def _gen(self, users):
        reports = [
            {"user": login, "user_depto": dept,
             "routines_summary": [{"routine": rt} for rt in routines]}
            for login, dept, routines in users
        ]
        return OrganizationalPrivilegeGenerator(reports, None, "TESTE", None)

    def test_identical_members_are_merged_into_one_set(self):
        users = [(f"u{i}", "RH", ["ROT1", "ROT2", "ROT3"]) for i in range(6)]
        gen = self._gen(users)
        gen.tier3_routines = {
            "P_CJ_A": {"routines": ["ROT1"], "members": [f"u{i}" for i in range(6)]},
            "P_CJ_B": {"routines": ["ROT2"], "members": [f"u{i}" for i in range(6)]},
            "P_CJ_C": {"routines": ["ROT3"], "members": [f"u{i}" for i in range(6)]},
        }

        gen._consolidate_identical_member_tier3()

        self.assertEqual(len(gen.tier3_routines), 1)
        name, info = next(iter(gen.tier3_routines.items()))
        self.assertEqual(sorted(routine_code(r) for r in info["routines"]), ["ROT1", "ROT2", "ROT3"])
        self.assertEqual(sorted(info["members"]), [f"u{i}" for i in range(6)])
        self.assertTrue(name.startswith("P_CJ_RH"))

    def test_consolidated_name_uses_dominant_department(self):
        users = [(f"fin{i}", "FINANCEIRO", ["ROT1"]) for i in range(4)]
        users += [(f"fat{i}", "FATURAMENTO", ["ROT1"]) for i in range(2)]
        gen = self._gen(users)
        members = [f"fin{i}" for i in range(4)] + [f"fat{i}" for i in range(2)]
        gen.tier3_routines = {
            "P_CJ_A": {"routines": ["ROT1"], "members": members},
            "P_CJ_B": {"routines": ["ROT2"], "members": members},
        }

        gen._consolidate_identical_member_tier3()

        self.assertEqual(len(gen.tier3_routines), 1)
        name = next(iter(gen.tier3_routines.keys()))
        self.assertEqual(name, "P_CJ_FINANCEIRO")

    def test_different_members_are_not_merged(self):
        users = [(f"u{i}", "RH", ["ROT1", "ROT2"]) for i in range(6)]
        gen = self._gen(users)
        gen.tier3_routines = {
            "P_CJ_A": {"routines": ["ROT1"], "members": [f"u{i}" for i in range(6)]},
            "P_CJ_B": {"routines": ["ROT2"], "members": [f"u{i}" for i in range(5)]},
        }

        gen._consolidate_identical_member_tier3()

        self.assertEqual(len(gen.tier3_routines), 2)

    def test_routine_in_multiple_sets_is_not_duplicated(self):
        users = [(f"u{i}", "RH", ["ROT1", "ROT2"]) for i in range(6)]
        gen = self._gen(users)
        gen.tier3_routines = {
            "P_CJ_A": {"routines": ["ROT1", "ROT2"], "members": [f"u{i}" for i in range(6)]},
            "P_CJ_B": {"routines": ["ROT2"], "members": [f"u{i}" for i in range(6)]},
        }

        gen._consolidate_identical_member_tier3()

        name, info = next(iter(gen.tier3_routines.items()))
        self.assertEqual(sorted(routine_code(r) for r in info["routines"]), ["ROT1", "ROT2"])

    def test_merged_name_disambiguated_when_dominant_dept_repeats(self):
        reports = []
        for i in range(6):
            reports.append({"user": f"a{i}", "user_depto": "FINANCEIRO", "routines_summary": [{"routine": "ROT1"}]})
        for i in range(6):
            reports.append({"user": f"b{i}", "user_depto": "FINANCEIRO", "routines_summary": [{"routine": "ROT2"}]})
        gen = OrganizationalPrivilegeGenerator(reports, None, "TESTE", None)
        gen.tier3_routines = {
            "P_CJ_X": {"routines": ["ROT1"], "members": [f"a{i}" for i in range(6)]},
            "P_CJ_Y": {"routines": ["ROT1B"], "members": [f"a{i}" for i in range(6)]},
            "P_CJ_Z": {"routines": ["ROT2"], "members": [f"b{i}" for i in range(6)]},
            "P_CJ_W": {"routines": ["ROT2B"], "members": [f"b{i}" for i in range(6)]},
        }

        gen._consolidate_identical_member_tier3()

        self.assertEqual(len(gen.tier3_routines), 2)
        names = set(gen.tier3_routines.keys())
        self.assertIn("P_CJ_FINANCEIRO", names)
        self.assertTrue(any(n.startswith("P_CJ_FINANCEIRO_") for n in names))


class Tier4RuleNameTest(unittest.TestCase):
    def test_consolidated_inventory_uses_us_prefix(self):
        reports = [{
            "user": "joao",
            "user_id": "000001",
            "user_depto": "RH",
            "routines_summary": [{"routine": "TAFA062", "features": {}}],
        }]

        result = build_consolidated_inventory(
            reports, {}, {}, set(), {}, {}, {"joao": {"TAFA062"}},
        )

        names = {rule["rule_name"] for rule in result["rules"]}
        self.assertIn("P_US_JOAO", names)

    def test_consolidated_inventory_truncates_rule_name_to_twenty_chars(self):
        login = "USUARIO_MUITO_LONGO_DEMAIS"
        reports = [{
            "user": login,
            "user_id": "000001",
            "user_depto": "RH",
            "routines_summary": [{"routine": "TAFA062", "features": {}}],
        }]

        result = build_consolidated_inventory(
            reports, {}, {}, set(), {}, {}, {login: {"TAFA062"}},
        )

        names = {rule["rule_name"] for rule in result["rules"]}
        self.assertIn(f"P_US_{login.upper()}"[:20], names)
        self.assertTrue(all(len(name) <= 20 for name in names))


class ResidualPromotionReapplyTest(unittest.TestCase):
    def test_residual_promoted_single_dept_set_is_reapplied_to_tier2(self):
        users = []
        for i in range(4):
            users.append({"user": f"fin{i}", "user_depto": "Financeiro",
                          "routines_summary": [{"routine": "XFINR470"}]})
        users.append({"user": "fin_nox", "user_depto": "Financeiro",
                      "routines_summary": [{"routine": "OTHERFIN"}]})
        for i in range(2):
            users.append({"user": f"fat{i}", "user_depto": "Faturamento",
                          "routines_summary": [{"routine": "XFINR470"}]})
        users.append({"user": "fat_nox", "user_depto": "Faturamento",
                      "routines_summary": [{"routine": "OTHERFAT"}]})
        users.append({"user": "extra", "user_depto": "CPD",
                      "routines_summary": [{"routine": "OTHER"}]})

        with patch("src.organizational_privileges.TIER3_MAJORITY_DEPT_RATIO", 0.60):
            gen = OrganizationalPrivilegeGenerator(users, None, "CPQ", None)
            gen._compute_tier1()
            gen._compute_tier2()
            gen._compute_tier4()

            self.assertIn("XFINR470", gen.tier4_routines.get("fin0", set()))

            gen._promote_shared_residual_clusters()
            self.assertIn("P_CJ_XFINR470", gen.tier3_routines)

            gen._promote_majority_department_tier3_to_tier2()
            gen._consolidate_identical_member_tier3()
            gen._compute_tier4()

        self.assertNotIn("P_CJ_XFINR470", gen.tier3_routines)
        self.assertIn("XFINR470", gen.tier2_routines.get("FINANCEIRO", set()))
        self.assertIn("XFINR470", gen.tier4_routines.get("fat0", set()))
        self.assertIn("XFINR470", gen.tier4_routines.get("fat1", set()))


if __name__ == "__main__":
    unittest.main()

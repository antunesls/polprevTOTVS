import unittest

from src.organizational_privileges import OrganizationalPrivilegeGenerator


SCHEMA = {
    "SYS_RULES": [{"COLUMN_NAME": c} for c in ("RL__ID", "RL__CODIGO", "RL__DESCRI")],
    "SYS_RULES_TRANSACT": [{"COLUMN_NAME": c} for c in ("RL__ID", "RL__ROTINA", "RL__DESROT", "RL__ACESSO", "RL__CHKSUM", "D_E_L_E_T_")],
    "SYS_RULES_FEATURES": [{"COLUMN_NAME": c} for c in ("RL__ITEM", "RL__ID", "RL__ROTINA", "RL__DESMDEF", "RL__ACESSO", "RL__MENUOPER")],
    "SYS_RULES_USR_RULES": [{"COLUMN_NAME": c} for c in ("USER_ID", "USR_RL_ID")],
}


def _make_report(login, routines):
    summary = []
    for rt, features in routines:
        summary.append({"routine": rt, "description": rt, "features": features})
    return {
        "user": login, "user_id": login, "user_depto": "COMERCIAL", "user_name": login,
        "total_menus": 0, "total_routines": len(summary), "groups": [], "access_codes": [],
        "menus": [], "routines_summary": summary, "privileges_raw": {},
        "existing_privilege_sets": [], "privilege_recommendations": {},
    }


def _features():
    return {"Visualizar": {"access": "PERMITIDO", "access_raw": "1", "menu_oper": 2}}


class ResidualCoverageTest(unittest.TestCase):
    def _generator(self, logins, existing_rules, linked_users):
        reports = [_make_report(u, [("MATA010", _features())]) for u in logins]
        gen = OrganizationalPrivilegeGenerator(reports, SCHEMA, "EMPRESA", None)
        gen._existing_rules = existing_rules
        gen._routine_linked_users = linked_users
        gen._routine_user_metrics = None
        return gen

    def test_covered_users_excluded_from_promoted_set(self):
        logins = [f"u{i}" for i in range(1, 9)]
        gen = self._generator(
            logins,
            existing_rules={"P_CJ_GUARDINHA_CONTROLADORIA": {"MATA010": {"Visualizar"}, "FINA040": {"Visualizar"}}},
            linked_users={"MATA010": {"u1", "u2"}},
        )

        gen._compute_tier4()
        gen._promote_shared_residual_clusters()

        self.assertIn("P_CJ_MATA010", gen.tier3_routines)
        self.assertNotIn("P_CJ_GUARDINHA_CONTROLADORIA", gen.tier3_routines)
        members = sorted(gen.tier3_routines["P_CJ_MATA010"]["members"])
        self.assertEqual(members, [f"u{i}" for i in range(3, 9)])
        self.assertNotIn("u1", members)
        self.assertNotIn("u2", members)

    def test_all_covered_no_set_created(self):
        logins = [f"u{i}" for i in range(1, 8)]
        gen = self._generator(
            logins,
            existing_rules={},
            linked_users={"MATA010": {f"u{i}" for i in range(1, 8)}},
        )

        gen._compute_tier4()
        gen._promote_shared_residual_clusters()

        self.assertEqual(gen.tier3_routines, {})
        self.assertEqual(gen.tier4_routines, {})

    def test_covered_users_not_in_tier4(self):
        logins = [f"u{i}" for i in range(1, 8)]
        gen = self._generator(
            logins,
            existing_rules={},
            linked_users={"MATA010": {"u1", "u2"}},
        )

        gen._compute_tier4()

        self.assertNotIn("u1", gen.tier4_routines)
        self.assertNotIn("u2", gen.tier4_routines)
        self.assertIn("u3", gen.tier4_routines)


def _make_report_dept(login, depto, routines):
    summary = [{"routine": rt, "description": rt, "features": _features()} for rt in routines]
    return {
        "user": login, "user_id": login, "user_depto": depto, "user_name": login,
        "total_menus": 0, "total_routines": len(summary), "groups": [], "access_codes": [],
        "menus": [], "routines_summary": summary, "privileges_raw": {},
        "existing_privilege_sets": [], "privilege_recommendations": {},
    }


class HybridTier2GroupingTest(unittest.TestCase):
    def _gen(self, telemetry_reports, menu_reports):
        gen = OrganizationalPrivilegeGenerator(telemetry_reports, SCHEMA, "EMPRESA", None, grouping_reports=menu_reports)
        gen._existing_rules = {}
        gen._routine_linked_users = {}
        gen._routine_user_metrics = None
        return gen

    def test_tier2_groups_by_menu_and_filters_by_telemetry_usage(self):
        menu = [
            _make_report_dept("bregolon", "Financeiro", ["FINA750", "FINA260", "FINA430"]),
            _make_report_dept("jdasilva", "Financeiro", ["FINA750", "FINA260", "FINA430"]),
            _make_report_dept("ptalasso", "Financeiro", ["FINA750", "FINA260", "FINA430"]),
        ]
        telemetry = [
            _make_report_dept("bregolon", "Financeiro", ["FINA070"]),
            _make_report_dept("jdasilva", "Financeiro", ["FINA750"]),
            _make_report_dept("ptalasso", "Financeiro", ["FINA750", "FINA260"]),
        ]
        gen = self._gen(telemetry, menu)

        gen._compute_tier2()

        self.assertEqual(gen.tier2_routines.get("FINANCEIRO"), {"FINA750", "FINA260"})
        self.assertEqual(sorted(gen.tier2_members.get("FINANCEIRO")), ["jdasilva", "ptalasso"])

    def test_tier2_without_grouping_uses_strict_intersection_on_telemetry(self):
        telemetry = [
            _make_report_dept("bregolon", "Financeiro", ["FINA070"]),
            _make_report_dept("jdasilva", "Financeiro", ["FINA750"]),
            _make_report_dept("ptalasso", "Financeiro", ["FINA750", "FINA260"]),
        ]
        gen = self._gen(telemetry, None)

        gen._compute_tier2()

        self.assertEqual(gen.tier2_routines.get("FINANCEIRO"), None)
        self.assertEqual(gen.tier2_members, {})

    def test_tier2_member_requires_usage_in_common_routine(self):
        menu = [
            _make_report_dept("bregolon", "Financeiro", ["FINA750"]),
            _make_report_dept("jdasilva", "Financeiro", ["FINA750"]),
            _make_report_dept("ptalasso", "Financeiro", ["FINA750"]),
        ]
        telemetry = [
            _make_report_dept("bregolon", "Financeiro", ["FINA070"]),
            _make_report_dept("jdasilva", "Financeiro", ["FINA750"]),
            _make_report_dept("ptalasso", "Financeiro", ["FINA750"]),
        ]
        gen = self._gen(telemetry, menu)

        gen._compute_tier2()

        self.assertEqual(gen.tier2_routines.get("FINANCEIRO"), {"FINA750"})
        self.assertEqual(sorted(gen.tier2_members.get("FINANCEIRO")), ["jdasilva", "ptalasso"])


class SmallDepartmentGroupTest(unittest.TestCase):
    def _gen(self, reports):
        gen = OrganizationalPrivilegeGenerator(reports, SCHEMA, "EMPRESA", None)
        gen._existing_rules = {}
        gen._routine_linked_users = {}
        gen._routine_user_metrics = None
        return gen

    def test_small_same_department_group_promoted(self):
        reports = [
            _make_report_dept("U1", "QUALIDADE", ["QUAL02"]),
            _make_report_dept("U2", "QUALIDADE", ["QUAL02"]),
            _make_report_dept("U3", "QUALIDADE", ["QUAL02"]),
        ]
        gen = self._gen(reports)
        gen.tier4_routines = {"U1": {"QUAL02"}, "U2": {"QUAL02"}, "U3": {"QUAL02"}}

        promoted = gen._promote_small_department_groups()

        self.assertEqual(promoted, 1)
        self.assertIn("P_CJ_QUALIDADE", gen.tier3_routines)
        info = gen.tier3_routines["P_CJ_QUALIDADE"]
        self.assertTrue(info.get("subgroup"))
        self.assertEqual(sorted(info["members"]), ["U1", "U2", "U3"])

    def test_mixed_department_group_not_promoted(self):
        reports = [
            _make_report_dept("U1", "QUALIDADE", ["QUAL02"]),
            _make_report_dept("U2", "RH", ["QUAL02"]),
            _make_report_dept("U3", "QUALIDADE", ["QUAL02"]),
        ]
        gen = self._gen(reports)
        gen.tier4_routines = {"U1": {"QUAL02"}, "U2": {"QUAL02"}, "U3": {"QUAL02"}}

        promoted = gen._promote_small_department_groups()

        self.assertEqual(promoted, 0)
        self.assertEqual(gen.tier3_routines, {})

    def test_subgroup_not_escalated_to_tier2(self):
        reports = [
            _make_report_dept("U1", "QUALIDADE", ["QUAL02"]),
            _make_report_dept("U2", "QUALIDADE", ["QUAL02"]),
        ]
        gen = self._gen(reports)
        gen.tier3_routines["P_CJ_QUALIDADE"] = {
            "routines": [{"code": "QUAL02", "permissions": ["Visualizar"]}],
            "members": ["U1", "U2"],
            "subgroup": True,
        }

        gen._promote_majority_department_tier3_to_tier2()

        self.assertNotIn("QUAL02", gen.tier2_routines.get("QUALIDADE", set()))
        self.assertIn("P_CJ_QUALIDADE", gen.tier3_routines)


if __name__ == "__main__":
    unittest.main()

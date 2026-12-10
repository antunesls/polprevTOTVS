import re
import unicodedata
from collections import defaultdict
from src.diagnostics import report_failure


DEPARTMENT_LLM_CONFIDENCE_THRESHOLD = 0.95


def routine_code(value):
    if value is None:
        return ""
    if isinstance(value, dict):
        return str(value.get("code") or value.get("routine") or "").strip().upper()
    return str(value).split(" - ", 1)[0].strip().upper()


def _permission_name(value):
    return str(value or "").strip()


def routine_permissions(routine):
    permissions = []
    for name, info in (routine.get("features") or {}).items():
        access = str((info or {}).get("access", "")).strip().upper()
        if access == "PERMITIDO":
            perm = _permission_name(name)
            if perm and perm not in permissions:
                permissions.append(perm)
    return sorted(permissions)


def user_routine_items(report):
    items = []
    for routine in report.get("routines_summary", []):
        if str(routine.get("effective_access", "PERMITIDO")).strip().upper() != "PERMITIDO":
            continue
        code = routine_code(routine.get("routine"))
        if code:
            items.append({"code": code, "permissions": routine_permissions(routine)})
    return items


def _routine_item_signature(item):
    return (routine_code(item), tuple(_normalize_required_permissions(item)))


def _profile_group_name(dept, index):
    label = _normalized_label(dept) or "SEM_DEPTO"
    prefix = "P_PF_"
    suffix = f"_{index:02d}"
    return f"{prefix}{label[:20 - len(prefix) - len(suffix)]}{suffix}"


def build_equivalent_profile_groups(reports, tier1_common, tier2_routines_map, min_users=2, existing_rules=None, routine_details=None, routine_user_metrics=None):
    groups = {}
    tier1_codes = set(routine_code(code) for code in (tier1_common or set()))
    tier2_by_dept = {
        dept: set(routine_code(code) for code in (codes or set()))
        for dept, codes in (tier2_routines_map or {}).items()
    }

    for report in reports or []:
        login = report.get("user")
        if not login:
            continue
        dept = report.get("user_depto", "").strip() or "SEM_DEPARTAMENTO"
        covered_codes = tier1_codes | tier2_by_dept.get(dept, set())
        residual_items = []
        for item in user_routine_items(report):
            code = routine_code(item)
            if code and code not in covered_codes:
                residual_items.append(item)
        signature = tuple(sorted(_routine_item_signature(item) for item in residual_items))
        if not signature:
            continue
        groups.setdefault((dept, signature), []).append(login)

    result = []
    counters = {}
    for (dept, signature), users in sorted(groups.items(), key=lambda item: (item[0][0], item[1])):
        users = sorted(users)
        if len(users) < min_users:
            continue
        if routine_user_metrics:
            routine_codes = [code for code, _permissions in signature]
            users = [u for u in users if _user_has_any_telemetry(u, routine_codes, routine_user_metrics)]
            if len(users) < min_users:
                continue
        counters[dept] = counters.get(dept, 0) + 1
        routines = []
        for code, permissions in signature:
            item = {"code": code, "permissions": list(permissions)}
            if routine_details and code in routine_details and routine_details[code]:
                item["desc"] = routine_details[code]
            if item["permissions"] or item.get("desc"):
                routines.append(item)
            else:
                routines.append(code)
        entry = {
            "name": _profile_group_name(dept, counters[dept]),
            "reason": f"Perfil residual identico no departamento {dept}",
            "routines": routines,
            "users": users,
            "type": "equivalent_profile",
        }
        if existing_rules:
            existing_match = match_profile_to_existing_rules(routines, existing_rules)
            if existing_match:
                entry["reuses_existing_rule"] = existing_match
        result.append(entry)

    return result


def _routine_details_map(reports):
    details = {}
    for report in reports or []:
        for routine in report.get("routines_summary", []):
            code = routine_code(routine.get("routine"))
            if code and code not in details:
                details[code] = routine.get("description", "")
    return details


def _clusters_for_department(dept_reports, global_clusters):
    if not dept_reports or not global_clusters:
        return []

    dept_users = {report.get("user") for report in dept_reports if report.get("user")}
    matches = []
    for cluster in global_clusters or []:
        cluster_users = {user for user in cluster.get("users", []) if user}
        if dept_users & cluster_users:
            matches.append(dict(cluster))
    return matches


def build_department_analysis(reports, existing_rules=None, global_clusters=None, min_users=None):
    if min_users is None:
        from src.config import department_min_users
        min_users = department_min_users()

    reports = apply_department_canonicalization(reports)
    by_dept = {}
    for report in reports or []:
        dept = report.get("user_depto", "").strip() or "SEM_DEPARTAMENTO"
        by_dept.setdefault(dept, []).append(report)

    result = {}
    for dept, dept_reports in sorted(by_dept.items()):
        routine_sets = [_routine_sets_by_user([report]).get(report.get("user"), set()) for report in dept_reports]
        dept_common = set.intersection(*routine_sets) if routine_sets else set()
        tier2_map = {dept: dept_common}
        details = _routine_details_map(dept_reports)
        profile_groups = build_equivalent_profile_groups(dept_reports, set(), tier2_map, min_users=min_users, existing_rules=existing_rules, routine_details=details)
        tier4_users = build_tier4_users(dept_reports, tier1_common=set(), tier2_routines_map=tier2_map, tier3_sets=profile_groups)
        global_created_sets = _clusters_for_department(dept_reports, global_clusters)
        global_reused_sets = [cluster for cluster in global_created_sets if cluster.get("reuses_existing_rule")]
        all_routines = set()
        for routines in routine_sets:
            all_routines.update(routines)

        eligible_for_department_profile = len(dept_reports) >= min_users
        skip_reason = ""
        if not eligible_for_department_profile:
            skip_reason = "MIN_USERS"

        result[dept] = {
            "total_users": len(dept_reports),
            "total_routines": len(all_routines),
            "users": sorted(report.get("user") for report in dept_reports if report.get("user")),
            "tier1": [{"code": code, "desc": details.get(code, "")} for code in sorted(dept_common)],
            "profile_groups": profile_groups,
            "tier4_users": tier4_users,
            "eligible_for_department_profile": eligible_for_department_profile,
            "min_users_required": min_users,
            "skip_reason": skip_reason,
            "global_created_sets": global_created_sets,
            "global_reused_sets": global_reused_sets,
        }

    return result


def build_department_common_routines(reports, min_users=2):
    reports = apply_department_canonicalization(reports)
    by_dept = {}
    for report in reports or []:
        dept = report.get("user_depto", "").strip() or "SEM_DEPARTAMENTO"
        by_dept.setdefault(dept, []).append(report)

    result = {}
    for dept, dept_reports in sorted(by_dept.items()):
        if len(dept_reports) < min_users:
            continue
        routine_sets = [_routine_sets_by_user([report]).get(report.get("user"), set()) for report in dept_reports]
        common = set.intersection(*routine_sets) if routine_sets else set()
        if common:
            result[dept] = common

    return result


def _routine_sets_by_user(reports):
    result = {}
    for rep in reports:
        login = rep.get("user")
        if not login:
            continue
        result[login] = set(
            routine_code(r.get("routine"))
            for r in rep.get("routines_summary", [])
            if routine_code(r.get("routine"))
        )
    return result


def _routine_permissions_by_user(reports):
    result = {}
    for rep in reports:
        login = rep.get("user")
        if not login:
            continue
        result[login] = {}
        for routine in rep.get("routines_summary", []):
            code = routine_code(routine.get("routine"))
            if code:
                result[login][code] = set(routine_permissions(routine))
    return result


def _normalize_required_permissions(raw):
    if not isinstance(raw, dict):
        return []
    result = []
    for perm in raw.get("permissions", []) or []:
        value = _permission_name(perm)
        if value and value not in result:
            result.append(value)
    return sorted(result)


def _user_covers_item(user_permissions, item):
    code = item["code"]
    if code not in user_permissions:
        return False
    required = set(item.get("permissions", []))
    if not required:
        return True
    return required.issubset(user_permissions.get(code, set()))


def _any_user_covers_item(all_user_permissions, item):
    return any(_user_covers_item(user_permissions, item) for user_permissions in all_user_permissions.values())


def _normalize_name(name):
    value = (name or "CONJUNTO").strip().upper().replace(" ", "_")
    if value.startswith("P_PF_"):
        return value[:20]
    if not value.startswith("P_CJ_"):
        value = f"P_CJ_{value}"
    return value[:20]


def _normalized_label(value):
    return str(value or "").strip().upper().replace(" ", "_")


def normalize_department_name(value):
    raw = str(value or "").strip()
    if not raw:
        return "SEM_DEPARTAMENTO"
    ascii_value = unicodedata.normalize("NFKD", raw)
    ascii_value = "".join(ch for ch in ascii_value if not unicodedata.combining(ch))
    ascii_value = re.sub(r"[\/_-]+", " ", ascii_value.upper())
    ascii_value = re.sub(r"\s+", " ", ascii_value).strip()
    return ascii_value or "SEM_DEPARTAMENTO"


def _validated_department_aliases(llm_result, confidence_threshold):
    alias_map = {}
    if not isinstance(llm_result, dict):
        return alias_map

    for group in llm_result.get("groups", []) or []:
        canonical = normalize_department_name(group.get("canonical"))
        confidence = group.get("confidence", 0)
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = 0
        if confidence < confidence_threshold or canonical == "SEM_DEPARTAMENTO":
            continue

        aliases = {normalize_department_name(alias) for alias in group.get("aliases", []) or []}
        aliases.add(canonical)
        aliases.discard("SEM_DEPARTAMENTO")
        for alias in aliases:
            alias_map[alias] = canonical

    return alias_map


def apply_department_canonicalization(reports, llm_result=None, confidence_threshold=DEPARTMENT_LLM_CONFIDENCE_THRESHOLD):
    prepared = []
    unique_departments = set()
    already_prepared = True
    for report in reports or []:
        item = dict(report)
        has_prepared_department = "user_depto_normalized" in report
        if not has_prepared_department:
            already_prepared = False
        original = item.get("user_depto_original", item.get("user_depto", ""))
        normalized = normalize_department_name(original)
        current_department = normalize_department_name(item.get("user_depto", ""))
        item["user_depto_original"] = original
        item["user_depto_normalized"] = normalized
        item["user_depto"] = current_department if has_prepared_department else normalized
        item["department_merge_source"] = item.get("department_merge_source", "deterministic") if has_prepared_department else "deterministic"
        prepared.append(item)
        unique_departments.add(item["user_depto"])

    if llm_result is None and not already_prepared and len(unique_departments) > 1:
        try:
            from src.config import LLM_API_KEY
            if LLM_API_KEY:
                from src.llm_categorizer import suggest_department_aliases
                llm_result = suggest_department_aliases(sorted(unique_departments))
        except Exception:
            llm_result = None

    alias_map = _validated_department_aliases(llm_result, confidence_threshold)
    if not alias_map:
        return prepared

    for item in prepared:
        normalized = item["user_depto_normalized"]
        canonical = alias_map.get(normalized, normalized)
        item["user_depto"] = canonical
        if canonical != normalized:
            item["department_merge_source"] = "llm"

    return prepared


def _department_labels(reports):
    labels = set()
    for rep in reports:
        dept = _normalized_label(rep.get("user_depto"))
        if dept:
            labels.add(dept)
            labels.add(f"P_CJ_{dept}"[:20])
    return labels


def _is_department_based(item, normalized_name, department_labels):
    if item.get("type") == "equivalent_profile":
        return False

    if normalized_name in department_labels:
        return True

    reason = _normalized_label(item.get("reason"))
    if "DEPARTAMENTO" in reason or "USUARIOS_DO" in reason or "USUARIOS_DE" in reason:
        return True

    return False


def _user_has_any_telemetry(login, routines, routine_user_metrics):
    if routine_user_metrics is None:
        return True
    login_norm = str(login or "").strip().lower()
    for routine_code_value in routines:
        routine_key = str(routine_code_value or "").strip().upper()
        users_for_routine = routine_user_metrics.get(routine_key, {})
        user_info = users_for_routine.get(login_norm, {})
        calls = user_info.get("calls", 0) if isinstance(user_info, dict) else 0
        if calls > 0:
            return True
    return False


def normalize_tier3_sets(raw_sets, reports, routine_user_metrics=None, coverage_reports=None):
    coverage = coverage_reports if coverage_reports is not None else reports
    user_routines = _routine_sets_by_user(coverage)
    user_permissions = _routine_permissions_by_user(coverage)
    department_labels = _department_labels(reports)
    valid_routines = set()
    for rep in (reports or []):
        for r in rep.get("routines_summary", []):
            code = routine_code(r.get("routine"))
            if code:
                valid_routines.add(code)

    normalized = []
    for item in raw_sets or []:
        name = _normalize_name(item.get("name"))
        if _is_department_based(item, name, department_labels):
            print(f"    [DESCARTADO] {name}: baseado em departamento")
            continue

        source_routines = item.get("routines", item.get("common_routines", []))
        routines = []
        routine_items = []
        skipped_no_permission = []
        for raw in source_routines or []:
            code = routine_code(raw)
            if code and code in valid_routines and code not in routines:
                routine_item = {"code": code, "permissions": _normalize_required_permissions(raw)}
                if not _any_user_covers_item(user_permissions, routine_item):
                    skipped_no_permission.append(code)
                    continue
                routines.append(code)
                routine_items.append(routine_item if routine_item["permissions"] else code)

        if len(routines) < 2:
            reason_parts = []
            if skipped_no_permission:
                reason_parts.append(f"permissoes nao cobertas: {', '.join(skipped_no_permission)}")
            if len(source_routines or []) < 2:
                reason_parts.append("menos de 2 rotinas sugeridas pela LLM")
            else:
                reason_parts.append(f"apenas {len(routines)} rotina(s) valida(s) apos filtro de permissoes")
            print(f"    [DESCARTADO] {name}: {'; '.join(reason_parts)}")
            continue

        users = []
        for login in sorted(user_routines.keys()):
            if all(
                _user_covers_item(
                    user_permissions.get(login, {}),
                    item if isinstance(item, dict) else {"code": item, "permissions": []},
                )
                for item in routine_items
            ) and _user_has_any_telemetry(login, routines, routine_user_metrics):
                users.append(login)

        if not users:
            print(f"    [DESCARTADO] {name}: nenhuma rotina/permissao amarra usuarios ao conjunto")
            continue

        normalized.append({
            "name": name,
            "reason": item.get("reason", ""),
            "routines": routine_items,
            "users": users,
            **({"type": item.get("type")} if item.get("type") else {}),
            **({"reuses_existing_rule": item.get("reuses_existing_rule")} if item.get("reuses_existing_rule") else {}),
            **({"rule_status_label": item.get("rule_status_label")} if item.get("rule_status_label") else {}),
        })

    return normalized


def build_tier4_users(reports, tier1_common, tier2_routines_map, tier3_sets):
    tier3_by_user = {}
    for group in tier3_sets or []:
        items = []
        for raw in group.get("routines", []):
            items.append(raw if isinstance(raw, dict) else {"code": routine_code(raw), "permissions": []})
        for login in group.get("users", []):
            tier3_by_user.setdefault(login, []).extend(items)

    tier4_users = []
    for rep in reports:
        login = rep["user"]
        user_routines = set(
            routine_code(r.get("routine"))
            for r in rep.get("routines_summary", [])
            if routine_code(r.get("routine"))
        )
        user_permissions = {
            routine_code(r.get("routine")): set(routine_permissions(r))
            for r in rep.get("routines_summary", [])
            if routine_code(r.get("routine"))
        }
        dept = rep.get("user_depto", "").strip() or "SEM_DEPARTAMENTO"

        covered = set(tier1_common or set())
        covered |= set(tier2_routines_map.get(dept, set()))
        covered_permissions = {}
        for raw in tier3_by_user.get(login, []):
            code = raw["code"]
            if code not in user_routines:
                continue
            required = set(raw.get("permissions", []))
            if not required:
                covered.add(code)
            else:
                covered_permissions.setdefault(code, set()).update(required & user_permissions.get(code, set()))

        exclusive = set(user_routines - covered)
        for code, perms in user_permissions.items():
            if code in covered:
                continue
            remaining = perms - covered_permissions.get(code, set())
            if covered_permissions.get(code) and remaining:
                for perm in sorted(remaining):
                    exclusive.add(f"{code}: {perm}")

        tier4_users.append({
            "login": login,
            "name": rep.get("user_name", login),
            "depto": dept,
            "total_routines": len(user_routines),
            "exclusive_routines": sorted(exclusive),
            "exclusive_count": len(exclusive),
        })

    return tier4_users


def load_existing_rules(conn):
    rules = {}
    try:
        rul_pk_cols = ["RL__ID", "RUL_ID", "ID"]
        rul_name_cols = ["RL__CODIGO", "RUL_NAME", "NAME", "RULES_NAME"]

        from src.database import fetch_dicts

        rules_rows = fetch_dicts(conn, "SELECT * FROM SYS_RULES")
    except Exception:
        try:
            cur = conn.cursor()
            cur.execute("SELECT * FROM SYS_RULES")
            rules_rows = [dict(zip([col[0] for col in cur.description], row)) for row in cur.fetchall()]
        except Exception:
            return rules

    rul_pk = None
    rul_name = None
    if rules_rows:
        for candidate in ["RL__ID", "RUL_ID", "ID"]:
            if candidate in rules_rows[0]:
                rul_pk = candidate
                break
        for candidate in ["RL__CODIGO", "RUL_NAME", "NAME", "RULES_NAME"]:
            if candidate in rules_rows[0]:
                rul_name = candidate
                break

    rule_ids = []
    for row in rules_rows:
        rid = str(row.get(rul_pk, "")).strip() if rul_pk else ""
        if rid:
            rule_ids.append(rid)

    if not rule_ids:
        return rules

    try:
        feature_sample = fetch_dicts(conn, "SELECT * FROM SYS_RULES_FEATURES")
        if not feature_sample:
            return rules
        fet_rul = next((c for c in ["RL__ID", "FET_RUL_ID", "RUL_ID", "RFE_RUL_ID"] if c in feature_sample[0]), None)
        if not fet_rul:
            return rules
        placeholders = ",".join("?" for _ in rule_ids)
        feat_rows = fetch_dicts(conn,
            f"SELECT * FROM SYS_RULES_FEATURES WHERE {fet_rul} IN ({placeholders})",
            rule_ids)
    except Exception:
        return rules

    fet_func = next((c for c in ["RL__ROTINA", "FET_FUNCTION", "FUNCTION"] if feat_rows and c in feat_rows[0]), None)
    fet_feat = next((c for c in ["RL__DESMDEF", "FET_FEATURE", "FEATURE"] if feat_rows and c in feat_rows[0]), None)
    fet_access = next((c for c in ["RL__ACESSO", "FET_ACCESS", "ACCESS"] if feat_rows and c in feat_rows[0]), None)

    for row in feat_rows:
        rid = str(row.get(fet_rul, "")).strip() if fet_rul else ""
        rule_name = ""
        for rrow in rules_rows:
            if str(rrow.get(rul_pk, "")).strip() == rid:
                rule_name = str(rrow.get(rul_name, "")).strip() if rul_name else ""
                break
        if not rule_name:
            continue
        func = str(row.get(fet_func, "")).strip().upper() if fet_func else ""
        feature = str(row.get(fet_feat, "")).strip() if fet_feat else ""
        access = str(row.get(fet_access, "1") or "1").strip()
        if not func:
            continue
        if access == "1":
            rules.setdefault(rule_name, {}).setdefault(func, set()).add(feature)

    return rules


def load_existing_rule_ids(conn):
    rule_ids = {}
    try:
        from src.database import fetch_dicts
        rows = fetch_dicts(conn, "SELECT RL__ID, RL__CODIGO FROM SYS_RULES")
    except Exception:
        try:
            cur = conn.cursor()
            cur.execute("SELECT RL__ID, RL__CODIGO FROM SYS_RULES")
            rows = [dict(zip([col[0] for col in cur.description], row)) for row in cur.fetchall()]
        except Exception:
            return rule_ids
    for row in rows:
        rid = str(row.get("RL__ID", "")).strip()
        name = str(row.get("RL__CODIGO", "")).strip()
        if rid and name:
            rule_ids[name] = rid
    return rule_ids


def match_profile_to_existing_rules(routines, existing_rules):
    profile_map = {}
    for raw in routines or []:
        code = routine_code(raw)
        permissions = set()
        if isinstance(raw, dict) and raw.get("permissions"):
            permissions = set(raw["permissions"])
        profile_map[code] = permissions

    for rule_name, rule_routines in existing_rules.items():
        if not rule_routines:
            continue
        # Reuso so com conjunto de rotinas EXATO: regras que possuem rotinas
        # alem do perfil (superset) nao devem emprestar o nome ao conjunto.
        if set(rule_routines.keys()) != set(profile_map.keys()):
            continue
        covers = True
        for code, required_perms in profile_map.items():
            rule_perms = rule_routines.get(code, set())
            if not required_perms:
                if code not in rule_routines:
                    covers = False
                    break
            else:
                if not required_perms.issubset(rule_perms):
                    covers = False
                    break
        if covers:
            return rule_name

    return None


def _fetch_all_rows(conn, table):
    try:
        from src.database import fetch_dicts
        return fetch_dicts(conn, f"SELECT * FROM {table}")
    except Exception:
        try:
            cur = conn.cursor()
            cur.execute(f"SELECT * FROM {table}")
            return [dict(zip([col[0] for col in cur.description], row)) for row in cur.fetchall()]
        except Exception as exc:
            report_failure(f"Nao foi possivel ler a tabela {table}", exc, "ela sera tratada como vazia", once_key=f"tier3:{table}")
            return []


def _resolve_key(rows, candidates):
    if not rows:
        return None
    sample = rows[0]
    if isinstance(sample, dict):
        keys = set(sample.keys())
    else:
        keys = set(sample)
    for candidate in candidates:
        if candidate in keys:
            return candidate
    return None


def load_routine_linked_users(conn):
    """Mapeia, por rotina, os logins de usuarios ja vinculados a alguma regra
    (direta via SYS_RULES_USR_RULES ou por grupo via SYS_RULES_GRP_RULES +
    SYS_USR_GROUPS) que contenha a rotina com acesso permitido.

    Retorna {rotina: set(login)}. Degrada para {} em qualquer falha.
    """
    existing_rules = load_existing_rules(conn)
    if not existing_rules:
        return {}

    rule_rows = _fetch_all_rows(conn, "SYS_RULES")
    rul_pk = _resolve_key(rule_rows, ["RL__ID", "RUL_ID", "ID"])
    rul_name = _resolve_key(rule_rows, ["RL__CODIGO", "RUL_NAME", "NAME", "RULES_NAME"])
    if not rul_pk or not rul_name:
        return {}

    rule_id_to_name = {}
    for row in rule_rows:
        rule_id = str(row.get(rul_pk, "")).strip()
        name = str(row.get(rul_name, "")).strip()
        if rule_id and name:
            rule_id_to_name[rule_id] = name

    usr_rows = _fetch_all_rows(conn, "SYS_USR")
    usr_pk = _resolve_key(usr_rows, ["USR_ID", "ID"])
    usr_login = _resolve_key(usr_rows, ["USR_CODIGO", "USR_LOGIN", "LOGIN", "USR_USERNAME", "USR_COD"])

    user_id_to_login = {}
    if usr_pk and usr_login:
        for row in usr_rows:
            user_id_to_login[str(row.get(usr_pk, "")).strip()] = str(row.get(usr_login, "")).strip().lower()

    rule_linked_logins = defaultdict(set)

    link_rows = _fetch_all_rows(conn, "SYS_RULES_USR_RULES")
    link_usr = _resolve_key(link_rows, ["USER_ID", "URR_USR_ID", "USR_ID", "RUR_USR_ID"])
    link_rul = _resolve_key(link_rows, ["USR_RL_ID", "URR_RUL_ID", "RUL_ID", "RUR_RUL_ID"])
    if link_usr and link_rul:
        for row in link_rows:
            rule_name = rule_id_to_name.get(str(row.get(link_rul, "")).strip(), "")
            login = user_id_to_login.get(str(row.get(link_usr, "")).strip(), "")
            if rule_name and login:
                rule_linked_logins[rule_name].add(login)

    grp_link_rows = _fetch_all_rows(conn, "SYS_RULES_GRP_RULES")
    grp_link_grp = _resolve_key(grp_link_rows, ["GROUP_ID", "GRP_ID", "GR__GRUPO"])
    grp_link_rul = _resolve_key(grp_link_rows, ["GR__RL_ID", "RUL_ID", "RL_ID"])
    usr_grp_rows = _fetch_all_rows(conn, "SYS_USR_GROUPS")
    usr_grp_usr = _resolve_key(usr_grp_rows, ["USR_ID", "USG_USR_ID", "USG_USER_ID"])
    usr_grp_grp = _resolve_key(usr_grp_rows, ["USR_GRUPO", "USG_GRP_ID", "GRP_ID", "USG_GROUP_ID"])

    if grp_link_grp and grp_link_rul and usr_grp_usr and usr_grp_grp:
        grp_rule_names = {}
        for row in grp_link_rows:
            grp_id = str(row.get(grp_link_grp, "")).strip()
            rule_name = rule_id_to_name.get(str(row.get(grp_link_rul, "")).strip(), "")
            if grp_id and rule_name:
                grp_rule_names.setdefault(grp_id, set()).add(rule_name)
        for row in usr_grp_rows:
            login = user_id_to_login.get(str(row.get(usr_grp_usr, "")).strip(), "")
            grp_id = str(row.get(usr_grp_grp, "")).strip()
            if login and grp_id in grp_rule_names:
                for rule_name in grp_rule_names[grp_id]:
                    rule_linked_logins[rule_name].add(login)

    coverage = defaultdict(set)
    for rule_name, routines in existing_rules.items():
        logins = rule_linked_logins.get(rule_name, set())
        if not logins:
            continue
        for routine in routines.keys():
            coverage[routine.upper()] |= logins

    return {routine: set(logins) for routine, logins in coverage.items()}

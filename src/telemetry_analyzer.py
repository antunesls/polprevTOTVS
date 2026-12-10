import html
import io
import json
import os
import re
from collections import defaultdict
from contextlib import redirect_stdout

from src.config import OUTPUT_DIR, SCHEMA_TABLES
from src.telemetry_statistics import build_statistics
from src.html_utils import json_for_script_tag


METRIC_RE = re.compile(r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)\{(?P<labels>.*)\}\s+(?P<value>[-+0-9.eE]+)\s*$")
LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


METRICS_FILE_PATTERNS = ["telemetria_*.json", "metrics_*.json", "metrics.json"]
EXPORT_FILE_PATTERNS = ["JSON_*.json", "export.json"]
DEFAULT_METRICS_FILENAME = "metrics.json"
DEFAULT_EXPORT_FILENAME = "export.json"


def latest_file(directory, patterns):
    """Arquivo mais recente (por data de modificacao) que casa com algum padrao."""
    import glob

    candidates = [
        path
        for pattern in patterns
        for path in glob.glob(os.path.join(directory, pattern))
        if os.path.isfile(path)
    ]
    return max(candidates, key=os.path.getmtime) if candidates else None


def default_metrics_path(output_dir=None):
    """Telemetria mais recente em output/ (telemetria_*.json, metrics_*.json) ou metrics.json."""
    directory = output_dir or OUTPUT_DIR
    return latest_file(directory, METRICS_FILE_PATTERNS) or os.path.join(directory, DEFAULT_METRICS_FILENAME)


def default_export_path(output_dir=None):
    """Export de usuarios/acessos mais recente em output/ (JSON_*.json) ou export.json."""
    directory = output_dir or OUTPUT_DIR
    return latest_file(directory, EXPORT_FILE_PATTERNS) or os.path.join(directory, DEFAULT_EXPORT_FILENAME)


def normalize_routine_code(value):
    text = str(value or "").strip().upper()
    if text.endswith("()"):
        text = text[:-2]
    return text.strip()


def normalize_user_code(value):
    return str(value or "").strip().lower()


def _parse_labels(raw_labels):
    labels = {}
    for match in LABEL_RE.finditer(raw_labels or ""):
        labels[match.group(1)] = match.group(2).replace('\\"', '"').replace('\\\\', '\\')
    return labels


def _int_calls(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def load_prometheus_metrics(metrics_path):
    routine_totals = {}
    routine_users = defaultdict(dict)

    with open(metrics_path, "r", encoding="utf-8-sig") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            match = METRIC_RE.match(line)
            if not match:
                continue

            metric_name = match.group("name")
            labels = _parse_labels(match.group("labels"))
            routine = normalize_routine_code(labels.get("routine"))
            if not routine:
                continue

            calls = _int_calls(match.group("value"))
            module = str(labels.get("module") or "").strip()

            if metric_name == "protheus_routine_calls_total":
                item = routine_totals.setdefault(routine, {"routine": routine, "module": module, "calls": 0})
                item["calls"] += calls
                if module and not item.get("module"):
                    item["module"] = module
            elif metric_name == "protheus_routine_user_calls_total":
                user = normalize_user_code(labels.get("user"))
                if not user:
                    continue
                user_item = routine_users[routine].setdefault(
                    user,
                    {
                        "user": user,
                        "user_name": str(labels.get("user_name") or "").strip(),
                        "module": module,
                        "calls": 0,
                    },
                )
                user_item["calls"] += calls
                if module and not user_item.get("module"):
                    user_item["module"] = module

    return {
        "routine_totals": routine_totals,
        "routine_users": {routine: dict(users) for routine, users in routine_users.items()},
    }


def routine_call_counts(metrics):
    counts = defaultdict(int)
    for routine, item in (metrics or {}).get("routine_totals", {}).items():
        counts[normalize_routine_code(routine)] += _int_calls(item.get("calls"))
    for routine, users in (metrics or {}).get("routine_users", {}).items():
        routine_code = normalize_routine_code(routine)
        if counts.get(routine_code, 0) > 0:
            continue
        counts[routine_code] += sum(_int_calls(user_info.get("calls")) for user_info in (users or {}).values())
    return dict(counts)


def filter_reports_by_telemetry(reports, metrics_path=None, metrics=None, min_calls=1):
    if metrics is None and metrics_path:
        metrics = load_prometheus_metrics(metrics_path)
    if metrics is None:
        return list(reports or []), {
            "enabled": False,
            "min_calls": int(min_calls),
            "reports": len(reports or []),
            "removed_routines": 0,
        }

    calls_by_routine = routine_call_counts(metrics)
    filtered_reports = []
    removed_total = 0

    for original_report in reports or []:
        kept = []
        removed = []
        for routine_info in original_report.get("routines_summary", []) or []:
            routine = normalize_routine_code(routine_info.get("routine"))
            calls = calls_by_routine.get(routine, 0)
            routine_copy = dict(routine_info)
            if calls >= int(min_calls):
                routine_copy["telemetry_calls"] = calls
                kept.append(routine_copy)
            else:
                removed.append(routine)
        filtered_report = {key: value for key, value in original_report.items() if key != "routines_summary"}
        filtered_report["routines_summary"] = kept
        filtered_report["total_routines"] = len(kept)
        filtered_report["_telemetry_filter"] = {
            "enabled": True,
            "min_calls": int(min_calls),
            "removed_count": len(removed),
            "removed_routines": removed,
        }
        removed_total += len(removed)
        filtered_reports.append(filtered_report)

    return filtered_reports, {
        "enabled": True,
        "min_calls": int(min_calls),
        "reports": len(filtered_reports),
        "removed_routines": removed_total,
    }


def _allowed_access_value(value):
    return str(value or "").strip().upper() in ("PERMITIDO", "SEM_REGRA")


def _default_browse_features():
    from src.user_mapper import BROWSE_FEATURES

    features = {}
    for menu_oper, name in enumerate(BROWSE_FEATURES, start=1):
        features[name] = {
            "access": "PERMITIDO",
            "access_raw": "1",
            "rule_name": "",
            "menu_oper": menu_oper,
            "menu_def": "",
        }
    return features


def _normalize_existing_rules(existing_rules):
    normalized = {}
    for rule_name, funcs in (existing_rules or {}).items():
        for func, feature_names in (funcs or {}).items():
            code = normalize_routine_code(func)
            if not code or not feature_names:
                continue
            if code not in normalized:
                normalized[code] = (str(rule_name), set(feature_names))
    return normalized


def _features_from_existing_rule(rule_name, feature_names):
    from src.user_mapper import BROWSE_FEATURES

    features = {}
    for name in sorted(set(feature_names)):
        menu_oper = BROWSE_FEATURES.index(name) + 1 if name in BROWSE_FEATURES else None
        features[name] = {
            "access": "PERMITIDO",
            "access_raw": "1",
            "rule_name": str(rule_name),
            "menu_oper": menu_oper,
            "menu_def": "",
        }
    return features


def build_reports_from_telemetry(metrics, mapper, existing_rules=None, min_calls=1, logins=None, progress=None):
    """Constroi reports sinteticos por usuario usando somente a telemetria de uso real.

    A lista de rotinas de cada usuario vem das metricas Prometheus
    (routine_users: rotina -> usuario -> calls), e nao do menu atribuido.
    O report espelha o contrato de UserMapper.build_full_report para manter
    compatibilidade com PrivilegeGenerator, tier3 e fluxos organizacionais.

    Returns:
        tuple(list, dict): reports por usuario e resumo da construcao.
    """
    routine_users = (metrics or {}).get("routine_users", {}) or {}
    normalized_rules = _normalize_existing_rules(existing_rules)

    usage_by_user = defaultdict(dict)
    for routine, users in routine_users.items():
        routine_code = normalize_routine_code(routine)
        if not routine_code:
            continue
        for user, user_info in (users or {}).items():
            user_code = normalize_user_code(user)
            if not user_code:
                continue
            calls = _int_calls((user_info or {}).get("calls"))
            current = usage_by_user[user_code].get(routine_code)
            if current is None or calls > current.get("calls", 0):
                usage_by_user[user_code][routine_code] = {
                    "module": str((user_info or {}).get("module") or "").strip(),
                    "calls": calls,
                }

    if logins is not None:
        requested = [normalize_user_code(login) for login in logins if normalize_user_code(login)]
        known_users = {}
        unknown_requested = []
        for login in requested:
            user = mapper.find_user(login)
            if user:
                known_users[login] = user
            else:
                unknown_requested.append(login)
        source_users = known_users
    else:
        unknown_requested = []
        source_users = {
            normalize_user_code(user.get("login")): user
            for user in mapper.list_non_blocked_users()
            if normalize_user_code(user.get("login"))
        }

    description_lookup = getattr(mapper, "find_routine_description", None)
    description_cache = {}

    def _routine_description(routine):
        if routine not in description_cache:
            description_cache[routine] = str(description_lookup(routine) or "").strip() if description_lookup else ""
        return description_cache[routine]

    telemetry_logins = set(usage_by_user.keys())
    unknown_logins = sorted(telemetry_logins - set(source_users.keys())) if logins is None else sorted(set(unknown_requested))

    reports = []
    users_skipped_no_usage = 0
    processed = 0
    total = len(source_users)

    for login in sorted(source_users.keys()):
        user = source_users[login]
        usage = usage_by_user.get(login, {})
        processed += 1
        if progress:
            progress(processed, total, login)

        routines = []
        features_from_rules = 0
        features_synthetic = 0
        for routine in sorted(usage.keys()):
            usage_info = usage[routine]
            if usage_info.get("calls", 0) < int(min_calls):
                continue
            rule_match = normalized_rules.get(routine)
            if rule_match:
                features = _features_from_existing_rule(rule_match[0], rule_match[1])
                feature_source = "existing_rule"
                features_from_rules += 1
            else:
                features = _default_browse_features()
                feature_source = "synthetic_default"
                features_synthetic += 1
            routines.append(
                {
                    "routine": routine,
                    "description": _routine_description(routine),
                    "menu_name": "",
                    "module": usage_info.get("module", ""),
                    "in_menu": False,
                    "features": features,
                    "has_explicit_privilege": True,
                    "effective_access": "PERMITIDO",
                    "decision_source": "TELEMETRY",
                    "denial_reason": "",
                    "browse_permissions": [],
                    "disabled_by_acbrowse": False,
                    "acbrowse_status": "",
                    "telemetry_calls": usage_info.get("calls", 0),
                    "feature_source": feature_source,
                }
            )

        if not routines:
            users_skipped_no_usage += 1
            continue

        reports.append(
            {
                "user": login,
                "user_id": user.get("id", ""),
                "user_depto": str(user.get("depto") or "").strip(),
                "user_name": str(user.get("name") or "").strip(),
                "total_menus": 0,
                "total_routines": len(routines),
                "groups": [],
                "access_codes": [],
                "menus": [],
                "routines_summary": routines,
                "privileges_raw": {},
                "existing_privilege_sets": [],
                "privilege_recommendations": {},
                "_telemetry_source": {
                    "enabled": True,
                    "min_calls": int(min_calls),
                    "routines_count": len(routines),
                    "features_from_existing_rules": features_from_rules,
                    "features_synthetic": features_synthetic,
                },
            }
        )

    summary = {
        "users_with_usage": len(reports),
        "users_skipped_no_usage": users_skipped_no_usage,
        "unknown_logins": unknown_logins,
        "min_calls": int(min_calls),
    }
    return reports, summary


def _build_allowed_access(reports):
    allowed_by_user = defaultdict(dict)
    allowed_by_routine = defaultdict(dict)

    for report in reports or []:
        user = normalize_user_code(report.get("user"))
        if not user:
            continue
        user_name = str(report.get("user_name") or "").strip()
        user_depto = str(report.get("user_depto") or "").strip()
        for routine_info in report.get("routines_summary", []) or []:
            routine = normalize_routine_code(routine_info.get("routine"))
            if not routine or not _allowed_access_value(routine_info.get("effective_access")):
                continue
            item = {
                "routine": routine,
                "description": str(routine_info.get("description") or "").strip(),
                "user": user,
                "user_name": user_name,
                "user_depto": user_depto,
                "effective_access": str(routine_info.get("effective_access") or "").strip(),
            }
            allowed_by_user[user][routine] = item
            allowed_by_routine[routine][user] = item

    return allowed_by_user, allowed_by_routine


def analyze_telemetry(metrics_path, reports=None, output_json_path=None, output_html_path=None):
    metrics = load_prometheus_metrics(metrics_path)
    allowed_by_user, allowed_by_routine = _build_allowed_access(reports or [])

    routine_totals = metrics["routine_totals"]
    routine_users = metrics["routine_users"]
    used_routines = set(routine_totals.keys()) | set(routine_users.keys())

    top_routines = sorted(routine_totals.values(), key=lambda item: (-item["calls"], item["routine"]))
    top_users_by_routine = {}
    for routine, users in routine_users.items():
        top_users_by_routine[routine] = sorted(users.values(), key=lambda item: (-item["calls"], item["user"]))

    unused_allowed_routines = []
    for routine, users in allowed_by_routine.items():
        if routine in used_routines:
            continue
        sample = next(iter(users.values()))
        unused_allowed_routines.append(
            {
                "routine": routine,
                "description": sample.get("description", ""),
                "allowed_users": sorted(users.keys()),
                "allowed_users_count": len(users),
            }
        )
    unused_allowed_routines.sort(key=lambda item: (-item["allowed_users_count"], item["routine"]))

    used_without_effective_access = []
    for routine, users in routine_users.items():
        for user, user_usage in users.items():
            if routine in allowed_by_user.get(user, {}):
                continue
            used_without_effective_access.append(
                {
                    "routine": routine,
                    "module": user_usage.get("module", ""),
                    "user": user,
                    "user_name": user_usage.get("user_name", ""),
                    "calls": user_usage.get("calls", 0),
                }
            )
    used_without_effective_access.sort(key=lambda item: (-item["calls"], item["routine"], item["user"]))

    result = {
        "summary": {
            "metrics_file": metrics_path,
            "reports_count": len(reports or []),
            "routines_used": len(used_routines),
            "routine_user_pairs_used": sum(len(users) for users in routine_users.values()),
            "allowed_routines": len(allowed_by_routine),
            "unused_allowed_routines": len(unused_allowed_routines),
            "used_without_effective_access": len(used_without_effective_access),
        },
        "statistics": build_statistics(metrics, reports or []),
        "top_routines": top_routines,
        "top_users_by_routine": top_users_by_routine,
        "unused_allowed_routines": unused_allowed_routines,
        "used_without_effective_access": used_without_effective_access,
    }

    if output_json_path:
        os.makedirs(os.path.dirname(output_json_path) or ".", exist_ok=True)
        with open(output_json_path, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2, ensure_ascii=False)

    if output_html_path:
        generate_telemetry_html(result, output_html_path)

    return result


def build_reports_from_export(export_json_path, progress=None):
    from src.data_importer import import_and_set_offline
    from src.database import get_connection
    from src.discovery import discover_columns_for_tables
    from src.user_mapper import UserMapper

    if not import_and_set_offline(export_json_path):
        return []

    with get_connection() as conn:
        schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
        mapper = UserMapper(schema, conn)
        users = mapper.list_non_blocked_users()
        reports = []
        for index, user in enumerate(users, start=1):
            login = str(user.get("login") or "").strip()
            if not login:
                continue
            if progress:
                progress(index, len(users), login)
            with redirect_stdout(io.StringIO()):
                report = mapper.build_full_report(login)
            if report:
                reports.append(report)
        return reports


def analyze_export_telemetry(metrics_path, export_json_path, output_dir=OUTPUT_DIR, progress=None):
    reports = build_reports_from_export(export_json_path, progress=progress)
    output_json_path = os.path.join(output_dir, "telemetry_analysis.json")
    output_html_path = os.path.join(output_dir, "telemetry_analysis.html")
    return analyze_telemetry(metrics_path, reports=reports, output_json_path=output_json_path, output_html_path=output_html_path)


def _table_rows(items, columns, limit=None):
    rows = []
    for item in (items or [])[:limit]:
        cells = "".join(f"<td>{html.escape(str(item.get(col, '')))}</td>" for col in columns)
        rows.append(f"<tr>{cells}</tr>")
    return "\n".join(rows) or f"<tr><td colspan=\"{len(columns)}\">Nenhum registro encontrado</td></tr>"


CHART_JS_CDN = "https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"


def _chart_js_script():
    asset = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "chart.umd.min.js")
    if os.path.exists(asset):
        with open(asset, "r", encoding="utf-8") as f:
            return "<script>" + f.read() + "</script>"
    return f'<script src="{CHART_JS_CDN}"></script>'


def _json(value):
    return json_for_script_tag(value)


def _profile_badge(profile):
    label = str(profile or "medio").lower()
    return f'<span class="badge badge-{html.escape(label)}">{html.escape(str(profile or "medio"))}</span>'


def _stats_table(label, stats):
    rows = []
    for key in ("count", "sum", "mean", "median", "stddev", "min", "max", "p25", "p75", "p90", "p95", "p99"):
        rows.append(f"<tr><th>{key}</th><td>{html.escape(str(stats.get(key, 0)))}</td></tr>")
    body = "".join(rows)
    return f'<div class="stat-table"><h3>{html.escape(str(label))}</h3><table><tbody>{body}</tbody></table></div>'


def _dept_rows(departments):
    rows = []
    for item in departments or []:
        mean = item.get("mean_calls_per_user", 0)
        user_stats = item.get("user_stats", {}) or {}
        top_routine = (item.get("top_routines") or [{}])[0]
        cells = [
            item.get("depto"),
            item.get("calls"),
            f"{round(float(item.get('share', 0) or 0) * 100, 1)}%",
            item.get("active_users"),
            item.get("distinct_routines"),
            item.get("distinct_modules"),
            mean,
            user_stats.get("median", 0),
            top_routine.get("routine", ""),
        ]
        rows.append("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in cells) + "</tr>")
    return "\n".join(rows) or '<tr><td colspan="9">Nenhum departamento mapeado</td></tr>'


def _user_rank_rows(users):
    rows = []
    for u in users or []:
        dept = str(u.get("depto") or "")
        conc = round(float(u.get("concentration_top5", 0) or 0) * 100, 1)
        cells = [
            u.get("user"),
            u.get("user_name"),
            dept,
            u.get("total_calls"),
            u.get("distinct_routines"),
            u.get("distinct_modules"),
            u.get("top_routine"),
            f"{conc}%",
        ]
        badge = _profile_badge(u.get("profile"))
        rows.append(
            f'<tr data-dept="{html.escape(dept)}">'
            + "".join(f"<td>{html.escape(str(c))}</td>" for c in cells)
            + f"<td>{badge}</td></tr>"
        )
    return "\n".join(rows) or '<tr><td colspan="9">Nenhum usuario com uso registrado</td></tr>'


def _no_access_rows(items, dept_map):
    rows = []
    for item in items or []:
        user = str(item.get("user") or "")
        dept = dept_map.get(user, "NAO MAPEADO")
        cells = [item.get("routine"), item.get("module"), user, item.get("user_name"), item.get("calls")]
        rows.append(
            f'<tr data-dept="{html.escape(dept)}">'
            + "".join(f"<td>{html.escape(str(c))}</td>" for c in cells)
            + "</tr>"
        )
    return "\n".join(rows) or '<tr><td colspan="5">Nenhum registro encontrado</td></tr>'


def _cross_matrix_rows(cross):
    departments = cross.get("departments", []) or []
    modules = cross.get("modules", []) or []
    matrix = cross.get("matrix", {}) or {}
    header = "".join(f"<th>{html.escape(str(m))}</th>" for m in modules)
    rows = []
    for dept in departments:
        cells = "".join(f"<td>{html.escape(str(matrix.get(dept, {}).get(m, 0)))}</td>" for m in modules)
        rows.append(f"<tr><th>{html.escape(str(dept))}</th>{cells}</tr>")
    return header, "\n".join(rows)


def _build_chart_data(result):
    stats = result.get("statistics", {}) or {}
    by_department = stats.get("by_department", []) or []
    by_module = stats.get("by_module", []) or []
    histogram = stats.get("usage_histogram", []) or []

    top_routines = (result.get("top_routines", []) or [])[:15]
    total_top = sum(int(i.get("calls", 0)) for i in top_routines)
    cumulative = 0.0
    pareto_data = []
    for item in top_routines:
        cumulative += int(item.get("calls", 0))
        pareto_data.append(round(cumulative / total_top * 100, 2) if total_top else 0)

    return {
        "top_routines": {
            "labels": [i.get("routine") for i in top_routines],
            "data": [int(i.get("calls", 0)) for i in top_routines],
        },
        "dept": {
            "labels": [d.get("depto") for d in by_department],
            "data": [int(d.get("calls", 0)) for d in by_department],
        },
        "module": {
            "labels": [m.get("module") for m in by_module],
            "data": [int(m.get("calls", 0)) for m in by_module],
        },
        "pareto": {
            "labels": [i.get("routine") for i in top_routines],
            "data": pareto_data,
        },
        "histogram": {
            "labels": [h.get("label") for h in histogram],
            "data": [int(h.get("count", 0)) for h in histogram],
        },
    }


def generate_telemetry_html(result, output_path):
    summary = result.get("summary", {})
    stats = result.get("statistics", {}) or {}
    global_stats = stats.get("global", {}) or {}
    by_department = stats.get("by_department", []) or []
    by_user = stats.get("by_user", []) or []
    cross = stats.get("cross_department_module", {}) or {}
    user_distribution = stats.get("user_distribution", {}) or {}
    routine_distribution = stats.get("routine_distribution", {}) or {}
    concentration_users = stats.get("concentration_users", {}) or {}
    concentration_routines = stats.get("concentration_routines", {}) or {}
    unknown_users = stats.get("unknown_users", []) or []

    top_users_rows = []
    for routine, users in result.get("top_users_by_routine", {}).items():
        for user in users[:5]:
            top_users_rows.append({"routine": routine, **user})

    user_dept_map = {u.get("user"): u.get("depto", "") for u in by_user}
    chart_data = _build_chart_data(result)

    css = """
body { font-family: Segoe UI, Arial, sans-serif; background: #111827; color: #e5e7eb; margin: 0; padding: 24px; }
h1 { margin-bottom: 4px; }
h2 { margin-top: 34px; border-bottom: 1px solid #374151; padding-bottom: 6px; }
h3 { margin: 0 0 8px; font-size: 14px; color: #93c5fd; }
.muted { color: #9ca3af; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin: 20px 0; }
.card { background: #1f2937; border: 1px solid #374151; border-radius: 10px; padding: 16px; }
.card span { color: #9ca3af; font-size: 12px; }
.card strong { display: block; font-size: 26px; color: #38bdf8; }
.card small { color: #9ca3af; font-size: 11px; }
table { width: 100%; border-collapse: collapse; margin: 14px 0 26px; background: #1f2937; border-radius: 10px; overflow: hidden; }
th, td { padding: 9px 10px; border-bottom: 1px solid #374151; text-align: left; font-size: 13px; }
th { background: #0f172a; color: #93c5fd; }
tr:hover { background: #263244; }
.charts { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 16px; margin: 20px 0; }
.chart-box { background: #1f2937; border: 1px solid #374151; border-radius: 10px; padding: 16px; }
.chart-box h3 { margin-bottom: 12px; }
.chart-box canvas { max-height: 300px; }
.filters { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; margin: 20px 0; }
.filters label { color: #9ca3af; font-size: 13px; }
.filters select, .filters input { background: #1f2937; color: #e5e7eb; border: 1px solid #374151; border-radius: 8px; padding: 8px 10px; font-size: 13px; }
.badge { padding: 2px 8px; border-radius: 10px; font-size: 11px; font-weight: 600; text-transform: uppercase; }
.badge-leve { background: #065f46; color: #6ee7b7; }
.badge-medio { background: #78350f; color: #fcd34d; }
.badge-pesado { background: #7f1d1d; color: #fca5a5; }
.stat-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; margin: 20px 0; }
.stat-table { background: #1f2937; border: 1px solid #374151; border-radius: 10px; padding: 16px; }
.stat-table table { margin: 0; background: transparent; }
.stat-table th, .stat-table td { font-size: 12px; padding: 5px 8px; }
.matrix-wrap { overflow-x: auto; }
.matrix-wrap table th:first-child { position: sticky; left: 0; background: #0f172a; }
"""

    body_parts = []
    body_parts.append('<h1>Analise de Telemetria Protheus</h1>')
    body_parts.append(f'<div class="muted">Arquivo: {html.escape(str(summary.get("metrics_file", "")))}</div>')

    body_parts.append('<div class="cards">')
    body_parts.append(f'<div class="card"><span>Rotinas usadas</span><strong>{summary.get("routines_used", 0)}</strong></div>')
    body_parts.append(f'<div class="card"><span>Usuarios x rotinas</span><strong>{summary.get("routine_user_pairs_used", 0)}</strong></div>')
    body_parts.append(f'<div class="card"><span>Rotinas liberadas</span><strong>{summary.get("allowed_routines", 0)}</strong></div>')
    body_parts.append(f'<div class="card"><span>Liberadas sem uso</span><strong>{summary.get("unused_allowed_routines", 0)}</strong></div>')
    body_parts.append(f'<div class="card"><span>Uso sem acesso efetivo</span><strong>{summary.get("used_without_effective_access", 0)}</strong></div>')
    body_parts.append('</div>')

    body_parts.append('<div class="cards">')
    body_parts.append(f'<div class="card"><span>Total de chamadas</span><strong>{global_stats.get("total_calls", 0)}</strong></div>')
    body_parts.append(f'<div class="card"><span>Usuarios ativos</span><strong>{global_stats.get("distinct_users", 0)}</strong></div>')
    body_parts.append(f'<div class="card"><span>Rotinas distintas</span><strong>{global_stats.get("distinct_routines", 0)}</strong></div>')
    body_parts.append(f'<div class="card"><span>Modulos</span><strong>{global_stats.get("distinct_modules", 0)}</strong></div>')
    body_parts.append(f'<div class="card"><span>Departamentos</span><strong>{global_stats.get("distinct_departments", 0)}</strong></div>')
    body_parts.append(f'<div class="card"><span>Media chamadas/usuario</span><strong>{user_distribution.get("mean", 0)}</strong></div>')
    body_parts.append(f'<div class="card"><span>Mediana chamadas/usuario</span><strong>{user_distribution.get("median", 0)}</strong></div>')
    body_parts.append('</div>')

    body_parts.append('<div class="cards">')
    body_parts.append(f'<div class="card"><span>Gini rotinas</span><strong>{concentration_routines.get("gini", 0)}</strong><small>concentracao de chamadas</small></div>')
    body_parts.append(f'<div class="card"><span>Gini usuarios</span><strong>{concentration_users.get("gini", 0)}</strong><small>concentracao de chamadas</small></div>')
    body_parts.append(f'<div class="card"><span>Top 20% rotinas</span><strong>{round(float(concentration_routines.get("pareto", {}).get("share", 0) or 0) * 100, 1)}%</strong><small>das chamadas</small></div>')
    body_parts.append(f'<div class="card"><span>Top 20% usuarios</span><strong>{round(float(concentration_users.get("pareto", {}).get("share", 0) or 0) * 100, 1)}%</strong><small>das chamadas</small></div>')
    body_parts.append(f'<div class="card"><span>Usuarios nao mapeados</span><strong>{len(unknown_users)}</strong><small>sem departamento no export</small></div>')
    body_parts.append('</div>')

    body_parts.append('<h2>Graficos</h2>')
    body_parts.append('<div class="charts">')
    body_parts.append('<div class="chart-box"><h3>Top 15 rotinas (chamadas)</h3><canvas id="chartTopRoutines"></canvas></div>')
    body_parts.append('<div class="chart-box"><h3>Chamadas por departamento</h3><canvas id="chartDept"></canvas></div>')
    body_parts.append('<div class="chart-box"><h3>Chamadas por modulo</h3><canvas id="chartModule"></canvas></div>')
    body_parts.append('<div class="chart-box"><h3>Curva de Pareto (acumulado %)</h3><canvas id="chartPareto"></canvas></div>')
    body_parts.append('<div class="chart-box"><h3>Usuarios por faixa de chamadas</h3><canvas id="chartHistogram"></canvas></div>')
    body_parts.append('</div>')

    body_parts.append('<h2>Estatisticas descritivas</h2>')
    body_parts.append('<div class="stat-row">')
    body_parts.append(_stats_table("Chamadas por rotina", routine_distribution))
    body_parts.append(_stats_table("Chamadas por usuario", user_distribution))
    body_parts.append('</div>')

    body_parts.append('<h2>Por departamento</h2>')
    body_parts.append('<table><thead><tr><th>depto</th><th>calls</th><th>share</th><th>usuarios</th><th>rotinas</th><th>modulos</th><th>media/usuario</th><th>mediana/usuario</th><th>rotina top</th></tr></thead><tbody>')
    body_parts.append(_dept_rows(by_department))
    body_parts.append('</tbody></table>')

    cross_header, cross_rows = _cross_matrix_rows(cross)
    body_parts.append('<h2>Matriz departamento x modulo (chamadas)</h2>')
    body_parts.append('<div class="matrix-wrap"><table><thead><tr><th>depto</th>')
    body_parts.append(cross_header)
    body_parts.append('</tr></thead><tbody>')
    body_parts.append(cross_rows)
    body_parts.append('</tbody></table></div>')

    body_parts.append('<h2>Por usuario</h2>')
    body_parts.append('<div class="filters">')
    body_parts.append('<label for="deptFilter">Departamento:</label>')
    body_parts.append('<select id="deptFilter"><option value="TODOS">TODOS</option></select>')
    body_parts.append('<label for="userSearch">Buscar:</label>')
    body_parts.append('<input id="userSearch" type="text" placeholder="login ou nome..." oninput="applyFilters()">')
    body_parts.append('</div>')
    body_parts.append('<table id="userTable"><thead><tr><th>user</th><th>user_name</th><th>depto</th><th>calls</th><th>rotinas</th><th>modulos</th><th>rotina top</th><th>conc. top5</th><th>perfil</th></tr></thead><tbody>')
    body_parts.append(_user_rank_rows(by_user))
    body_parts.append('</tbody></table>')

    body_parts.append('<h2>Top rotinas</h2>')
    body_parts.append('<table><thead><tr><th>routine</th><th>module</th><th>calls</th></tr></thead><tbody>')
    body_parts.append(_table_rows(result.get('top_routines', []), ['routine', 'module', 'calls'], limit=50))
    body_parts.append('</tbody></table>')

    body_parts.append('<h2>Top usuarios por rotina</h2>')
    body_parts.append('<table><thead><tr><th>routine</th><th>user</th><th>user_name</th><th>module</th><th>calls</th></tr></thead><tbody>')
    body_parts.append(_table_rows(top_users_rows, ['routine', 'user', 'user_name', 'module', 'calls'], limit=200))
    body_parts.append('</tbody></table>')

    body_parts.append('<h2>Candidatas a descarte na criacao de regras</h2>')
    body_parts.append('<table><thead><tr><th>routine</th><th>description</th><th>allowed_users_count</th><th>allowed_users</th></tr></thead><tbody>')
    body_parts.append(_table_rows(result.get('unused_allowed_routines', []), ['routine', 'description', 'allowed_users_count', 'allowed_users'], limit=200))
    body_parts.append('</tbody></table>')

    body_parts.append('<h2>Uso sem acesso efetivo mapeado</h2>')
    body_parts.append('<table id="noAccessTable"><thead><tr><th>routine</th><th>module</th><th>user</th><th>user_name</th><th>calls</th></tr></thead><tbody>')
    body_parts.append(_no_access_rows(result.get('used_without_effective_access', []), user_dept_map))
    body_parts.append('</tbody></table>')

    if unknown_users:
        body_parts.append('<h2>Logins da telemetria sem usuario mapeado no export</h2>')
        body_parts.append('<table><thead><tr><th>login</th></tr></thead><tbody>')
        body_parts.append("\n".join(f"<tr><td>{html.escape(str(u))}</td></tr>" for u in unknown_users))
        body_parts.append('</tbody></table>')

    js_logic = """
const PALETTE = ['#38bdf8','#a78bfa','#34d399','#fbbf24','#f87171','#22d3ee','#f472b6','#4ade80','#fb923c','#94a3b8','#818cf8','#2dd4bf','#e879f9','#fca5a5','#a3e635'];

function baseOptions() {
  return {
    responsive: true,
    maintainAspectRatio: false,
    plugins: { legend: { display: false } },
    scales: {
      x: { ticks: { color: '#9ca3af' }, grid: { color: '#374151' } },
      y: { ticks: { color: '#9ca3af' }, grid: { color: '#374151' } }
    }
  };
}

function makeBar(id, labels, data, color) {
  var el = document.getElementById(id);
  if (!el || !window.Chart) return;
  new Chart(el, {
    type: 'bar',
    data: { labels: labels, datasets: [{ data: data, backgroundColor: color || PALETTE[0], borderRadius: 4 }] },
    options: baseOptions()
  });
}

function makeDoughnut(id, labels, data) {
  var el = document.getElementById(id);
  if (!el || !window.Chart) return;
  new Chart(el, {
    type: 'doughnut',
    data: { labels: labels, datasets: [{ data: data, backgroundColor: PALETTE }] },
    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: 'right', labels: { color: '#e5e7eb' } } } }
  });
}

function makeLine(id, labels, data) {
  var el = document.getElementById(id);
  if (!el || !window.Chart) return;
  new Chart(el, {
    type: 'line',
    data: { labels: labels, datasets: [{ data: data, borderColor: '#fbbf24', backgroundColor: 'rgba(251,191,36,0.15)', fill: true, tension: 0.3 }] },
    options: Object.assign(baseOptions(), { plugins: { legend: { display: false }, tooltip: { callbacks: { label: function(c){ return c.parsed.y + '%'; } } } } })
  });
}

function applyFilters() {
  var dept = document.getElementById('deptFilter').value;
  var q = (document.getElementById('userSearch').value || '').toUpperCase();
  document.querySelectorAll('#userTable tbody tr').forEach(function(tr){
    var d = tr.getAttribute('data-dept') || '';
    var text = tr.textContent.toUpperCase();
    var okDept = dept === 'TODOS' || d === dept;
    var okText = !q || text.indexOf(q) >= 0;
    tr.style.display = (okDept && okText) ? '' : 'none';
  });
  document.querySelectorAll('#noAccessTable tbody tr').forEach(function(tr){
    var d = tr.getAttribute('data-dept') || '';
    tr.style.display = (dept === 'TODOS' || d === dept) ? '' : 'none';
  });
}

(function populateDeptFilter(){
  var sel = document.getElementById('deptFilter');
  if (!sel) return;
  ALL_DEPTS.forEach(function(d){
    var opt = document.createElement('option');
    opt.value = d;
    opt.textContent = d;
    sel.appendChild(opt);
  });
  sel.addEventListener('change', applyFilters);
})();

makeBar('chartTopRoutines', CHART_DATA.top_routines.labels, CHART_DATA.top_routines.data, PALETTE[0]);
makeBar('chartDept', CHART_DATA.dept.labels, CHART_DATA.dept.data, PALETTE[1]);
makeDoughnut('chartModule', CHART_DATA.module.labels, CHART_DATA.module.data);
makeLine('chartPareto', CHART_DATA.pareto.labels, CHART_DATA.pareto.data);
makeBar('chartHistogram', CHART_DATA.histogram.labels, CHART_DATA.histogram.data, PALETTE[2]);
"""

    js = (
        "const CHART_DATA = " + _json(chart_data) + ";\n"
        "const USER_DEPTS = " + _json(user_dept_map) + ";\n"
        "const ALL_DEPTS = " + _json([d.get("depto") for d in by_department]) + ";\n"
        + js_logic
    )

    html_content = (
        '<!DOCTYPE html>\n<html lang="pt-BR">\n<head>\n'
        '<meta charset="UTF-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        '<title>Analise de Telemetria Protheus</title>\n'
        '<style>' + css + '</style>\n</head>\n<body>\n'
        + "\n".join(body_parts)
        + "\n" + _chart_js_script()
        + "\n<script>\n" + js + "\n</script>\n</body>\n</html>"
    )

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_content)
    return output_path

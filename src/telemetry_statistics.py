import math
from collections import defaultdict

UNMAPPED_DEPARTMENT = "NAO MAPEADO"

USER_CALL_BUCKETS = [
    (0, 0, "0"),
    (1, 10, "1-10"),
    (11, 50, "11-50"),
    (51, 100, "51-100"),
    (101, 500, "101-500"),
    (501, 1000, "501-1000"),
    (1001, None, "1001+"),
]


def _as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _as_int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _round(value, digits=2):
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return 0.0


def _percentile(sorted_values, percentile):
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (percentile / 100.0) * (len(sorted_values) - 1)
    lower = int(math.floor(rank))
    upper = int(math.ceil(rank))
    if lower == upper:
        return sorted_values[lower]
    weight = rank - lower
    return sorted_values[lower] * (1.0 - weight) + sorted_values[upper] * weight


def compute_descriptive_stats(values):
    """Calcula estatisticas descritivas de uma sequencia de valores numericos."""
    cleaned = sorted(_as_float(v) for v in (values or []))
    empty = {
        "count": 0,
        "sum": 0,
        "mean": 0.0,
        "median": 0.0,
        "stddev": 0.0,
        "variance": 0.0,
        "min": 0.0,
        "max": 0.0,
        "p25": 0.0,
        "p75": 0.0,
        "p90": 0.0,
        "p95": 0.0,
        "p99": 0.0,
    }
    if not cleaned:
        return empty

    n = len(cleaned)
    total = sum(cleaned)
    mean = total / n
    median = _percentile(cleaned, 50)

    if n > 1:
        variance = sum((x - mean) ** 2 for x in cleaned) / n
    else:
        variance = 0.0

    return {
        "count": n,
        "sum": _round(total),
        "mean": _round(mean),
        "median": _round(median),
        "stddev": _round(math.sqrt(variance)),
        "variance": _round(variance),
        "min": _round(cleaned[0]),
        "max": _round(cleaned[-1]),
        "p25": _round(_percentile(cleaned, 25)),
        "p75": _round(_percentile(cleaned, 75)),
        "p90": _round(_percentile(cleaned, 90)),
        "p95": _round(_percentile(cleaned, 95)),
        "p99": _round(_percentile(cleaned, 99)),
    }


def gini_coefficient(values):
    """Coeficiente de Gini (0 = distribuicao uniforme, 1 = concentracao total)."""
    vals = sorted(_as_float(v) for v in (values or []))
    n = len(vals)
    total = sum(vals)
    if n == 0 or total <= 0:
        return 0.0
    numerator = sum((i + 1) * x for i, x in enumerate(vals))
    gini = (2.0 * numerator) / (n * total) - (n + 1) / n
    return max(0.0, min(1.0, gini))


def hhi(values):
    """Indice Herfindahl-Hirschman normalizado (0 a 1)."""
    vals = [_as_float(v) for v in (values or [])]
    total = sum(vals)
    n = len(vals)
    if n == 0 or total <= 0:
        return 0.0
    if n == 1:
        return 1.0
    shares = [v / total for v in vals]
    hhi = sum(s * s for s in shares)
    return (hhi - 1.0 / n) / (1.0 - 1.0 / n)


def pareto(values, top_fraction=0.2):
    """Proporcao do total concentrada nos maiores valores (top 20% por padrao)."""
    vals = sorted((_as_float(v) for v in (values or [])), reverse=True)
    total = sum(vals)
    n = len(vals)
    if n == 0 or total <= 0:
        return {
            "top_count": 0,
            "top_fraction": top_fraction,
            "share": 0.0,
            "items_for_80pct": 0,
            "share_of_items_for_80pct": 0.0,
        }

    top_count = max(1, int(math.ceil(n * top_fraction)))
    top_share = sum(vals[:top_count]) / total

    cumulative = 0.0
    items_for_80pct = 0
    for i, value in enumerate(vals, start=1):
        cumulative += value
        if cumulative >= 0.8 * total:
            items_for_80pct = i
            break
    if items_for_80pct == 0:
        items_for_80pct = n

    return {
        "top_count": top_count,
        "top_fraction": top_fraction,
        "share": _round(top_share, 4),
        "items_for_80pct": items_for_80pct,
        "share_of_items_for_80pct": _round(items_for_80pct / n, 4),
    }


def compute_concentration(values, top_fraction=0.2):
    """Consolida gini, hhi e pareto em um unico bloco."""
    return {
        "gini": _round(gini_coefficient(values), 4),
        "hhi": _round(hhi(values), 4),
        "pareto": pareto(values, top_fraction=top_fraction),
    }


def build_usage_histogram(values, buckets=None):
    """Distribui valores em faixas predefinidas, devolvendo contagem por faixa."""
    bucket_defs = buckets or USER_CALL_BUCKETS
    histogram = []
    for lower, upper, label in bucket_defs:
        if upper is None:
            count = sum(1 for v in values if _as_float(v) >= lower)
        else:
            count = sum(1 for v in values if lower <= _as_float(v) <= upper)
        histogram.append({"label": label, "min": lower, "max": upper, "count": count})
    return histogram


def classify_user_profile(calls, low_threshold, high_threshold):
    """Classifica um usuario em leve/medio/pesado a partir dos percentis."""
    if high_threshold <= low_threshold:
        return "medio"
    if calls >= high_threshold:
        return "pesado"
    if calls <= low_threshold:
        return "leve"
    return "medio"


def _user_maps(reports):
    dept_by_user = {}
    name_by_user = {}
    for report in (reports or []):
        login = str(report.get("user") or "").strip().lower()
        if not login:
            continue
        dept_by_user[login] = str(report.get("user_depto") or "").strip()
        name_by_user[login] = str(report.get("user_name") or "").strip()
    return dept_by_user, name_by_user


def _resolve_department(user, dept_by_user):
    dept = str(dept_by_user.get(user) or "").strip()
    return dept or UNMAPPED_DEPARTMENT


def _build_user_usage(metrics):
    """Consolida o uso por usuario a partir de routine_users."""
    routine_users = (metrics or {}).get("routine_users", {}) or {}
    user_calls = defaultdict(int)
    user_routines = defaultdict(set)
    user_modules = defaultdict(set)
    user_name_label = {}
    for routine, users in routine_users.items():
        routine_code = str(routine or "").strip().upper()
        for user_key, info in (users or {}).items():
            user = str(user_key or "").strip().lower()
            calls = _as_int((info or {}).get("calls"))
            user_calls[user] += calls
            if routine_code:
                user_routines[user].add(routine_code)
            module = str((info or {}).get("module") or "").strip()
            if module:
                user_modules[user].add(module)
            user_name = str((info or {}).get("user_name") or "").strip()
            if user_name:
                user_name_label[user] = user_name
    return user_calls, user_routines, user_modules, user_name_label


def _build_routine_usage(metrics):
    """Consolida o uso por rotina a partir de routine_totals (com fallback em routine_users)."""
    routine_totals = (metrics or {}).get("routine_totals", {}) or {}
    routine_users = (metrics or {}).get("routine_users", {}) or {}

    routine_calls = defaultdict(int)
    routine_module = {}
    for routine, item in routine_totals.items():
        routine_code = str(routine or "").strip().upper()
        if not routine_code:
            continue
        routine_calls[routine_code] += _as_int((item or {}).get("calls"))
        module = str((item or {}).get("module") or "").strip()
        if module:
            routine_module[routine_code] = module

    routine_distinct_users = {}
    for routine, users in routine_users.items():
        routine_code = str(routine or "").strip().upper()
        if not routine_code:
            continue
        routine_distinct_users[routine_code] = len(users or {})
        if routine_calls.get(routine_code, 0) == 0:
            routine_calls[routine_code] = sum(
                _as_int((info or {}).get("calls")) for info in (users or {}).values()
            )

    return dict(routine_calls), routine_module, routine_distinct_users


def aggregate_by_module(metrics):
    """Totaliza chamadas por modulo (rotinas e usuarios distintos)."""
    routine_users = (metrics or {}).get("routine_users", {}) or {}
    routine_totals = (metrics or {}).get("routine_totals", {}) or {}

    module_calls = defaultdict(int)
    module_routines = defaultdict(set)
    module_users = defaultdict(set)

    for routine, item in routine_totals.items():
        routine_code = str(routine or "").strip().upper()
        module = str((item or {}).get("module") or "").strip() or "NAO MAPEADO"
        module_calls[module] += _as_int((item or {}).get("calls"))
        if routine_code:
            module_routines[module].add(routine_code)

    for routine, users in routine_users.items():
        routine_code = str(routine or "").strip().upper()
        for user_key, info in (users or {}).items():
            user = str(user_key or "").strip().lower()
            module = str((info or {}).get("module") or "").strip() or "NAO MAPEADO"
            if user:
                module_users[module].add(user)
            if routine_code:
                module_routines[module].add(routine_code)

    total_calls = sum(module_calls.values())
    result = []
    for module in sorted(module_calls.keys()):
        calls = module_calls[module]
        result.append({
            "module": module,
            "calls": calls,
            "distinct_routines": len(module_routines.get(module, set())),
            "distinct_users": len(module_users.get(module, set())),
            "share": _round(calls / total_calls, 4) if total_calls else 0.0,
        })
    result.sort(key=lambda item: (-item["calls"], item["module"]))
    return result


def aggregate_by_user(metrics, reports, top_routines=5):
    """Consolida o uso por usuario com depto, concentracao e perfil."""
    dept_by_user, name_by_user = _user_maps(reports)
    user_calls, user_routines, user_modules, user_name_label = _build_user_usage(metrics)

    if not user_calls:
        return [], {"p33": 0, "p67": 0}

    calls_list = list(user_calls.values())
    sorted_calls = sorted(calls_list)
    p33 = _percentile(sorted_calls, 33)
    p67 = _percentile(sorted_calls, 67)

    entries = []
    for user, total_calls in user_calls.items():
        routines = user_routines.get(user, set())
        modules = user_modules.get(user, set())
        name = name_by_user.get(user) or user_name_label.get(user) or ""

        per_routine_calls = {}
        routine_users = (metrics or {}).get("routine_users", {}) or {}
        for routine, users in routine_users.items():
            routine_code = str(routine or "").strip().upper()
            info = (users or {}).get(user)
            if info:
                per_routine_calls[routine_code] = _as_int(info.get("calls"))

        top_by_calls = sorted(
            per_routine_calls.items(), key=lambda kv: (-kv[1], kv[0])
        )[:top_routines]
        top_total = sum(calls for _, calls in top_by_calls)
        concentration = (top_total / total_calls) if total_calls else 0.0

        entries.append({
            "user": user,
            "user_name": name,
            "depto": _resolve_department(user, dept_by_user),
            "total_calls": total_calls,
            "distinct_routines": len(routines),
            "distinct_modules": len(modules),
            "top_routine": top_by_calls[0][0] if top_by_calls else "",
            "top_routine_calls": top_by_calls[0][1] if top_by_calls else 0,
            "top_routines": [{"routine": r, "calls": c} for r, c in top_by_calls],
            "concentration_top5": _round(concentration, 4),
            "profile": classify_user_profile(total_calls, p33, p67),
        })

    entries.sort(key=lambda item: (-item["total_calls"], item["user"]))
    return entries, {"p33": _round(p33), "p67": _round(p67)}


def aggregate_by_department(metrics, reports, top_routines=10, top_users=10):
    """Consolida o uso por departamento: totais, top rotinas e top usuarios."""
    dept_by_user, name_by_user = _user_maps(reports)
    user_calls, user_routines, user_modules, user_name_label = _build_user_usage(metrics)

    dept_calls = defaultdict(int)
    dept_users = defaultdict(set)
    dept_routines = defaultdict(set)
    dept_modules = defaultdict(set)
    dept_user_calls = defaultdict(dict)
    dept_routine_calls = defaultdict(lambda: defaultdict(int))
    dept_routine_users = defaultdict(lambda: defaultdict(set))
    dept_routine_module = {}

    routine_users = (metrics or {}).get("routine_users", {}) or {}

    for user, total_calls in user_calls.items():
        dept = _resolve_department(user, dept_by_user)
        dept_calls[dept] += total_calls
        dept_users[dept].add(user)
        dept_user_calls[dept][user] = total_calls
        dept_routines[dept].update(user_routines.get(user, set()))
        dept_modules[dept].update(user_modules.get(user, set()))

    for routine, users in routine_users.items():
        routine_code = str(routine or "").strip().upper()
        for user_key, info in (users or {}).items():
            user = str(user_key or "").strip().lower()
            dept = _resolve_department(user, dept_by_user)
            calls = _as_int((info or {}).get("calls"))
            dept_routine_calls[dept][routine_code] += calls
            dept_routine_users[dept][routine_code].add(user)
            module = str((info or {}).get("module") or "").strip()
            if routine_code and module:
                dept_routine_module[(dept, routine_code)] = module

    total_calls_all = sum(dept_calls.values())
    entries = []
    for dept in sorted(dept_calls.keys()):
        calls = dept_calls[dept]
        user_counts = sorted(
            dept_user_calls[dept].items(), key=lambda kv: (-kv[1], kv[0])
        )
        routine_counts = sorted(
            dept_routine_calls[dept].items(), key=lambda kv: (-kv[1], kv[0])
        )[:top_routines]
        top_users_list = [
            {
                "user": user,
                "user_name": name_by_user.get(user) or user_name_label.get(user) or "",
                "calls": user_calls_val,
            }
            for user, user_calls_val in user_counts[:top_users]
        ]
        top_routines_list = [
            {
                "routine": routine,
                "module": dept_routine_module.get((dept, routine), ""),
                "calls": routine_calls_val,
                "distinct_users": len(dept_routine_users[dept].get(routine, set())),
            }
            for routine, routine_calls_val in routine_counts
        ]

        dept_user_call_values = list(dept_user_calls[dept].values())
        entries.append({
            "depto": dept,
            "calls": calls,
            "share": _round(calls / total_calls_all, 4) if total_calls_all else 0.0,
            "active_users": len(dept_users[dept]),
            "distinct_routines": len(dept_routines[dept]),
            "distinct_modules": len(dept_modules[dept]),
            "mean_calls_per_user": _round(calls / len(dept_users[dept]), 2) if dept_users[dept] else 0.0,
            "user_stats": compute_descriptive_stats(dept_user_call_values),
            "top_routines": top_routines_list,
            "top_users": top_users_list,
        })

    entries.sort(key=lambda item: (-item["calls"], item["depto"]))
    return entries


def cross_department_module(metrics, reports):
    """Matriz departamento x modulo com total de chamadas."""
    dept_by_user, _ = _user_maps(reports)
    user_calls, _, user_modules, _ = _build_user_usage(metrics)

    routine_users = (metrics or {}).get("routine_users", {}) or {}
    matrix = defaultdict(lambda: defaultdict(int))
    for routine, users in routine_users.items():
        for user_key, info in (users or {}).items():
            user = str(user_key or "").strip().lower()
            dept = _resolve_department(user, dept_by_user)
            module = str((info or {}).get("module") or "").strip() or "NAO MAPEADO"
            matrix[dept][module] += _as_int((info or {}).get("calls"))

    modules = set()
    for dept, module_map in matrix.items():
        modules.update(module_map.keys())

    return {
        "departments": sorted(matrix.keys()),
        "modules": sorted(modules),
        "matrix": {dept: dict(module_map) for dept, module_map in matrix.items()},
    }


def build_statistics(metrics, reports):
    """Orquestra todos os blocos estatisticos para o relatorio de telemetria."""
    dept_by_user, _ = _user_maps(reports)

    user_calls, _, _, _ = _build_user_usage(metrics)
    routine_calls, routine_module, routine_distinct_users = _build_routine_usage(metrics)

    user_call_values = list(user_calls.values())
    routine_call_values = list(routine_calls.values())

    by_user, profile_thresholds = aggregate_by_user(metrics, reports)
    by_department = aggregate_by_department(metrics, reports)
    by_module = aggregate_by_module(metrics)

    unknown_users = sorted(
        user for user in user_calls.keys() if _resolve_department(user, dept_by_user) == UNMAPPED_DEPARTMENT
    )

    return {
        "global": {
            "total_calls": _as_int(sum(routine_call_values)),
            "total_user_calls": _as_int(sum(user_call_values)),
            "distinct_routines": len(routine_calls),
            "distinct_users": len(user_calls),
            "distinct_departments": len(by_department),
            "distinct_modules": len(by_module),
        },
        "routine_distribution": compute_descriptive_stats(routine_call_values),
        "user_distribution": compute_descriptive_stats(user_call_values),
        "concentration_routines": compute_concentration(routine_call_values),
        "concentration_users": compute_concentration(user_call_values),
        "usage_histogram": build_usage_histogram(user_call_values),
        "profile_thresholds": profile_thresholds,
        "by_department": by_department,
        "by_user": by_user,
        "by_module": by_module,
        "cross_department_module": cross_department_module(metrics, reports),
        "unknown_users": unknown_users,
        "top_routines_detail": [
            {
                "routine": routine,
                "calls": calls,
                "module": routine_module.get(routine, ""),
                "distinct_users": routine_distinct_users.get(routine, 0),
            }
            for routine, calls in sorted(routine_calls.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
    }

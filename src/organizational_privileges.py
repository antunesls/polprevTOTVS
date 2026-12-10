import os
import re
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import src.config as cfg
from src.config import OUTPUT_DIR
from src.discovery import column_exists
from src.database import fetch_all, fetch_dicts
from src.sql_utils import (
    RollbackPlan,
    get_max_id,
    id_collision_guard,
    insert_lines_at,
    max_auto_rule_sequence,
    next_rule_sequence,
    reserve_rule_sequence,
    rollback_path_for,
    sql_literal,
    transaction_begin,
    transaction_end,
)
from src.privilege_generator import build_negation_group_section, negation_group_rollback, extract_auto_rule_sequence, format_auto_rule_id, save_report_json
from src.tier3 import apply_department_canonicalization, build_department_common_routines, load_existing_rules, load_routine_linked_users, match_profile_to_existing_rules, normalize_tier3_sets, routine_code, routine_permissions
from src.diagnostics import report_failure

C = {
    "reset": "\033[0m",   "bold": "\033[1m",
    "dim": "\033[2m",     "red": "\033[91m",
    "green": "\033[92m",  "yellow": "\033[93m",
    "blue": "\033[94m",   "cyan": "\033[96m",
    "magenta": "\033[95m","white": "\033[97m",
}
if os.name == "nt":
    os.system("")

CLUSTER_SIMILARITY_THRESHOLD = cfg.CLUSTER_SIMILARITY_THRESHOLD
MIN_CLUSTER_SIZE = cfg.MIN_CLUSTER_SIZE
TIER3_MIN_ROUTINE_USERS = 6
TIER3_MAJORITY_DEPT_RATIO = cfg.TIER3_MAJORITY_DEPT_RATIO
MANUAL_NAME_STOPWORDS = {
    "DE", "DA", "DO", "DAS", "DOS", "E", "EM", "PARA", "COM", "SEM", "POR",
    "ROTINA", "ROTINAS", "CADASTRO", "CONSULTA", "PROCESSO", "PROCESSOS", "RELATORIO", "RELATORIOS",
    "SISTEMA", "GERAL", "CONTROLE", "MANUTENCAO",
}

PREFIX_DOMAIN_LABELS = {
    "FINR": "REL_FINANC",
    "MATR": "REL_MAT",
    "FISR": "REL_FISCAL",
    "CTBR": "REL_CONTAB",
    "FATR": "REL_FAT",
    "PONR": "REL_PONTO",
    "ESPR": "REL_ESTOQUE",
    "CRMR": "REL_CRM",
    "RSCR": "REL_RECURSOS",
    "CPLR": "REL_COMPLIANCE",
}


def _prefix_domain_label(prefix):
    prefix_upper = str(prefix or "").upper()
    if prefix_upper in PREFIX_DOMAIN_LABELS:
        return PREFIX_DOMAIN_LABELS[prefix_upper]
    if len(prefix_upper) >= 4 and prefix_upper[3] == "R":
        return f"REL_{prefix_upper[:3]}"
    if len(prefix_upper) >= 4 and prefix_upper[3] == "A":
        return f"CAD_{prefix_upper[:3]}"
    if len(prefix_upper) >= 4 and prefix_upper[3] == "C":
        return f"CONS_{prefix_upper[:3]}"
    if len(prefix_upper) >= 4 and prefix_upper[3] == "M":
        return f"MOV_{prefix_upper[:3]}"
    return prefix_upper[:4]


def _load_routine_user_metrics():
    # Mesmo arquivo que o run.py usa: a telemetria mais recente em output/.
    from src.telemetry_analyzer import default_metrics_path

    metrics_path = default_metrics_path(OUTPUT_DIR)
    if not os.path.exists(metrics_path):
        return None
    try:
        from src.telemetry_analyzer import load_prometheus_metrics
        metrics = load_prometheus_metrics(metrics_path)
        return metrics.get("routine_users", {})
    except Exception as exc:
        report_failure(f"Nao foi possivel ler a telemetria {metrics_path}", exc, "o filtro de telemetria nao sera aplicado")
        return None


def _used_routines_by_dept(reports):
    by_dept = defaultdict(set)
    for rep in reports or []:
        dept = rep.get("user_depto", "").strip() or "SEM_DEPARTAMENTO"
        for r in rep.get("routines_summary", []):
            code = routine_code(r.get("routine"))
            if code:
                by_dept[dept].add(code)
    return {dept: set(codes) for dept, codes in by_dept.items()}


class OrganizationalPrivilegeGenerator:
    def __init__(self, all_reports, schema, empresa_name, conn, grouping_reports=None, routine_user_metrics=None):
        self.reports = apply_department_canonicalization(all_reports)
        self.schema = schema
        self.empresa_name = empresa_name
        self.conn = conn
        self._resolved_cols = {}
        self._hybrid_grouping = grouping_reports is not None
        self.grouping_reports = (
            apply_department_canonicalization(grouping_reports) if grouping_reports else self.reports
        )
        self._routine_user_metrics = (
            routine_user_metrics if routine_user_metrics is not None else _load_routine_user_metrics()
        )
        self._existing_rules = load_existing_rules(self.conn) or {}
        self._routine_linked_users = load_routine_linked_users(self.conn) if self.conn else {}

        self.tier1_routines = set()
        self.tier2_routines = {}
        self.tier3_routines = {}
        self.tier4_routines = {}
        self.tier2_members = {}

        self.new_rule_id = None
        self._total_features = 0
        self._total_transacts = 0
        self._total_user_rule_links = 0

    def _resolve_col(self, table, candidates):
        return column_exists(self.schema, table, candidates)

    def _fit_column_value(self, table, column_name, value):
        from src.discovery import column_max_length
        text = "" if value is None else str(value)
        max_length = column_max_length(self.schema, table, column_name)
        if max_length:
            return text[:max_length]
        return text

    def _sanitize(self, value):
        return sql_literal(value)

    def _get_max_id(self, table, pk_col):
        return get_max_id(self.conn, table, pk_col)

    def _db_max_rule_sequence(self, rules_pk):
        """Maior sequencia A99999 existente em SYS_RULES.

        MAX(RL__ID) devolve texto ('A00012'), entao a leitura e feita pelo
        formato A99999; o _get_max_id fica como fallback para IDs numericos.
        """
        db_max = max_auto_rule_sequence(self.conn, "SYS_RULES", rules_pk)
        if not db_max:
            db_max = extract_auto_rule_sequence(self._get_max_id("SYS_RULES", rules_pk))
        return db_max

    def _user_routine_set(self, report):
        return set(r["routine"] for r in report.get("routines_summary", []) if r.get("routine"))

    def _routine_features(self, report, routine_name):
        for r in report.get("routines_summary", []):
            if r.get("routine") == routine_name:
                return r.get("features", {})
        return {}

    def _routine_description(self, routine_name):
        for report in self.reports:
            for routine in report.get("routines_summary", []):
                if routine.get("routine") == routine_name:
                    return str(routine.get("description", "")).strip()
        return ""

    def _suggest_manual_cluster_name(self, common_routines):
        token_counts = Counter()
        for routine_name in common_routines:
            description = self._routine_description(routine_name)
            for token in re.findall(r"[A-Z0-9À-ÿ]+", description.upper()):
                if len(token) < 4 or token in MANUAL_NAME_STOPWORDS or token.isdigit():
                    continue
                token_counts[token] += 1

        if token_counts:
            label = token_counts.most_common(1)[0][0]
            return f"P_CJ_{label}"[:20]

        prefix_counts = Counter()
        for routine_name in common_routines:
            if not routine_name:
                continue
            prefix = routine_name[:4] if not routine_name[0].isdigit() else routine_name[:5]
            prefix_counts[prefix] += 1
        suggested_prefix = prefix_counts.most_common(1)[0][0] if prefix_counts else "CONJUNTO"
        return f"P_CJ_{suggested_prefix}"[:20]

    def generate_interactive(self, llm_clusters=None):
        G = C["green"]; CY = C["cyan"]; Y = C["yellow"]; B = C["bold"]; R = C["reset"]; D = C["dim"]; W = C["white"]

        print(f"\n  {CY}{B}[TIER 1]{R} Privilegio geral da empresa ({self.empresa_name})")
        self._compute_tier1()

        print(f"\n  {CY}{B}[TIER 2]{R} Privilegios por departamento")
        self._compute_tier2()

        print(f"\n  {CY}{B}[TIER 3]{R} Conjuntos funcionais de rotinas")
        self._compute_tier3_interactive(llm_clusters=llm_clusters)
        self._enforce_tier3_min_routine_users()
        self._promote_majority_department_tier3_to_tier2()
        self._consolidate_identical_member_tier3()

        print(f"\n  {CY}{B}[TIER 4]{R} Privilegios exclusivos por usuario")
        self._compute_tier4()

        print(f"\n  {CY}{B}[PROMOCAO RESIDUAIS]{R} Rotinas compartilhadas -> TIER3")
        self._promote_shared_residual_clusters()

        print(f"\n  {CY}{B}[REAPLICAR DEPTO]{R} Promover conjuntos de um unico depto -> TIER2")
        self._promote_majority_department_tier3_to_tier2()
        self._consolidate_identical_member_tier3()
        self._compute_tier4()

        print(f"\n  {CY}{B}[GERANDO SQL]{R}")
        self._generate_sql()

    def _compute_tier1(self):
        G = C["green"]; R = C["reset"]; D = C["dim"]; B = C["bold"]

        all_sets = [self._user_routine_set(rep) for rep in self.reports]
        if not all_sets:
            print(f"  {D}Nenhum usuario com rotinas.{R}")
            return

        common = all_sets[0].copy()
        for s in all_sets[1:]:
            common &= s

        self.tier1_routines = common
        print(f"  Rotinas comuns a {G}{len(self.reports)}{R} usuarios: {G}{len(common)}{R}")
        if common:
            sample = sorted(common)[:8]
            print(f"  {D}Ex: {', '.join(sample)}{'...' if len(common) > 8 else ''}{R}")

    def _compute_tier2(self):
        G = C["green"]; R = C["reset"]; D = C["dim"]; Y = C["yellow"]; B = C["bold"]

        grouping = self.grouping_reports
        dept_users = defaultdict(list)
        for rep in grouping:
            dept = rep.get("user_depto", "").strip()
            if not dept:
                dept = "SEM_DEPARTAMENTO"
            dept_users[dept].append(rep)

        print(f"  Departamentos encontrados: {G}{len(dept_users)}{R}")
        min_users = cfg.department_min_users()
        common_by_dept = build_department_common_routines(grouping, min_users=min_users)

        used_by_dept = _used_routines_by_dept(self.reports) if self._hybrid_grouping else {}
        used_by_user = (
            {rep["user"]: self._user_routine_set(rep) for rep in self.reports}
            if self._hybrid_grouping
            else {}
        )

        for dept, reps in sorted(dept_users.items()):
            if len(reps) < min_users:
                print(f"  {D}{dept}: {len(reps)} usuario (pulando - minimo {min_users}){R}")
                continue

            common = common_by_dept.get(dept, set())
            if self._hybrid_grouping:
                common = common & used_by_dept.get(dept, set())

            if common:
                self.tier2_routines[dept] = common
                members = []
                for rep in reps:
                    user = rep["user"]
                    if self._hybrid_grouping:
                        if not (used_by_user.get(user, set()) & common):
                            continue
                    members.append(user)
                self.tier2_members[dept] = members
                print(f"  {G}{dept}{R}: {len(reps)} usuarios, {len(common)} rotinas comuns ({len(members)} vinculados)")
                print(f"    {D}Usuarios: {', '.join(members[:5])}{'...' if len(members) > 5 else ''}{R}")
            else:
                print(f"  {Y}{dept}{R}: {len(reps)} usuarios, {D}sem rotinas comuns{R}")

    def _compute_tier3_interactive(self, llm_clusters=None):
        G = C["green"]; CY = C["cyan"]; Y = C["yellow"]; R = C["reset"]; D = C["dim"]; B = C["bold"]; W = C["white"]

        if llm_clusters is not None:
            print(f"  {G}Usando {len(llm_clusters)} conjuntos funcionais pre-definidos.{R}")
            self._review_llm_clusters(llm_clusters, auto_accept=True)
            return

        llm_result = self._try_llm_clustering()
        if llm_result:
            self._review_llm_clusters(llm_result, auto_accept=False)
            return

        self._jaccard_clustering()

    def _try_llm_clustering(self):
        from src.config import LLM_API_KEY
        if not LLM_API_KEY:
            return None

        G = C["green"]; CY = C["cyan"]; Y = C["yellow"]; R = C["reset"]; D = C["dim"]

        users_data = []
        for rep in self.reports:
            routines = []
            for r in rep.get("routines_summary", []):
                code = r.get("routine", "")
                desc = r.get("description", "")
                if code:
                    routines.append({"code": code, "description": desc, "permissions": routine_permissions(r)})
            users_data.append({
                "user": rep["user"],
                "routines": routines,
            })

        from src.config import LLM_MIN_ROUTINE_USERS, LLM_MIN_ROUTINE_USERS_TELEMETRY
        from src.llm_categorizer import suggest_clusters
        min_users = LLM_MIN_ROUTINE_USERS_TELEMETRY if self._routine_user_metrics else LLM_MIN_ROUTINE_USERS
        llm_result = suggest_clusters(users_data, min_users=min_users)

        if not llm_result or not llm_result.get("clusters"):
            return None

        raw_clusters = llm_result.get("clusters", [])
        print(f"  {D}LLM retornou {len(raw_clusters)} conjuntos brutos{R}")

        clusters = normalize_tier3_sets(
            raw_clusters,
            self.reports,
            routine_user_metrics=self._routine_user_metrics,
            coverage_reports=self.grouping_reports if self._hybrid_grouping else None,
        )
        if self._routine_user_metrics:
            total_assigned = sum(len(c.get("users", [])) for c in clusters)
            print(f"  {D}Telemetria por usuario ativa: {len(self._routine_user_metrics)} rotinas com dados de uso{R}")
        print(f"  {D}Validacao local: {len(clusters)} conjuntos aproveitados | {max(len(raw_clusters) - len(clusters), 0)} descartados{R}")
        if not clusters:
            print(f"  {Y}LLM retornou conjuntos, mas todos foram descartados na validacao local. Alternando para modo manual (Jaccard).{R}")
            return None
        all_users_set = set(rep["user"] for rep in self.reports)
        clustered_users = set()
        for c in clusters:
            clustered_users |= set(c.get("users", []))

        unclustered = llm_result.get("unclustered", [])
        unclustered_set = set(unclustered) | (all_users_set - clustered_users)

        if unclustered_set:
            print(f"  {D}Usuarios sem conjunto funcional: {', '.join(sorted(unclustered_set)[:10])}{R}")

        return clusters

    def _review_llm_clusters(self, llm_clusters, auto_accept=False):
        G = C["green"]; CY = C["cyan"]; Y = C["yellow"]; R = C["reset"]; D = C["dim"]; B = C["bold"]
        existing_rules = None
        if self.conn is not None:
            try:
                from src.tier3 import load_existing_rules, match_profile_to_existing_rules
                existing_rules = load_existing_rules(self.conn)
            except Exception:
                existing_rules = None

        print()
        for idx, c in enumerate(llm_clusters, 1):
            name = c.get("name", f"CLUSTER_{idx}")
            reason = c.get("reason", "")
            users = c.get("users", [])
            routines = c.get("routines", c.get("common_routines", []))

            print(f"  {CY}{chr(0x250C)}{'─' * 52}{chr(0x2510)}{R}")
            print(f"  {CY}{chr(0x2502)}{R} {B}Conjunto #{idx}: {G}{name}{R}")
            if reason:
                print(f"  {CY}{chr(0x2502)}{R} {D}Motivo: {reason}{R}")
            print(f"  {CY}{chr(0x2502)}{R} Usuarios ({len(users)}): {', '.join(users[:8])}{'...' if len(users) > 8 else ''}")
            print(f"  {CY}{chr(0x2502)}{R} Rotinas relacionadas: {len(routines)}")
            sample = routines[:6]
            sample_labels = [routine_code(item) for item in sample]
            print(f"  {CY}{chr(0x2502)}{R}   Ex: {', '.join(sample_labels)}{'...' if len(routines) > 6 else ''}")
            print(f"  {CY}{chr(0x2514)}{'─' * 52}{chr(0x2518)}{R}")

        print()
        if not auto_accept:
            print(f"  {B}[A]{R} Aceitar todos  {D}[E]{R} Editar nomes  {D}[M]{R} Modo manual (Jaccard)  {D}[X]{R} Cancelar")
            action = input(f"  Opcao: ").strip().upper()

            if action == "X":
                print(f"  {Y}Cancelado. Conjuntos nao foram criados.{R}")
                return

            if action == "M":
                print(f"  {Y}Alternando para modo manual (Jaccard)...{R}")
                self._jaccard_clustering()
                return

            if action == "E":
                llm_clusters = self._edit_llm_clusters(llm_clusters)
                if not llm_clusters:
                    return

        for c in llm_clusters:
            users = c.get("users", [])
            if not users:
                name = (c.get("name") or "").strip().upper()
                print(f"  {Y}Conjunto {name} ignorado: nenhum usuario vinculado{R}")
                continue

            name = (c.get("name") or "").strip().upper()
            if not name.startswith("P_CJ_") and not name.startswith("P_PF_"):
                name = f"P_CJ_{name}"
            if len(name) > 20:
                name = name[:20]

            if not c.get("reuses_existing_rule") and existing_rules:
                try:
                    from src.tier3 import match_profile_to_existing_rules
                    reused_rule = match_profile_to_existing_rules(c.get("routines", c.get("common_routines", [])), existing_rules)
                except Exception as exc:
                    report_failure("Falha ao comparar conjunto com regras existentes", exc, "o conjunto sera criado como regra nova")
                    reused_rule = None
                if reused_rule:
                    c["reuses_existing_rule"] = reused_rule
                    c["rule_status_label"] = f"Reaproveita {reused_rule}"

            self.tier3_routines[name] = {
                "routines": list(c.get("routines", c.get("common_routines", []))),
                "members": c.get("users", []),
            }
            if c.get("reuses_existing_rule"):
                self.tier3_routines[name]["reuses_existing_rule"] = c["reuses_existing_rule"]
            label = "Criado"
            if c.get("reuses_existing_rule"):
                label = f"Reaproveitando {c['reuses_existing_rule']}"
            print(f"  {G}{label}: {name}{R}")

    def _edit_llm_clusters(self, llm_clusters):
        G = C["green"]; Y = C["yellow"]; R = C["reset"]; D = C["dim"]; B = C["bold"]

        print(f"\n  {B}Edicao de nomes dos conjuntos funcionais:{R}")
        print(f"  {D}Digite o novo nome ou ENTER para manter / 'p' para pular{R}")
        print()

        result = []
        for idx, c in enumerate(llm_clusters, 1):
            name = c.get("name", f"CLUSTER_{idx}")
            users = c.get("users", [])
            val = input(f"  Conjunto #{idx} ({', '.join(users[:3])}...) [{name}]: ").strip()
            if val.lower() == "p":
                continue
            if val:
                c["name"] = val.upper()
            result.append(c)

        return result

    def _jaccard_clustering(self):
        G = C["green"]; CY = C["cyan"]; Y = C["yellow"]; R = C["reset"]; D = C["dim"]; B = C["bold"]; W = C["white"]

        user_routines = {}
        user_dept = {}
        for rep in self.reports:
            u = rep["user"]
            user_routines[u] = self._user_routine_set(rep)
            user_dept[u] = rep.get("user_depto", "").strip()

        users_all = list(user_routines.keys())
        n = len(users_all)

        parent = {u: u for u in users_all}
        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        pairs_checked = 0
        for i in range(n):
            for j in range(i + 1, n):
                ua, ub = users_all[i], users_all[j]
                if user_dept.get(ua) == user_dept.get(ub):
                    continue
                set_a = user_routines[ua]
                set_b = user_routines[ub]
                if not set_a or not set_b:
                    continue
                intersection = set_a & set_b
                union_size = len(set_a | set_b)
                if union_size == 0:
                    continue
                simil = len(intersection) / union_size
                pairs_checked += 1
                if simil >= CLUSTER_SIMILARITY_THRESHOLD:
                    union(ua, ub)

        clusters_map = defaultdict(set)
        for u in users_all:
            root = find(u)
            clusters_map[root].add(u)

        clusters = []
        for root, members in clusters_map.items():
            if len(members) >= MIN_CLUSTER_SIZE:
                common = user_routines[next(iter(members))].copy()
                for m in members:
                    common &= user_routines[m]
                if common:
                    members = sorted(members)
                    if self._routine_user_metrics:
                        from src.tier3 import _user_has_any_telemetry
                        members = [m for m in members if _user_has_any_telemetry(m, sorted(common), self._routine_user_metrics)]
                    if len(members) >= MIN_CLUSTER_SIZE:
                        clusters.append({
                            "members": members,
                            "common_routines": sorted(common),
                            "depts": sorted(set(user_dept.get(m, "") for m in members)),
                        })

        if not clusters:
            print(f"  {D}Nenhum conjunto manual detectado por similaridade.{R}")
            return

        print(f"\n  {G}Conjuntos manuais detectados: {len(clusters)}{R}")
        print(f"  {D}Threshold de similaridade: {CLUSTER_SIMILARITY_THRESHOLD} | Pares analisados: {pairs_checked}{R}")
        print()

        for idx, cl in enumerate(clusters, 1):
            default_name = self._suggest_manual_cluster_name(cl["common_routines"])

            print(f"  {CY}{chr(0x250C)}{'─' * 50}{chr(0x2510)}{R}")
            print(f"  {CY}{chr(0x2502)}{R} {B}Conjunto #{idx}{R}")
            print(f"  {CY}{chr(0x2502)}{R} Usuarios: {', '.join(cl['members'][:8])}{'...' if len(cl['members']) > 8 else ''}")
            print(f"  {CY}{chr(0x2502)}{R} Departamentos: {', '.join(cl['depts'])}")
            print(f"  {CY}{chr(0x2502)}{R} Rotinas relacionadas: {len(cl['common_routines'])}")
            sample = cl["common_routines"][:6]
            print(f"  {CY}{chr(0x2502)}{R}   Ex: {', '.join(sample)}{'...' if len(cl['common_routines']) > 6 else ''}")
            print(f"  {CY}{chr(0x2502)}{R} Sugestao de nome: {G}{default_name}{R}")
            print(f"  {CY}{chr(0x2514)}{'─' * 50}{chr(0x2518)}{R}")

            name_input = input(f"  Nome do conjunto [{default_name}] (vazio = pular): ").strip()

            if not name_input and default_name:
                name_input = default_name
            elif not name_input:
                print(f"  {Y}Pulado.{R}\n")
                continue

            name_input = name_input.upper()
            self.tier3_routines[name_input] = {
                "routines": set(cl["common_routines"]),
                "members": cl["members"],
            }
            print(f"  {G}Criado: {name_input}{R}\n")

    def _enforce_tier3_min_routine_users(self):
        G = C["green"]; Y = C["yellow"]; R = C["reset"]; D = C["dim"]

        counts = Counter()
        for rep in self.reports:
            for code in self._user_routine_set(rep):
                counts[code] += 1

        dropped_routines = set()
        removed_sets = []
        filtered = {}
        for name, info in self.tier3_routines.items():
            kept = [
                r for r in info.get("routines", [])
                if counts.get(routine_code(r), 0) >= TIER3_MIN_ROUTINE_USERS
            ]
            dropped_routines.update(routine_code(r) for r in info.get("routines", []) if r not in kept)
            if not kept:
                removed_sets.append(name)
                continue
            entry = dict(info)
            entry["routines"] = kept
            filtered[name] = entry

        self.tier3_routines = filtered

        if removed_sets:
            print(f"  {Y}Conjuntos tier3 esvaziados (rotinas com <= 5 usuarios): {', '.join(removed_sets)}{R}")
        if dropped_routines:
            print(f"  {D}{len(dropped_routines)} rotina(s) rebaixada(s) ao tier4 (<= 5 usuarios).{R}")

    def _promote_majority_department_tier3_to_tier2(self):
        G = C["green"]; Y = C["yellow"]; R = C["reset"]; D = C["dim"]

        login_dept = {
            rep["user"]: (rep.get("user_depto", "").strip() or "SEM_DEPARTAMENTO")
            for rep in self.reports
            if rep.get("user")
        }

        remaining = {}
        promoted = []
        for name, info in self.tier3_routines.items():
            # Subgrupos de departamento nao sobem para o Tier 2 (evita over-grant
            # para usuarios do depto que nao usam a rotina).
            if info.get("subgroup"):
                remaining[name] = info
                continue
            members = [m for m in info.get("members", []) if m in login_dept]
            if not members:
                remaining[name] = info
                continue

            dept_counts = Counter(login_dept[m] for m in members)
            top_dept, top_count = dept_counts.most_common(1)[0]
            if top_dept == "SEM_DEPARTAMENTO":
                remaining[name] = info
                continue

            ratio = top_count / len(members)
            if ratio >= TIER3_MAJORITY_DEPT_RATIO:
                codes = {routine_code(r) for r in info.get("routines", [])}
                codes.discard("")
                self.tier2_routines.setdefault(top_dept, set()).update(codes)
                promoted.append((name, top_dept, top_count, len(members), len(codes)))
            else:
                remaining[name] = info

        self.tier3_routines = remaining

        for name, dept, top_count, total, n_codes in promoted:
            print(f"  {G}Promovido ao depto {dept}: {name} ({top_count}/{total} usuarios, {n_codes} rotinas){R}")

    def _consolidate_identical_member_tier3(self):
        G = C["green"]; R = C["reset"]

        login_dept = {
            rep["user"]: (rep.get("user_depto", "").strip() or "SEM_DEPARTAMENTO")
            for rep in self.reports
            if rep.get("user")
        }

        groups = {}
        for name, info in self.tier3_routines.items():
            key = tuple(sorted(str(m) for m in info.get("members", [])))
            groups.setdefault(key, []).append((name, info))

        result = {}
        used_names = set(self.tier3_routines.keys())
        generic_counter = 0

        for key, entries in groups.items():
            if not key or len(entries) == 1:
                name, info = entries[0]
                result[name] = info
                continue

            merged_routines = {}
            for _, info in entries:
                for r in info.get("routines", []):
                    code = routine_code(r)
                    if not code:
                        continue
                    if code not in merged_routines:
                        merged_routines[code] = r
                        continue
                    existing = merged_routines[code]
                    if not isinstance(existing, dict):
                        continue
                    if not isinstance(r, dict):
                        merged_routines[code] = r
                    else:
                        perms = set(existing.get("permissions", []) or [])
                        perms.update(r.get("permissions", []) or [])
                        merged_routines[code] = {"code": code, "permissions": sorted(perms)}

            members = sorted(entries[0][1].get("members", []))

            dept_counts = Counter(login_dept.get(m, "") for m in members)
            dept_counts.pop("", None)
            dominant_dept = dept_counts.most_common(1)[0][0] if dept_counts else ""
            if dominant_dept and dominant_dept != "SEM_DEPARTAMENTO":
                base = f"P_CJ_{dominant_dept.upper().replace(' ', '_')}"[:20]
            else:
                generic_counter += 1
                base = f"P_CJ_GRUPO_{generic_counter:02d}"[:20]

            final_name = base
            counter = 1
            while final_name in used_names:
                final_name = f"{base[:17]}_{counter:02d}"[:20]
                counter += 1

            merged_info = {
                "routines": list(merged_routines.values()),
                "members": members,
            }
            if entries[0][1].get("reuses_existing_rule"):
                merged_info["reuses_existing_rule"] = entries[0][1]["reuses_existing_rule"]
            if any(e[1].get("subgroup") for e in entries):
                merged_info["subgroup"] = True

            result[final_name] = merged_info
            used_names.add(final_name)

            merged_names = ", ".join(name for name, _ in entries)
            print(f"  {G}Consolidado ({len(entries)} conjuntos -> {final_name}): {merged_names}{R}")

        self.tier3_routines = result

    def _compute_tier4(self):
        G = C["green"]; Y = C["yellow"]; R = C["reset"]; D = C["dim"]; B = C["bold"]

        covered_tier123 = self.tier1_routines.copy()
        for dept, routines in self.tier2_routines.items():
            covered_tier123 |= routines
        for name, info in self.tier3_routines.items():
            covered_tier123.update(routine_code(item) for item in info["routines"])

        total_exclusive = 0
        pruned_covered = 0
        for rep in self.reports:
            user = rep["user"]
            user_routines = self._user_routine_set(rep)
            dept = rep.get("user_depto", "").strip()
            dept_common = self.tier2_routines.get(dept, set())
            tier3_for_user = set()
            for info in self.tier3_routines.values():
                if user in info["members"]:
                    tier3_for_user |= set(routine_code(r) for r in info["routines"])

            covered_user = self.tier1_routines | dept_common | tier3_for_user
            exclusive = user_routines - covered_user

            # Poda de cobertura: rotina ja concedida por regra a qual o usuario
            # esta vinculado (direta ou por grupo) nao gera privilegio exclusivo.
            if self._routine_linked_users:
                covered_linked = {rt for rt in exclusive if str(user).strip().lower() in self._routine_linked_users.get(rt, set())}
                if covered_linked:
                    pruned_covered += len(covered_linked)
                    exclusive -= covered_linked

            if exclusive:
                self.tier4_routines[user] = exclusive
                total_exclusive += 1

        if pruned_covered:
            print(f"  {Y}[COBERTURA]{R} {pruned_covered} rotina(s) ja amarradas a regras vinculadas podadas do Tier 4.")

        print(f"  Usuarios com rotinas exclusivas: {G}{total_exclusive}{R}")
        if total_exclusive:
            for user, routines in sorted(self.tier4_routines.items()):
                print(f"  {D}{user}: {len(routines)} rotinas exclusivas{R}")

    def _promote_shared_residual_clusters(self, min_users=TIER3_MIN_ROUTINE_USERS, min_routines=2, user_overlap_threshold=0.70):
        G = C["green"]; Y = C["yellow"]; R = C["reset"]; D = C["dim"]; B = C["bold"]; CY = C["cyan"]

        if not self.tier4_routines:
            return

        domain_prefixes = {}
        for routine in sorted(set().union(*self.tier4_routines.values())):
            prefix = routine[:4] if not routine or not routine[0].isdigit() else routine[:5]
            domain_prefixes.setdefault(prefix, []).append(routine)

        promoted_count = 0
        for prefix, routines in sorted(domain_prefixes.items()):
            if len(routines) < min_routines:
                continue

            routine_users = {}
            for rt in routines:
                routine_users[rt] = sorted(
                    user for user, rt_set in self.tier4_routines.items() if rt in rt_set
                )

            candidates = []
            for i in range(len(routines)):
                for j in range(i + 1, len(routines)):
                    rt_a, rt_b = routines[i], routines[j]
                    users_a = set(routine_users[rt_a])
                    users_b = set(routine_users[rt_b])
                    if len(users_a) < min_users or len(users_b) < min_users:
                        continue
                    union_size = len(users_a | users_b)
                    if union_size == 0:
                        continue
                    overlap = len(users_a & users_b) / union_size
                    if overlap >= user_overlap_threshold:
                        common_users = users_a & users_b
                        candidates.append((rt_a, rt_b, sorted(common_users), overlap))

            if not candidates:
                continue

            promoted_routines = set()
            promoted_users_map = {}
            for rt_a, rt_b, common, overlap in sorted(candidates, key=lambda c: (-len(c[2]), -c[3])):
                if rt_a in promoted_routines and rt_b in promoted_routines:
                    existing = set()
                    for u in promoted_users_map.values():
                        existing |= u
                    new_common = set(common) - existing
                    if len(new_common) < min_users:
                        continue

                promoted_routines.add(rt_a)
                promoted_routines.add(rt_b)
                for u in common:
                    promoted_users_map.setdefault(u, set()).update([rt_a, rt_b])

            if len(promoted_routines) < min_routines:
                continue

            domain_label = _prefix_domain_label(prefix)
            name = f"P_CJ_{domain_label}"[:20]
            counter = 1
            base_name = name
            while name in self.tier3_routines:
                name = f"{base_name[:17]}_{counter:02d}"[:20]
                counter += 1

            valid_users = {rep["user"] for rep in self.reports}

            all_users = sorted(u for u in promoted_users_map.keys() if u in valid_users)
            if self._routine_user_metrics:
                from src.tier3 import _user_has_any_telemetry
                all_users = [u for u in all_users if _user_has_any_telemetry(u, list(promoted_routines), self._routine_user_metrics)]
            if len(all_users) < min_users:
                print(f"  {D}Residuais {prefix}: apenas {len(all_users)} usuario(s), ignorado{R}")
                continue

            routines_out = []
            for rt in sorted(promoted_routines):
                perms_union = set()
                for user in all_users:
                    for rep in self.reports:
                        if rep.get("user") == user:
                            perms_union |= set(routine_permissions(
                                {"routine": rt, "features": self._routine_features(rep, rt)}
                            ))
                            break
                routines_out.append(
                    {"code": rt, "permissions": sorted(perms_union)}
                    if perms_union
                    else rt
                )

            existing_match = match_profile_to_existing_rules(routines_out, self._existing_rules)
            stored_name = name
            if existing_match:
                stored_name = existing_match
                print(f"  {G}Reaproveitando {existing_match}: {name} ({len(all_users)} usuarios, {len(promoted_routines)} rotinas){R}")
            else:
                print(f"  {G}Promovido {domain_label}: {name} ({len(all_users)} usuarios, {len(promoted_routines)} rotinas){R}")

            self.tier3_routines[stored_name] = {
                "routines": routines_out,
                "members": all_users,
            }
            sample = sorted(promoted_routines)[:6]
            print(f"    {D}Rotinas: {', '.join(sample)}{'...' if len(promoted_routines) > 6 else ''}{R}")
            promoted_count += 1

        singles_promoted = 0
        already_promoted = set()
        for info in self.tier3_routines.values():
            for raw in info.get("routines", []):
                already_promoted.add(routine_code(raw))

        counted_routines = set()
        for user_rt_set in self.tier4_routines.values():
            counted_routines.update(user_rt_set)

        for rt in sorted(counted_routines):
            if rt in already_promoted:
                continue

            users = sorted(
                user for user, user_rt_set in self.tier4_routines.items()
                if rt in user_rt_set
            )
            if self._routine_user_metrics:
                from src.tier3 import _user_has_any_telemetry
                users = [u for u in users if _user_has_any_telemetry(u, [rt], self._routine_user_metrics)]
            if len(users) < min_users:
                continue

            prefix = rt[:4] if not rt or not rt[0].isdigit() else rt[:5]
            domain_label = _prefix_domain_label(prefix)
            rt_safe = rt[:15].replace(" ", "_")
            name = f"P_CJ_{rt_safe}"[:20]
            counter = 1
            base_name = name
            while name in self.tier3_routines:
                name = f"{base_name[:17]}_{counter:02d}"[:20]
                counter += 1

            perms_union = set()
            for user in users:
                for rep in self.reports:
                    if rep.get("user") == user:
                        perms_union |= set(routine_permissions(
                            {"routine": rt, "features": self._routine_features(rep, rt)}
                        ))
                        break

            routines_out = [
                {"code": rt, "permissions": sorted(perms_union)}
                if perms_union
                else rt
            ]

            existing_match = match_profile_to_existing_rules(routines_out, self._existing_rules)
            stored_name = name
            if existing_match:
                stored_name = existing_match
                print(f"  {G}Reaproveitando {existing_match}: {name} ({len(users)} usuarios, rotina {rt}){R}")
            else:
                print(f"  {G}Promovido individual {domain_label}: {name} ({len(users)} usuarios, rotina {rt}){R}")

            self.tier3_routines[stored_name] = {
                "routines": routines_out,
                "members": users,
            }
            singles_promoted += 1

        subgroup_promoted = self._promote_small_department_groups()

        if promoted_count or singles_promoted or subgroup_promoted:
            self.tier4_routines = {}
            self._compute_tier4()
            total = promoted_count + singles_promoted + subgroup_promoted
            parts = []
            if promoted_count:
                parts.append(f"{promoted_count} pares")
            if singles_promoted:
                parts.append(f"{singles_promoted} individuais")
            if subgroup_promoted:
                parts.append(f"{subgroup_promoted} grupos de depto")
            detail = f" ({', '.join(parts)})" if parts else ""
            print(f"  {G}{total} conjuntos promovidos de residuais compartilhados para TIER3{detail}{R}")

    def _promote_small_department_groups(self, min_group=2):
        """Promove rotinas residuais usadas por um grupo pequeno (>= 2 usuarios)
        todos do MESMO departamento para um conjunto compartilhado P_CJ_<depto>,
        evitando replica-las em N regras individuais P_US_*.

        Os conjuntos criados sao marcados como 'subgroup' para NAO serem
        escalados a Tier 2 (depto inteiro) pela promocao por maioria.
        """
        G = C["green"]; R = C["reset"]

        login_dept = {
            rep["user"]: (rep.get("user_depto", "").strip() or "SEM_DEPARTAMENTO")
            for rep in self.reports
            if rep.get("user")
        }

        already = set()
        for info in self.tier3_routines.values():
            for raw in info.get("routines", []):
                already.add(routine_code(raw))

        counted = set()
        for rt_set in self.tier4_routines.values():
            counted.update(rt_set)

        promoted = 0
        for rt in sorted(counted):
            if rt in already:
                continue
            users = sorted(u for u, s in self.tier4_routines.items() if rt in s)
            if self._routine_user_metrics:
                from src.tier3 import _user_has_any_telemetry
                users = [u for u in users if _user_has_any_telemetry(u, [rt], self._routine_user_metrics)]
            if len(users) < min_group:
                continue

            depts = {login_dept.get(u, "SEM_DEPARTAMENTO") for u in users}
            if len(depts) != 1:
                continue
            dept = next(iter(depts))
            if not dept or dept == "SEM_DEPARTAMENTO":
                continue

            perms_union = set()
            for user in users:
                for rep in self.reports:
                    if rep.get("user") == user:
                        perms_union |= set(routine_permissions(
                            {"routine": rt, "features": self._routine_features(rep, rt)}
                        ))
                        break

            routines_out = [
                {"code": rt, "permissions": sorted(perms_union)}
                if perms_union
                else rt
            ]

            existing_match = match_profile_to_existing_rules(routines_out, self._existing_rules)
            name = f"P_CJ_{dept.upper().replace(' ', '_')}"[:20]
            counter = 1
            base_name = name
            while name in self.tier3_routines:
                name = f"{base_name[:17]}_{counter:02d}"[:20]
                counter += 1

            stored_name = existing_match or name
            if existing_match:
                print(f"  {G}Reaproveitando {existing_match}: grupo de depto {dept} ({len(users)} usuarios, rotina {rt}){R}")
            else:
                print(f"  {G}Promovido grupo de depto {dept}: {name} ({len(users)} usuarios, rotina {rt}){R}")

            self.tier3_routines[stored_name] = {
                "routines": routines_out,
                "members": users,
                "subgroup": True,
            }
            promoted += 1

        return promoted

    def _generate_sql(self):
        G = C["green"]; CY = C["cyan"]; R = C["reset"]; D = C["dim"]; B = C["bold"]; Y = C["yellow"]
        start_rule_seq = self.new_rule_seq if hasattr(self, "new_rule_seq") else None
        self._total_features = 0
        self._total_transacts = 0
        self._total_user_rule_links = 0

        reused_tier3 = sum(1 for info in self.tier3_routines.values() if info.get("reuses_existing_rule"))
        print(f"  {D}Entrada para o SQL:{R}")
        print(f"  {D}  - Usuarios processados: {len(self.reports)}{R}")
        print(f"  {D}  - Tier 1: {1 if self.tier1_routines else 0} regra geral{R}")
        print(f"  {D}  - Tier 2: {len(self.tier2_routines)} regras por departamento{R}")
        print(f"  {D}  - Tier 3: {len(self.tier3_routines)} conjuntos funcionais{R}")
        if reused_tier3:
            print(f"  {D}    - {reused_tier3} reaproveitam regras existentes{R}")
        print(f"  {D}  - Tier 4: {len(self.tier4_routines)} regras exclusivas por usuario{R}")
        print(f"  {D}Gerando INSERTs em SYS_RULES, SYS_RULES_FEATURES, SYS_RULES_TRANSACT e SYS_RULES_USR_RULES...{R}")

        rules_pk = self._resolve_col("SYS_RULES", ["RL__ID", "RUL_ID", "ID"])
        rules_name = self._resolve_col("SYS_RULES", ["RL__CODIGO", "RUL_NAME", "NAME", "RULES_NAME"])
        rules_type = self._resolve_col("SYS_RULES", ["RUL_TYPE", "TYPE", "RULES_TYPE"])
        rules_desc = self._resolve_col("SYS_RULES", ["RL__DESCRI", "RUL_DESCRIPTION", "DESCRIPTION", "RULES_DESC"])

        self.new_rule_seq = next_rule_sequence(self._db_max_rule_sequence(rules_pk))
        self.new_rule_id = None
        self._created_rules = []
        start_rule_seq = self.new_rule_seq

        fet_pk = self._resolve_col("SYS_RULES_FEATURES",
            ["RL__ITEM", "FET_ID", "ID", "RFE_ID"])
        fet_rul = self._resolve_col("SYS_RULES_FEATURES",
            ["RL__ID", "FET_RUL_ID", "RUL_ID", "RFE_RUL_ID"])
        fet_func = self._resolve_col("SYS_RULES_FEATURES",
            ["RL__ROTINA", "FET_FUNCTION", "FUNCTION", "RFE_FUNCTION", "RFE_ROTINA"])
        fet_feat = self._resolve_col("SYS_RULES_FEATURES",
            ["RL__DESMDEF", "FET_FEATURE", "FEATURE", "RFE_FEATURE", "RFE_DESMDEF"])
        fet_access = self._resolve_col("SYS_RULES_FEATURES",
            ["RL__ACESSO", "FET_ACCESS", "ACCESS", "RFE_ACCESS", "RFE_ACESSO"])
        fet_menuoper = self._resolve_col("SYS_RULES_FEATURES", ["RL__MENUOPER", "MENUOPER"])
        fet_menudef = self._resolve_col("SYS_RULES_FEATURES", ["RL__MENUDEF", "MENUDEF"])

        trn_rul = self._resolve_col("SYS_RULES_TRANSACT", ["RL__ID", "RUL_ID", "ID"])
        trn_func = self._resolve_col("SYS_RULES_TRANSACT", ["RL__ROTINA", "FUNCTION", "ROTINA"])
        trn_desc = self._resolve_col("SYS_RULES_TRANSACT", ["RL__DESROT", "DESCRIPTION", "DESROT"])
        trn_access = self._resolve_col("SYS_RULES_TRANSACT", ["RL__ACESSO", "ACCESS"])
        trn_checksum = self._resolve_col("SYS_RULES_TRANSACT", ["RL__CHKSUM", "CHKSUM"])
        trn_del = self._resolve_col("SYS_RULES_TRANSACT", ["D_E_L_E_T_"])

        usr_usr_col = self._resolve_col("SYS_RULES_USR_RULES",
            ["USER_ID", "USR_ID", "URR_USR_ID", "RUR_USR_ID"])
        usr_rul_col = self._resolve_col("SYS_RULES_USR_RULES",
            ["USR_RL_ID", "RUL_ID", "URR_RUL_ID", "RUR_RUL_ID"])

        login_to_user_id = {
            str(rep["user"]).strip().lower(): str(rep.get("user_id") or rep["user"]).strip() or rep["user"]
            for rep in self.reports
            if rep.get("user")
        }
        if self._hybrid_grouping:
            for rep in self.grouping_reports:
                user_key = str(rep["user"]).strip().lower()
                if user_key and user_key not in login_to_user_id:
                    login_to_user_id[user_key] = str(rep.get("user_id") or rep["user"]).strip() or rep["user"]
        all_users = sorted(set(
            str(rep.get("user_id") or rep["user"]).strip() or rep["user"]
            for rep in self.reports
            if rep.get("user")
        ))

        dept_users = {}
        for rep in self.reports:
            dept = rep.get("user_depto", "").strip()
            if not dept:
                dept = "SEM_DEPARTAMENTO"
            dept_users.setdefault(dept, []).append(login_to_user_id.get(str(rep["user"]).strip().lower(), rep["user"]))

        bindings = []

        lines = []
        lines.append("-- ==============================================")
        lines.append("-- Script de privilegios - Modo Camada Organizacional")
        lines.append(f"-- Empresa: {self.empresa_name}")
        lines.append(f"-- Usuarios processados: {len(self.reports)}")
        lines.append(f"-- Tiers: Empresa, Departamento, Conjunto, Usuario")
        lines.append("-- ==============================================")
        lines.append("")
        lines.extend(transaction_begin())
        guard_index = len(lines)

        lines.append("-- ==============================================")
        lines.append("-- TIER 1: PRIVILEGIO GERAL DA EMPRESA")
        lines.append(f"-- Nome da regra: P_{self.empresa_name}")
        lines.append("-- ==============================================")
        lines.append("")
        if self.tier1_routines:
            self._append_rule(lines, f"P_{self.empresa_name}",
                f"Privilegio geral - {self.empresa_name}",
                rules_pk, rules_name, rules_type, rules_desc)
            bindings.append((self.new_rule_id, all_users, f"P_{self.empresa_name}"))
            for routine in sorted(self.tier1_routines):
                self._append_features(lines, routine,
                    fet_pk, fet_rul, fet_func, fet_feat, fet_access, fet_menuoper, fet_menudef,
                    trn_rul, trn_func, trn_desc, trn_access, trn_checksum, trn_del)
        else:
            lines.append("-- Nenhuma rotina comum a todos os usuarios")
            lines.append("")

        lines.append("-- ==============================================")
        lines.append("-- TIER 2: PRIVILEGIOS POR DEPARTAMENTO")
        lines.append("-- ==============================================")
        lines.append("")
        if self.tier2_routines:
            for dept in sorted(self.tier2_routines.keys()):
                routines = self.tier2_routines[dept]
                safe_dept = dept.upper().replace(" ", "_")[:20]
                rule_name = f"P_{safe_dept}"
                lines.append(f"-- Departamento: {dept} ({len(routines)} rotinas)")
                self._append_rule(lines, rule_name,
                    f"Privilegio departamento - {dept}",
                    rules_pk, rules_name, rules_type, rules_desc)
                dept_members = self.tier2_members.get(dept)
                if dept_members is None:
                    dept_members = dept_users.get(dept, [])
                else:
                    dept_members = [login_to_user_id.get(str(m).strip().lower(), m) for m in dept_members]
                bindings.append((self.new_rule_id, dept_members, rule_name))
                for routine in sorted(routines):
                    self._append_features(lines, routine,
                        fet_pk, fet_rul, fet_func, fet_feat, fet_access, fet_menuoper, fet_menudef,
                        trn_rul, trn_func, trn_desc, trn_access, trn_checksum, trn_del)
        else:
            lines.append("-- Nenhum departamento com rotinas comuns")
            lines.append("")

        lines.append("-- ==============================================")
        lines.append("-- TIER 3: CONJUNTOS CROSS-DEPARTAMENTO")
        lines.append("-- ==============================================")
        lines.append("")
        if self.tier3_routines:
            for group_name in sorted(self.tier3_routines.keys()):
                info = self.tier3_routines[group_name]
                members_str = ", ".join(sorted(info["members"])[:6])
                reused = info.get("reuses_existing_rule")
                lines.append(f"-- Conjunto: {group_name}")
                lines.append(f"-- Membros: {members_str}")
                if reused:
                    lines.append(f"-- REGRA EXISTENTE: {reused} (INSERT ignorado)")
                else:
                    self._append_rule(lines, group_name,
                        f"Conjunto cross-departamento - {group_name}",
                        rules_pk, rules_name, rules_type, rules_desc)
                    bindings.append((self.new_rule_id, [login_to_user_id.get(str(user).strip().lower(), user) for user in sorted(info["members"])], group_name))
                if not reused:
                    for routine in sorted(info["routines"], key=lambda item: routine_code(item)):
                        self._append_features(lines, routine,
                            fet_pk, fet_rul, fet_func, fet_feat, fet_access, fet_menuoper, fet_menudef,
                            trn_rul, trn_func, trn_desc, trn_access, trn_checksum, trn_del)
        else:
            lines.append("-- Nenhum conjunto cross-departamento")
            lines.append("")

        lines.append("-- ==============================================")
        lines.append("-- TIER 4: PRIVILEGIOS EXCLUSIVOS POR USUARIO")
        lines.append("-- ==============================================")
        lines.append("")
        if self.tier4_routines:
            for user in sorted(self.tier4_routines.keys()):
                routines = self.tier4_routines[user]
                rule_name = f"P_US_{user.upper()}"[:20]
                lines.append(f"-- Usuario: {user} ({len(routines)} rotinas exclusivas)")
                self._append_rule(lines, rule_name,
                    f"Privilegio exclusivo - {user}",
                    rules_pk, rules_name, rules_type, rules_desc)
                bindings.append((self.new_rule_id, [login_to_user_id.get(str(user).strip().lower(), user)], rule_name))
                for routine in sorted(routines):
                    self._append_features(lines, routine,
                        fet_pk, fet_rul, fet_func, fet_feat, fet_access, fet_menuoper, fet_menudef,
                        trn_rul, trn_func, trn_desc, trn_access, trn_checksum, trn_del)
        else:
            lines.append("-- Nenhum usuario com rotinas exclusivas")
            lines.append("")

        lines.append("-- ==============================================")
        lines.append("-- VINCULACAO USUARIOS AS REGRAS")
        lines.append("-- ==============================================")
        lines.append("")
        if usr_usr_col and usr_rul_col and bindings:
            for rule_id, users, rule_name in bindings:
                lines.append(f"-- {rule_name} ({len(users)} usuarios)")
                for user in sorted(users):
                    lines.append(f"INSERT INTO SYS_RULES_USR_RULES ({usr_usr_col}, {usr_rul_col})")
                    lines.append(f"VALUES ({self._sanitize(user)}, {self._sanitize(rule_id)});")
                    self._total_user_rule_links += 1
                lines.append("")
        elif not bindings:
            lines.append("-- Nenhuma vinculacao gerada (sem regras criadas)")
            lines.append("")
        else:
            lines.append("-- Colunas de vinculacao nao encontradas em SYS_RULES_USR_RULES")
            lines.append("")

        if cfg.LINK_NEGATION_GROUP:
            lines.extend(build_negation_group_section(self._resolve_col, self._sanitize, list(login_to_user_id.values())))

        lines.extend(transaction_end())
        lines.append("")
        total_rules = self.new_rule_seq - start_rule_seq
        planned_ids = [format_auto_rule_id(seq) for seq in range(start_rule_seq, self.new_rule_seq)]
        insert_lines_at(lines, guard_index, id_collision_guard("SYS_RULES", rules_pk, planned_ids, "regra"))
        if total_rules:
            reserve_rule_sequence(self.new_rule_seq - 1)
        lines.append(f"-- Total de regras criadas: {total_rules}")
        lines.append(f"-- Total de features inseridas: {self._total_features}")
        lines.append("-- ATENCAO: Verifique os valores antes de executar em producao!")

        sql_content = "\n".join(lines)
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        filename = f"{self.empresa_name}_organizacional.sql"
        filepath = os.path.join(OUTPUT_DIR, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(sql_content)

        plan = RollbackPlan(f"camada organizacional {self.empresa_name}")
        plan.add_new_rules(self._created_rules, {
            "rules_pk": rules_pk, "rules_name": rules_name,
            "usr_rul": usr_rul_col, "fet_rul": fet_rul, "trn_rul": trn_rul,
        })
        if cfg.LINK_NEGATION_GROUP:
            manual = negation_group_rollback(self._resolve_col, self._sanitize, list(login_to_user_id.values()))
            if manual:
                plan.add_manual(*manual)
        rollback_path = rollback_path_for(filepath)
        with open(rollback_path, "w", encoding="utf-8") as f:
            f.write(plan.render())

        print(f"  {G}Script SQL salvo em: {B}{filepath}{R}")
        print(f"  {D}Script de desfazer: {rollback_path}{R}")
        print(f"  {D}SQL gerado com sucesso:{R}")
        print(f"  {D}  - SYS_RULES: {total_rules} inserts{R}")
        print(f"  {D}  - SYS_RULES_FEATURES: {self._total_features} inserts{R}")
        print(f"  {D}  - SYS_RULES_TRANSACT: {self._total_transacts} inserts{R}")
        print(f"  {D}  - SYS_RULES_USR_RULES: {self._total_user_rule_links} inserts{R}")

    def _append_rule(self, lines, rule_name, rule_desc,
                     rules_pk, rules_name, rules_type, rules_desc):
        insert_cols = []
        insert_vals = []
        self.new_rule_id = format_auto_rule_id(self.new_rule_seq)
        if rules_pk:
            insert_cols.append(rules_pk)
            insert_vals.append(self._sanitize(self.new_rule_id))
        if rules_name:
            insert_cols.append(rules_name)
            insert_vals.append(self._sanitize(rule_name))
        if rules_desc:
            insert_cols.append(rules_desc)
            insert_vals.append(self._sanitize(rule_desc))
        if rules_type:
            insert_cols.append(rules_type)
            insert_vals.append("' '")
        lines.append(f"INSERT INTO SYS_RULES ({', '.join(insert_cols)})")
        lines.append(f"VALUES ({', '.join(insert_vals)});")
        lines.append("")
        if hasattr(self, "_created_rules"):
            self._created_rules.append((self.new_rule_id, rule_name))
        self.new_rule_seq += 1

    def _append_features(self, lines, routine_name,
                         fet_pk, fet_rul, fet_func, fet_feat, fet_access, fet_menuoper, fet_menudef,
                         trn_rul, trn_func, trn_desc, trn_access, trn_checksum, trn_del):
        required_permissions = set()
        if isinstance(routine_name, dict):
            required_permissions = set(routine_name.get("permissions", []) or [])
        routine_name = routine_code(routine_name)
        features = None
        description = ""
        search_sets = [self.grouping_reports, self.reports] if self._hybrid_grouping else [self.reports]
        for reports_source in search_sets:
            for rep in reports_source:
                for r in rep.get("routines_summary", []):
                    if r.get("routine") == routine_name:
                        feats = r.get("features", {})
                        description = r.get("description", "")
                        if feats:
                            features = feats
                            break
                if features:
                    break
            if features:
                break

        if not features:
            features = {"": {"access_raw": "", "menu_oper": 0, "menu_def": ""}}
            feat_item = 0
        else:
            feat_item = 1

        self._append_transact(lines, self.new_rule_id, routine_name, description, features,
            trn_rul, trn_func, trn_desc, trn_access, trn_checksum, trn_del)

        for feat_name, feat_info in features.items():
            if required_permissions and feat_name not in required_permissions:
                continue
            access_value = feat_info.get("access_raw", "1")
            menu_oper = feat_info.get("menu_oper")
            menu_def = (feat_info.get("menu_def") or "").strip()
            insert_cols = []
            insert_vals = []

            if fet_pk:
                insert_cols.append(fet_pk)
                insert_vals.append(str(feat_item))
            if fet_rul:
                insert_cols.append(fet_rul)
                insert_vals.append(self._sanitize(self.new_rule_id))
            if fet_func:
                insert_cols.append(fet_func)
                insert_vals.append(self._sanitize(routine_name))
            if fet_feat:
                insert_cols.append(fet_feat)
                insert_vals.append(self._sanitize(feat_name))
            if fet_access:
                insert_cols.append(fet_access)
                insert_vals.append(self._sanitize(access_value))
            if fet_menuoper and menu_oper is not None:
                insert_cols.append(fet_menuoper)
                insert_vals.append(str(int(float(menu_oper))))
            if fet_menudef and menu_def:
                insert_cols.append(fet_menudef)
                insert_vals.append(self._sanitize(menu_def))

            comment = f"-- {routine_name} | {feat_name}"
            lines.append(comment)
            lines.append(f"INSERT INTO SYS_RULES_FEATURES ({', '.join(insert_cols)})")
            lines.append(f"VALUES ({', '.join(insert_vals)});")
            feat_item += 1
            self._total_features += 1
        lines.append("")

    def _append_transact(self, lines, rule_id, routine_name, description, features,
                         trn_rul, trn_func, trn_desc, trn_access, trn_checksum, trn_del):
        insert_cols = []
        insert_vals = []
        if trn_rul:
            insert_cols.append(trn_rul)
            insert_vals.append(self._sanitize(rule_id))
        if trn_func:
            insert_cols.append(trn_func)
            insert_vals.append(self._sanitize(routine_name))
        if trn_desc:
            insert_cols.append(trn_desc)
            insert_vals.append(self._sanitize(self._fit_column_value("SYS_RULES_TRANSACT", trn_desc, description)))
        if trn_access:
            access_value = "1"
            for feat_info in (features or {}).values():
                candidate = str(feat_info.get("access_raw", "")).strip()
                if candidate:
                    access_value = candidate
                    break
            insert_cols.append(trn_access)
            insert_vals.append(self._sanitize(access_value))
        if trn_checksum:
            insert_cols.append(trn_checksum)
            insert_vals.append(self._sanitize(""))
        if trn_del:
            insert_cols.append(trn_del)
            insert_vals.append(self._sanitize(" "))
        if insert_cols:
            lines.append(f"INSERT INTO SYS_RULES_TRANSACT ({', '.join(insert_cols)})")
            lines.append(f"VALUES ({', '.join(insert_vals)});")
            self._total_transacts += 1


def generate_delta_sql(inventory, schema, empresa_name, conn=None, return_rollback=False):
    from src.discovery import column_exists
    from src.privilege_generator import extract_auto_rule_sequence, format_auto_rule_id

    def _resolve(table, candidates):
        return column_exists(schema, table, candidates)

    _sanitize = sql_literal

    def _cm(value):
        # Texto livre em comentario SQL nao pode quebrar a linha (sairia do comentario).
        return " ".join(str(value or "").split())

    rules = inventory.get("rules", []) or []
    deleted_bindings = inventory.get("deleted_bindings", []) or []

    rules_pk = _resolve("SYS_RULES", ["RL__ID", "RUL_ID", "ID"])
    rules_name = _resolve("SYS_RULES", ["RL__CODIGO", "RUL_NAME", "NAME", "RULES_NAME"])
    rules_type = _resolve("SYS_RULES", ["RUL_TYPE", "TYPE", "RULES_TYPE"])
    rules_desc = _resolve("SYS_RULES", ["RL__DESCRI", "RUL_DESCRIPTION", "DESCRIPTION", "RULES_DESC"])

    fet_pk = _resolve("SYS_RULES_FEATURES", ["RL__ITEM", "FET_ID", "ID", "RFE_ID"])
    fet_rul = _resolve("SYS_RULES_FEATURES", ["RL__ID", "FET_RUL_ID", "RUL_ID", "RFE_RUL_ID"])
    fet_func = _resolve("SYS_RULES_FEATURES", ["RL__ROTINA", "FET_FUNCTION", "FUNCTION", "RFE_FUNCTION", "RFE_ROTINA"])
    fet_feat = _resolve("SYS_RULES_FEATURES", ["RL__DESMDEF", "FET_FEATURE", "FEATURE", "RFE_FEATURE", "RFE_DESMDEF"])
    fet_access = _resolve("SYS_RULES_FEATURES", ["RL__ACESSO", "FET_ACCESS", "ACCESS", "RFE_ACCESS", "RFE_ACESSO"])
    fet_menuoper = _resolve("SYS_RULES_FEATURES", ["RL__MENUOPER", "MENUOPER"])
    fet_menudef = _resolve("SYS_RULES_FEATURES", ["RL__MENUDEF", "MENUDEF"])

    trn_rul = _resolve("SYS_RULES_TRANSACT", ["RL__ID", "RUL_ID", "ID"])
    trn_func = _resolve("SYS_RULES_TRANSACT", ["RL__ROTINA", "FUNCTION", "ROTINA"])
    trn_desc = _resolve("SYS_RULES_TRANSACT", ["RL__DESROT", "DESCRIPTION", "DESROT"])
    trn_access = _resolve("SYS_RULES_TRANSACT", ["RL__ACESSO", "ACCESS"])
    trn_checksum = _resolve("SYS_RULES_TRANSACT", ["RL__CHKSUM", "CHKSUM"])
    trn_del = _resolve("SYS_RULES_TRANSACT", ["D_E_L_E_T_"])

    usr_usr_col = _resolve("SYS_RULES_USR_RULES", ["USER_ID", "USR_ID", "URR_USR_ID", "RUR_USR_ID"])
    usr_rul_col = _resolve("SYS_RULES_USR_RULES", ["USR_RL_ID", "RUL_ID", "URR_RUL_ID", "RUR_RUL_ID"])

    # Proximo ID livre: considera o banco (se houver conexao), os IDs ja
    # presentes no inventario e as reservas feitas nesta execucao.
    known_max = max_auto_rule_sequence(conn, "SYS_RULES", rules_pk) if conn else 0
    for rule in list(rules) + list(deleted_bindings):
        rule_id_text = str(rule.get("rule_id") or "").strip().upper()
        if len(rule_id_text) == 6 and rule_id_text.startswith("A") and rule_id_text[1:].isdigit():
            known_max = max(known_max, int(rule_id_text[1:]))
    first_rule_seq = next_rule_sequence(known_max)
    rule_seq = first_rule_seq
    created_rules = []
    rollback = RollbackPlan(f"delta de regras {empresa_name}")
    feat_item = 1
    total_features = 0
    total_transacts = 0
    total_user_links = 0
    total_deletes = 0

    lines = []
    lines.append("-- ==============================================")
    lines.append("-- Script de privilegios DELTA")
    lines.append(f"-- Empresa: {_cm(empresa_name)}")
    lines.append("-- Gerado a partir do inventario consolidado")
    lines.append("-- ==============================================")
    lines.append("")

    has_deletes = bool(deleted_bindings) or any(r.get("_marked_for_delete") for r in rules)
    if has_deletes:
        lines.append("-- ⚠️  ATENCAO  ⚠️")
        lines.append("-- Este script contem comandos de SOFT DELETE (D_E_L_E_T_ = '*').")
        lines.append("-- Revise cuidadosamente antes de executar em producao.")
        lines.append("")

    lines.extend(transaction_begin())
    guard_index = len(lines)

    new_rule_id = None

    for rule in rules:
        if rule.get("_marked_for_delete"):
            lines.append(f"-- REGRA MARCADA PARA REMOCAO: {_cm(rule.get('rule_name', ''))}")
            lines.append("-- (soft delete nao implementado automaticamente para regras inteiras)")
            lines.append("")
            continue

        action = rule.get("action", "MANTER")
        source = rule.get("source", "")

        if action == "MANTER" and source == "EXISTENTE":
            lines.append(f"-- Regra existente sem alteracoes: {_cm(rule.get('rule_name', ''))}")
            if rule.get("has_excess"):
                lines.append(f"-- ALERTA: regra concede acessos extras alem do necessario")
            lines.append("")
            continue

        if action in ("CRIAR", "COMPLEMENTAR"):
            if action == "CRIAR":
                new_rule_id = format_auto_rule_id(rule_seq)
                rule_seq += 1
                created_rules.append((new_rule_id, rule.get("rule_name", "")))
                insert_cols = []
                insert_vals = []
                if rules_pk:
                    insert_cols.append(rules_pk)
                    insert_vals.append(_sanitize(new_rule_id))
                if rules_name:
                    insert_cols.append(rules_name)
                    insert_vals.append(_sanitize(rule.get("rule_name", "")))
                if rules_desc:
                    insert_cols.append(rules_desc)
                    insert_vals.append(_sanitize(rule.get("rule_description", "")))
                if rules_type:
                    insert_cols.append(rules_type)
                    insert_vals.append("' '")
                lines.append(f"-- NOVA REGRA: {_cm(rule.get('rule_name', ''))}")
                lines.append(f"INSERT INTO SYS_RULES ({', '.join(insert_cols)})")
                lines.append(f"VALUES ({', '.join(insert_vals)});")
                lines.append("")
            else:
                lines.append(f"-- REGRA EXISTENTE: {_cm(rule.get('rule_name', ''))} — apenas complementos abaixo")
                lines.append("")
                new_rule_id = str(rule.get("rule_id") or "").strip()
                if not new_rule_id:
                    lines.append("-- IGNORADO: regra para complementar sem rule_id; revise o inventario")
                    lines.append("")
                    continue
                _add_complement_rollback(rollback, rule, new_rule_id, {
                    "fet_rul": fet_rul, "fet_func": fet_func, "fet_feat": fet_feat,
                    "trn_rul": trn_rul, "trn_func": trn_func,
                    "usr_usr": usr_usr_col, "usr_rul": usr_rul_col,
                })

            for rt in rule.get("routines", []) or []:
                rt_code = rt.get("routine", "")
                rt_desc = rt.get("description", "")
                features = rt.get("features", []) or []
                missing_features = [f for f in features if f.get("status") == "FALTANTE"]

                if missing_features and action == "COMPLEMENTAR":
                    lines.append(f"-- Complemento: {_cm(rt_code)}")
                    trn_cols = []
                    trn_vals = []
                    if trn_rul:
                        trn_cols.append(trn_rul)
                        trn_vals.append(_sanitize(new_rule_id))
                    if trn_func:
                        trn_cols.append(trn_func)
                        trn_vals.append(_sanitize(rt_code))
                    if trn_desc:
                        trn_cols.append(trn_desc)
                        trn_vals.append(_sanitize(rt_desc[:40] if rt_desc else ""))
                    if trn_access:
                        trn_cols.append(trn_access)
                        trn_vals.append(_sanitize("1"))
                    if trn_checksum:
                        trn_cols.append(trn_checksum)
                        trn_vals.append(_sanitize(""))
                    if trn_del:
                        trn_cols.append(trn_del)
                        trn_vals.append(_sanitize(" "))
                    if trn_cols:
                        if trn_rul and trn_func:
                            where = f"{trn_rul} = {_sanitize(new_rule_id)} AND {trn_func} = {_sanitize(rt_code)}"
                            if trn_del:
                                where += f" AND {trn_del} = ' '"
                            lines.append(f"IF NOT EXISTS (SELECT 1 FROM SYS_RULES_TRANSACT WHERE {where})")
                        lines.append(f"INSERT INTO SYS_RULES_TRANSACT ({', '.join(trn_cols)})")
                        lines.append(f"VALUES ({', '.join(trn_vals)});")
                        total_transacts += 1

                elif action == "CRIAR":
                    trn_cols = []
                    trn_vals = []
                    if trn_rul:
                        trn_cols.append(trn_rul)
                        trn_vals.append(_sanitize(new_rule_id))
                    if trn_func:
                        trn_cols.append(trn_func)
                        trn_vals.append(_sanitize(rt_code))
                    if trn_desc:
                        trn_cols.append(trn_desc)
                        trn_vals.append(_sanitize(rt_desc[:40] if rt_desc else ""))
                    if trn_access:
                        trn_cols.append(trn_access)
                        trn_vals.append(_sanitize("1"))
                    if trn_checksum:
                        trn_cols.append(trn_checksum)
                        trn_vals.append(_sanitize(""))
                    if trn_del:
                        trn_cols.append(trn_del)
                        trn_vals.append(_sanitize(" "))
                    if trn_cols:
                        lines.append(f"-- {_cm(rt_code)} | {_cm(rt_desc)}")
                        lines.append(f"INSERT INTO SYS_RULES_TRANSACT ({', '.join(trn_cols)})")
                        lines.append(f"VALUES ({', '.join(trn_vals)});")
                        total_transacts += 1

                for feat in features:
                    if action == "COMPLEMENTAR" and feat.get("status") != "FALTANTE":
                        continue
                    insert_cols = []
                    insert_vals = []
                    complement_item = action == "COMPLEMENTAR" and fet_pk and fet_rul
                    if fet_pk:
                        insert_cols.append(fet_pk)
                        if complement_item:
                            # Regra existente: continua a numeracao de itens ja gravada no banco.
                            insert_vals.append(
                                f"(SELECT ISNULL(MAX(TRY_CAST({fet_pk} AS INT)), 0) + 1 "
                                f"FROM SYS_RULES_FEATURES WHERE {fet_rul} = {_sanitize(new_rule_id)})"
                            )
                        else:
                            insert_vals.append(str(feat_item))
                    if fet_rul:
                        insert_cols.append(fet_rul)
                        insert_vals.append(_sanitize(new_rule_id))
                    if fet_func:
                        insert_cols.append(fet_func)
                        insert_vals.append(_sanitize(rt_code))
                    if fet_feat:
                        insert_cols.append(fet_feat)
                        insert_vals.append(_sanitize(feat.get("feature", "")))
                    if fet_access:
                        insert_cols.append(fet_access)
                        insert_vals.append(_sanitize(str(feat.get("access", "1"))))
                    if fet_menuoper and feat.get("menu_oper") is not None:
                        insert_cols.append(fet_menuoper)
                        insert_vals.append(str(int(float(feat.get("menu_oper", 0)))))
                    if fet_menudef and feat.get("menu_def"):
                        insert_cols.append(fet_menudef)
                        insert_vals.append(_sanitize(feat.get("menu_def", "")))
                    lines.append(f"-- {_cm(rt_code)} | {_cm(feat.get('feature', ''))}")
                    if action == "COMPLEMENTAR" and fet_rul and fet_func and fet_feat:
                        # Regra existente: nao duplica a feature se o delta for executado de novo.
                        where = (
                            f"{fet_rul} = {_sanitize(new_rule_id)} AND {fet_func} = {_sanitize(rt_code)} "
                            f"AND {fet_feat} = {_sanitize(feat.get('feature', ''))} AND D_E_L_E_T_ = ' '"
                        )
                        lines.append(f"IF NOT EXISTS (SELECT 1 FROM SYS_RULES_FEATURES WHERE {where})")
                    lines.append(f"INSERT INTO SYS_RULES_FEATURES ({', '.join(insert_cols)})")
                    lines.append(f"VALUES ({', '.join(insert_vals)});")
                    feat_item += 1
                    total_features += 1
                lines.append("")

            for user in rule.get("users", []) or []:
                login = user.get("login", user.get("user_id", ""))
                uid = user.get("user_id", login)
                lines.append(f"-- Vinculo: {_cm(login)}")
                lines.append(
                    f"IF NOT EXISTS (SELECT 1 FROM SYS_RULES_USR_RULES WHERE {usr_usr_col} = {_sanitize(uid)} "
                    f"AND {usr_rul_col} = {_sanitize(new_rule_id)} AND D_E_L_E_T_ = ' ')"
                )
                lines.append(f"INSERT INTO SYS_RULES_USR_RULES ({usr_usr_col}, {usr_rul_col})")
                lines.append(f"VALUES ({_sanitize(uid)}, {_sanitize(new_rule_id)});")
                total_user_links += 1
            lines.append("")

    if deleted_bindings:
        lines.append("-- ==============================================")
        lines.append("-- SOFT DELETES (vinculos removidos)")
        lines.append("-- ==============================================")
        lines.append("")
        reverse_updates = []
        for bind in deleted_bindings:
            lines.extend(_soft_delete_binding_lines(bind, usr_usr_col, usr_rul_col))
            if lines[-1].startswith("UPDATE"):
                total_deletes += 1
                reverse_updates.append(
                    lines[-1].replace("SET D_E_L_E_T_ = '*'", "SET D_E_L_E_T_ = ' '").replace("AND D_E_L_E_T_ = ' ';", "AND D_E_L_E_T_ = '*';")
                )
        lines.append("")
        if reverse_updates:
            rollback.add_manual(
                "Soft deletes de vinculos: reativa os vinculos removidos. Cuidado: tambem reativa vinculos "
                "com o mesmo filtro que ja estavam excluidos antes do script",
                reverse_updates,
            )

    lines.extend(transaction_end())
    lines.append("")
    planned_ids = [format_auto_rule_id(seq) for seq in range(first_rule_seq, rule_seq)]
    insert_lines_at(lines, guard_index, id_collision_guard("SYS_RULES", rules_pk, planned_ids, "regra"))
    if planned_ids:
        reserve_rule_sequence(rule_seq - 1)
    rollback.add_new_rules(created_rules, {
        "rules_pk": rules_pk, "rules_name": rules_name,
        "usr_rul": usr_rul_col, "fet_rul": fet_rul, "trn_rul": trn_rul,
    })
    lines.append(f"-- Total de regras novas criadas: {rule_seq - first_rule_seq}")
    lines.append(f"-- Total de features inseridas: {total_features}")
    lines.append(f"-- Total de transacts inseridas: {total_transacts}")
    lines.append(f"-- Total de vinculos de usuario: {total_user_links}")
    if total_deletes:
        lines.append(f"-- Total de soft deletes: {total_deletes}")
    lines.append("-- ATENCAO: Verifique os valores antes de executar em producao!")

    sql = "\n".join(lines)
    if return_rollback:
        return sql, rollback.render()
    return sql


def _add_complement_rollback(rollback, rule, rule_id, cols):
    """Comandos comentados que desfazem os complementos de uma regra existente."""
    statements = []
    lit = sql_literal
    for rt in rule.get("routines", []) or []:
        code = rt.get("routine", "")
        missing = [f for f in rt.get("features", []) or [] if f.get("status") == "FALTANTE"]
        if not code or not missing:
            continue
        if cols["fet_rul"] and cols["fet_func"] and cols["fet_feat"]:
            names = ", ".join(lit(f.get("feature", "")) for f in missing)
            statements.append(
                f"DELETE FROM SYS_RULES_FEATURES WHERE {cols['fet_rul']} = {lit(rule_id)} "
                f"AND {cols['fet_func']} = {lit(code)} AND {cols['fet_feat']} IN ({names});"
            )
        if cols["trn_rul"] and cols["trn_func"]:
            statements.append(
                f"DELETE FROM SYS_RULES_TRANSACT WHERE {cols['trn_rul']} = {lit(rule_id)} AND {cols['trn_func']} = {lit(code)};"
                "  (so se a rotina nao estava na regra antes)"
            )
    user_ids = [u.get("user_id", u.get("login", "")) for u in rule.get("users", []) or []]
    user_ids = [u for u in user_ids if u]
    if cols["usr_usr"] and cols["usr_rul"] and user_ids:
        ids = ", ".join(lit(u) for u in user_ids)
        statements.append(
            f"DELETE FROM SYS_RULES_USR_RULES WHERE {cols['usr_rul']} = {lit(rule_id)} AND {cols['usr_usr']} IN ({ids});"
            "  (so usuarios que nao estavam vinculados antes)"
        )
    if statements:
        rollback.add_manual(
            f"Complementos na regra existente {rule.get('rule_name', '')} ({rule_id})",
            statements,
        )


def _soft_delete_binding_lines(bind, usr_usr_col, usr_rul_col):
    """Soft delete de UM vinculo usuario x regra em SYS_RULES_USR_RULES.

    Sempre filtra pela regra (USR_RL_ID). Se o vinculo trouxer user_id, filtra
    tambem pelo usuario; sem user_id, remove o vinculo da regra para todos os
    usuarios. Nunca remove todos os vinculos de um usuario.
    """
    rule_name = str(bind.get("rule_name", "") or "")
    rule_id = str(bind.get("rule_id", "") or "").strip()
    user_id = str(bind.get("user_id", "") or "").strip()
    table = str(bind.get("table") or "SYS_RULES_USR_RULES").strip().upper()

    header = " ".join(f"-- Removendo: {rule_name} ({rule_id or 'sem ID'})".split()) + (f" | user {' '.join(user_id.split())}" if user_id else " | todos os usuarios")
    if table != "SYS_RULES_USR_RULES":
        return [header, f"-- IGNORADO: tabela nao suportada para soft delete: {' '.join(table.split())}"]
    if not rule_id:
        return [header, "-- IGNORADO: vinculo sem rule_id; remova manualmente"]
    if not usr_rul_col or (user_id and not usr_usr_col):
        return [header, "-- IGNORADO: colunas de SYS_RULES_USR_RULES nao encontradas"]

    where = f"{usr_rul_col} = {sql_literal(rule_id)}"
    if user_id:
        where += f" AND {usr_usr_col} = {sql_literal(user_id)}"
    where += " AND D_E_L_E_T_ = ' '"
    return [header, f"UPDATE SYS_RULES_USR_RULES SET D_E_L_E_T_ = '*' WHERE {where};"]

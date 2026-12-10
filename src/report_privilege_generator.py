import os
import unicodedata

from src.config import OUTPUT_DIR
from src.discovery import column_exists, column_max_length
from src.privilege_generator import format_auto_rule_id
from src.sql_utils import (
    RollbackPlan,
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
from src.diagnostics import report_failure


REPORTS_FOLDER_TOKEN = "relat"


def normalize_text(value):
    text = str(value or "").replace("&", "").lower()
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def is_report_function(function_code):
    code = str(function_code or "").strip().upper()
    return len(code) >= 4 and code[3] == "R"


def _routine_domain(function_code):
    code = str(function_code or "").strip().upper()
    if len(code) >= 3:
        return code[:3]
    return "OUT"


def _module_short(module_code, function_code=""):
    code = str(module_code or "").strip().upper()
    if code:
        if code.startswith("SIGA") and len(code) > 4:
            code = code[4:]
        elif code.replace(".", "", 1).isdigit():
            code = ""
        code = "".join(ch for ch in code if ch.isalnum() or ch == "_")
        if code:
            return code[:6]
    return _routine_domain(function_code)


def _item_under_reports_folder(item_id, items_by_id):
    current = items_by_id.get(item_id)
    visited = set()
    while current:
        father_id = current.get("father_id")
        if not father_id or father_id in visited:
            return False
        visited.add(father_id)
        current = items_by_id.get(father_id)
        if not current:
            return False
        description = normalize_text(current.get("description", ""))
        if str(current.get("tp_menu", "")).strip() == "1" and REPORTS_FOLDER_TOKEN in description:
            return True
    return False


def collect_report_routines(report):
    """Coleciona rotinas de relatorio de um report, EXCLUSIVAMENTE a partir dos
    menus (pasta 'Relatorios' OU prefixo xxxR*). Relatorios nunca sao derivados
    da telemetria (routines_summary sem menus).
    """
    result = {}
    for menu in report.get("menus", []) or []:
        menu_module = str(menu.get("module") or "").strip()
        items = menu.get("items", []) or []
        items_by_id = {str(item.get("item_id")): item for item in items if item.get("item_id") is not None}
        for item in items:
            function_code = str(item.get("function_code") or "").strip().upper()
            if not function_code:
                continue
            item_id = str(item.get("item_id"))
            by_folder = _item_under_reports_folder(item_id, items_by_id)
            by_prefix = is_report_function(function_code)
            if not by_folder and not by_prefix:
                continue
            domain = _module_short(menu_module, function_code)
            result[(domain, function_code)] = {
                "routine": function_code,
                "description": str(item.get("description") or "").strip(),
                "domain": domain,
                "source": "folder" if by_folder else "prefix",
            }

    return sorted(result.values(), key=lambda item: item["routine"])


def extract_report_routines(reports, report_routine_codes=None):
    """Separa rotinas de relatorio dos reports, para consolidacao em regras REL_<modulo>.

    A identificacao de relatorios usa, por padrao, os menus de cada report
    (collect_report_routines). Quando `report_routine_codes` (set de codigos
    upper-case) e informado — caso de reports sinteticos de telemetria, sem
    menus — o conjunto externo (derivado do catalogo de MENUS) e a autoridade.

    Retorna copias dos reports com routines_summary apenas transacional
    (rotinas de relatorio removidas) e o total de rotinas de relatorio extraidas.
    Os reports originais nao sao alterados e continuam alimentando o
    ReportPrivilegeGenerator.
    """
    filtered_reports = []
    removed_total = 0

    for original_report in reports or []:
        summary = original_report.get("routines_summary", []) or []
        if report_routine_codes is not None:
            report_routines = set(report_routine_codes)
        else:
            report_routines = {
                item["routine"] for item in collect_report_routines(original_report)
            }
        if not report_routines:
            filtered_reports.append(original_report)
            continue

        kept = [info for info in summary if str(info.get("routine") or "").strip().upper() not in report_routines]
        removed = len(summary) - len(kept)
        removed_total += removed

        filtered_report = dict(original_report)
        filtered_report["routines_summary"] = kept
        filtered_report["total_routines"] = len(kept)
        telemetry_source = dict(original_report.get("_telemetry_source") or {})
        telemetry_source["routines_count"] = len(kept)
        telemetry_source["report_routines_removed"] = removed
        filtered_report["_telemetry_source"] = telemetry_source
        filtered_reports.append(filtered_report)

    return filtered_reports, removed_total


class ReportPrivilegeGenerator:
    def __init__(self, reports, schema, conn=None):
        self.reports = reports or []
        self.schema = schema
        self.conn = conn
        self.rollback_sql = None

    def _sanitize(self, value):
        return sql_literal(value)

    def _resolve_col(self, table, candidates):
        return column_exists(self.schema, table, candidates)

    def _fit_column_value(self, table, column_name, value):
        text = "" if value is None else str(value)
        max_length = column_max_length(self.schema, table, column_name)
        if max_length:
            return text[:max_length]
        return text

    def _get_max_auto_rule_sequence(self):
        """Proxima sequencia livre de regra (A99999), considerando reservas da execucao."""
        rules_pk = self._resolve_col("SYS_RULES", ["RL__ID", "RUL_ID", "ID"])
        return next_rule_sequence(max_auto_rule_sequence(self.conn, "SYS_RULES", rules_pk))

    def _load_existing_rule_ids(self):
        if not self.conn:
            return {}
        rules_pk = self._resolve_col("SYS_RULES", ["RL__ID", "RUL_ID", "ID"])
        rules_name = self._resolve_col("SYS_RULES", ["RL__CODIGO", "RUL_NAME", "NAME", "RULES_NAME"])
        if not rules_pk or not rules_name:
            return {}
        try:
            from src.database import fetch_dicts
            rows = fetch_dicts(self.conn, f"SELECT {rules_pk}, {rules_name} FROM SYS_RULES")
        except Exception:
            try:
                cursor = self.conn.cursor()
                cursor.execute(f"SELECT {rules_pk}, {rules_name} FROM SYS_RULES")
                rows = [dict(zip([col[0] for col in cursor.description], row)) for row in cursor.fetchall()]
            except Exception as exc:
                report_failure(
                    "Nao foi possivel ler as regras existentes de SYS_RULES", exc,
                    "regras REL_<modulo> ja existentes serao criadas de novo em vez de atualizadas",
                )
                return {}
        result = {}
        for row in rows:
            rule_id = str(row.get(rules_pk, "")).strip()
            rule_name = str(row.get(rules_name, "")).strip()
            if rule_id and rule_name:
                result[rule_name] = rule_id
        return result

    def build_catalog(self):
        catalog = {}
        for report in self.reports:
            user_id = str(report.get("user_id", "")).strip()
            for routine in collect_report_routines(report):
                domain = routine.get("domain") or "OUT"
                bucket = catalog.setdefault(domain, {"routines": {}, "user_ids": set()})
                routine_code = routine["routine"]
                if routine_code not in bucket["routines"]:
                    bucket["routines"][routine_code] = routine.get("description", "")
                if user_id:
                    bucket["user_ids"].add(user_id)

        for domain in list(catalog.keys()):
            catalog[domain]["user_ids"] = sorted(catalog[domain]["user_ids"])
        return catalog

    def generate_sql(self, rule_prefix="REL", existing_rule_ids=None):
        catalog = self.build_catalog()
        lines = [
            "-- ==============================================",
            "-- Script de criacao de privilegios de relatorios por modulo",
            f"-- Modulos processados: {len(catalog)}",
            "-- Somente transacoes de rotina: sem matriz de features",
            "-- ==============================================",
            "",
        ]
        lines.extend(transaction_begin())
        guard_index = len(lines)
        new_rule_ids = []
        new_rule_seqs = []
        new_rules = []
        updated_rules = []

        rules_pk = self._resolve_col("SYS_RULES", ["RL__ID", "RUL_ID", "ID"])
        rules_name = self._resolve_col("SYS_RULES", ["RL__CODIGO", "RUL_NAME", "NAME", "RULES_NAME"])
        rules_type = self._resolve_col("SYS_RULES", ["RUL_TYPE", "TYPE", "RULES_TYPE"])
        rules_desc = self._resolve_col("SYS_RULES", ["RL__DESCRI", "RUL_DESCRIPTION", "DESCRIPTION", "RULES_DESC"])

        trn_rul = self._resolve_col("SYS_RULES_TRANSACT", ["RL__ID", "RUL_ID", "ID"])
        trn_func = self._resolve_col("SYS_RULES_TRANSACT", ["RL__ROTINA", "FUNCTION", "ROTINA"])
        trn_desc = self._resolve_col("SYS_RULES_TRANSACT", ["RL__DESROT", "DESCRIPTION", "DESROT"])
        trn_access = self._resolve_col("SYS_RULES_TRANSACT", ["RL__ACESSO", "ACCESS"])
        trn_checksum = self._resolve_col("SYS_RULES_TRANSACT", ["RL__CHKSUM", "CHKSUM"])
        trn_del = self._resolve_col("SYS_RULES_TRANSACT", ["D_E_L_E_T_"])

        usr_col = self._resolve_col("SYS_RULES_USR_RULES", ["USER_ID", "URR_USR_ID", "USR_ID", "RUR_USR_ID"])
        usr_rul_col = self._resolve_col("SYS_RULES_USR_RULES", ["USR_RL_ID", "URR_RUL_ID", "RUL_ID", "RUR_RUL_ID"])

        if existing_rule_ids is None:
            existing_rule_ids = self._load_existing_rule_ids()

        next_rule_seq = self._get_max_auto_rule_sequence()
        total_routines = 0
        total_links = 0

        for domain in sorted(catalog.keys()):
            rule_name = self._fit_column_value("SYS_RULES", rules_name, f"{rule_prefix}_{domain}" if domain else rule_prefix)
            rule_desc = self._fit_column_value("SYS_RULES", rules_desc, f"Relatorios do modulo {domain}")
            rule_id = str(existing_rule_ids.get(rule_name, "")).strip()
            updating_existing = bool(rule_id)
            if not updating_existing:
                rule_id = format_auto_rule_id(next_rule_seq)
                new_rule_ids.append(rule_id)
                new_rules.append((rule_id, rule_name))
                new_rule_seqs.append(next_rule_seq)
                next_rule_seq += 1

            action = f"Atualizar {rule_id}" if updating_existing else f"Criar {rule_id}"
            if updating_existing:
                updated_rules.append((
                    rule_id, rule_name,
                    sorted(catalog[domain]["routines"].keys()),
                    list(catalog[domain]["user_ids"]),
                ))
            lines.append(f"-- Modulo {domain} | Regra {rule_name} | {action}")
            insert_cols = []
            insert_vals = []
            if rules_pk:
                insert_cols.append(rules_pk)
                insert_vals.append(self._sanitize(rule_id))
            if rules_name:
                insert_cols.append(rules_name)
                insert_vals.append(self._sanitize(rule_name))
            if rules_desc:
                insert_cols.append(rules_desc)
                insert_vals.append(self._sanitize(rule_desc))
            if rules_type:
                insert_cols.append(rules_type)
                insert_vals.append(self._sanitize(" "))
            if insert_cols and not updating_existing:
                lines.append(f"INSERT INTO SYS_RULES ({', '.join(insert_cols)})")
                lines.append(f"VALUES ({', '.join(insert_vals)});")

            for routine_code, description in sorted(catalog[domain]["routines"].items()):
                trn_cols = []
                trn_vals = []
                if trn_rul:
                    trn_cols.append(trn_rul)
                    trn_vals.append(self._sanitize(rule_id))
                if trn_func:
                    trn_cols.append(trn_func)
                    trn_vals.append(self._sanitize(routine_code))
                if trn_desc:
                    trn_cols.append(trn_desc)
                    trn_vals.append(self._sanitize(self._fit_column_value("SYS_RULES_TRANSACT", trn_desc, description)))
                if trn_access:
                    trn_cols.append(trn_access)
                    trn_vals.append(self._sanitize("1"))
                if trn_checksum:
                    trn_cols.append(trn_checksum)
                    trn_vals.append(self._sanitize(""))
                if trn_del:
                    trn_cols.append(trn_del)
                    trn_vals.append(self._sanitize(" "))
                if trn_cols:
                    if updating_existing and trn_rul and trn_func:
                        where = f"{trn_rul} = {self._sanitize(rule_id)} AND {trn_func} = {self._sanitize(routine_code)}"
                        if trn_del:
                            where += f" AND {trn_del} = {self._sanitize(' ')}"
                        lines.append(f"IF NOT EXISTS (SELECT 1 FROM SYS_RULES_TRANSACT WHERE {where})")
                    lines.append(f"INSERT INTO SYS_RULES_TRANSACT ({', '.join(trn_cols)})")
                    lines.append(f"VALUES ({', '.join(trn_vals)});")
                    total_routines += 1

            if usr_col and usr_rul_col:
                for user_id in catalog[domain]["user_ids"]:
                    if updating_existing:
                        where = f"{usr_col} = {self._sanitize(user_id)} AND {usr_rul_col} = {self._sanitize(rule_id)}"
                        lines.append(f"IF NOT EXISTS (SELECT 1 FROM SYS_RULES_USR_RULES WHERE {where})")
                    lines.append(f"INSERT INTO SYS_RULES_USR_RULES ({usr_col}, {usr_rul_col})")
                    lines.append(f"VALUES ({self._sanitize(user_id)}, {self._sanitize(rule_id)});")
                    total_links += 1
            lines.append("")

        lines.extend(transaction_end())
        lines.append("")
        insert_lines_at(lines, guard_index, id_collision_guard("SYS_RULES", rules_pk, new_rule_ids, "regra"))
        if new_rule_seqs:
            reserve_rule_sequence(max(new_rule_seqs))

        plan = RollbackPlan("privilegios de relatorios por modulo")
        plan.add_new_rules(new_rules, {
            "rules_pk": rules_pk, "rules_name": rules_name,
            "usr_rul": usr_rul_col, "trn_rul": trn_rul,
            "fet_rul": self._resolve_col("SYS_RULES_FEATURES", ["RL__ID", "FET_RUL_ID", "RUL_ID", "RFE_RUL_ID"]),
        })
        for rule_id, rule_name, routines, user_ids in updated_rules:
            statements = []
            if trn_rul and trn_func and routines:
                codes = ", ".join(self._sanitize(code) for code in routines)
                statements.append(f"DELETE FROM SYS_RULES_TRANSACT WHERE {trn_rul} = {self._sanitize(rule_id)} AND {trn_func} IN ({codes});")
            if usr_col and usr_rul_col and user_ids:
                ids = ", ".join(self._sanitize(u) for u in user_ids)
                statements.append(f"DELETE FROM SYS_RULES_USR_RULES WHERE {usr_rul_col} = {self._sanitize(rule_id)} AND {usr_col} IN ({ids});")
            if statements:
                plan.add_manual(
                    f"Regra existente {rule_name} ({rule_id}) recebeu relatorios/vinculos com IF NOT EXISTS: "
                    "remova apenas os que nao existiam antes do script",
                    statements,
                )
        self.rollback_sql = plan.render()
        lines.append(f"-- Total de relatorios em SYS_RULES_TRANSACT: {total_routines}")
        lines.append(f"-- Total de vinculos em SYS_RULES_USR_RULES: {total_links}")
        lines.append("-- ATENCAO: Verifique os valores antes de executar em producao!")
        return "\n".join(lines)

    def save_sql(self, sql_content, filename="relatorios_privileges.sql"):
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        filepath = os.path.join(OUTPUT_DIR, filename)
        with open(filepath, "w", encoding="utf-8") as file_handle:
            file_handle.write(sql_content)
        if self.rollback_sql:
            with open(rollback_path_for(filepath), "w", encoding="utf-8") as file_handle:
                file_handle.write(self.rollback_sql)
        return filepath

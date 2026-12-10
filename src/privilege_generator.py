import json
import os

import src.config as cfg
from src.config import OUTPUT_DIR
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


def extract_auto_rule_sequence(value):
    text = str(value or "").strip().upper()
    if not text:
        return 0
    if text.startswith("A") and text[1:].isdigit():
        return int(text[1:])
    if text.isdigit():
        return int(text)
    digits = "".join(ch for ch in text if ch.isdigit())
    return int(digits) if digits else 0


def format_auto_rule_id(sequence):
    return f"A{int(sequence):05d}"


def build_negation_group_section(resolve_col, sanitize, user_ids):
    usr_col = resolve_col("SYS_USR_GROUPS", ["USR_ID", "USG_USR_ID", "USG_USER_ID"])
    grp_col = resolve_col("SYS_USR_GROUPS", ["USR_GRUPO", "USG_GRP_ID", "GRP_ID", "USG_GROUP_ID"])
    del_col = resolve_col("SYS_USR_GROUPS", ["D_E_L_E_T_"])

    lines = []
    if not usr_col or not grp_col:
        return lines

    lines.append("-- ==============================================")
    lines.append("-- GRUPO DE NEGACAO * (vinculo dos usuarios)")
    lines.append("-- ==============================================")
    lines.append("")

    unique_ids = sorted({str(u).strip() for u in (user_ids or []) if u is not None and str(u).strip()})
    for user_id in unique_ids:
        where = f"{usr_col} = {sanitize(user_id)} AND {grp_col} = '*'"
        if del_col:
            where += f" AND {del_col} = ' '"
        cols = [usr_col, grp_col]
        vals = [sanitize(user_id), sanitize("*")]
        if del_col:
            cols.append(del_col)
            vals.append(sanitize(" "))
        lines.append(f"-- Usuario: {user_id}")
        lines.append(f"IF NOT EXISTS (SELECT 1 FROM SYS_USR_GROUPS WHERE {where})")
        lines.append(f"INSERT INTO SYS_USR_GROUPS ({', '.join(cols)})")
        lines.append(f"VALUES ({', '.join(vals)});")
        lines.append("")

    return lines


def negation_group_rollback(resolve_col, sanitize, user_ids):
    """Comandos (para revisao manual) que desfazem os vinculos ao grupo de negacao *."""
    usr_col = resolve_col("SYS_USR_GROUPS", ["USR_ID", "USG_USR_ID", "USG_USER_ID"])
    grp_col = resolve_col("SYS_USR_GROUPS", ["USR_GRUPO", "USG_GRP_ID", "GRP_ID", "USG_GROUP_ID"])
    if not usr_col or not grp_col:
        return None
    unique_ids = sorted({str(u).strip() for u in (user_ids or []) if u is not None and str(u).strip()})
    if not unique_ids:
        return None
    statements = [
        f"DELETE FROM SYS_USR_GROUPS WHERE {usr_col} = {sanitize(user_id)} AND {grp_col} = '*';"
        for user_id in unique_ids
    ]
    return (
        "Vinculos ao grupo de negacao *: remova apenas os usuarios que NAO estavam no grupo antes do script",
        statements,
    )


class PrivilegeGenerator:
    def __init__(self, report, schema):
        self.report = report
        self.schema = schema
        self.rollback_sql = None

    def _sanitize(self, value):
        return sql_literal(value)

    def generate_sql(self, rule_name="ACESSOS_USR001"):
        lines = []
        lines.append("-- ==============================================")
        lines.append("-- Script de criacao de privilegios")
        lines.append(f"-- Baseado nos acessos do usuario: {self.report['user']}")
        lines.append(f"-- Rotinas mapeadas: {self.report['total_routines']}")
        lines.append("-- ==============================================")
        lines.append("")
        lines.extend(transaction_begin())
        guard_index = len(lines)

        rules_pk = self._resolve_col("SYS_RULES", ["RL__ID", "RUL_ID", "ID"])
        rules_name = self._resolve_col("SYS_RULES", ["RL__CODIGO", "RUL_NAME", "NAME", "RULES_NAME"])
        rules_type = self._resolve_col("SYS_RULES", ["RUL_TYPE", "TYPE", "RULES_TYPE"])
        rules_desc = self._resolve_col("SYS_RULES", ["RL__DESCRI", "RUL_DESCRIPTION", "DESCRIPTION", "RULES_DESC"])

        new_rule_seq = self._next_auto_rule_sequence("SYS_RULES", rules_pk)
        new_rule_id = format_auto_rule_id(new_rule_seq)

        trn_rul = self._resolve_col("SYS_RULES_TRANSACT", ["RL__ID", "RUL_ID", "ID"])
        trn_func = self._resolve_col("SYS_RULES_TRANSACT", ["RL__ROTINA", "FUNCTION", "ROTINA"])
        trn_desc = self._resolve_col("SYS_RULES_TRANSACT", ["RL__DESROT", "DESCRIPTION", "DESROT"])
        trn_access = self._resolve_col("SYS_RULES_TRANSACT", ["RL__ACESSO", "ACCESS"])
        trn_checksum = self._resolve_col("SYS_RULES_TRANSACT", ["RL__CHKSUM", "CHKSUM"])
        trn_del = self._resolve_col("SYS_RULES_TRANSACT", ["D_E_L_E_T_"])

        insert_cols = []
        insert_vals = []
        if rules_pk:
            insert_cols.append(rules_pk)
            insert_vals.append(self._sanitize(new_rule_id))
        if rules_name:
            insert_cols.append(rules_name)
            insert_vals.append(self._sanitize(rule_name))
        if rules_desc:
            insert_cols.append(rules_desc)
            insert_vals.append(self._sanitize(f"Privilegios baseados nos acessos de {self.report['user']}"))
        if rules_type:
            insert_cols.append(rules_type)
            insert_vals.append("' '")

        if insert_cols:
            lines.append(f"-- Criar nova regra (SYS_RULES)")
            lines.append(f"INSERT INTO SYS_RULES ({', '.join(insert_cols)})")
            lines.append(f"VALUES ({', '.join(insert_vals)});")
            lines.append("")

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

        next_feat_id = 1
        generated_count = 0

        routines = self.report.get("routines_summary", [])
        routines_with_priv = [r for r in routines if r.get("has_explicit_privilege")]
        routines_without_priv = [r for r in routines if not r.get("has_explicit_privilege")]

        lines.append(f"-- Features para rotinas COM privilegio explicito ({len(routines_with_priv)} rotinas)")
        lines.append("")

        generated_transact = set()

        for routine in routines_with_priv:
            func = routine["routine"]
            features = routine.get("features", {})

            if not features:
                lines.append(f"-- {func}: sem features definidas, pulando")
                continue

            self._append_transact_row(
                lines, new_rule_id, routine, generated_transact,
                trn_rul, trn_func, trn_desc, trn_access, trn_checksum, trn_del,
            )

            for feat_name, feat_info in features.items():
                access_value = feat_info.get("access_raw", "1")
                menu_oper = feat_info.get("menu_oper")
                menu_def = (feat_info.get("menu_def") or "").strip()
                insert_cols = []
                insert_vals = []

                if fet_pk:
                    insert_cols.append(fet_pk)
                    insert_vals.append(str(next_feat_id))
                    next_feat_id += 1
                if fet_rul:
                    insert_cols.append(fet_rul)
                    insert_vals.append(self._sanitize(new_rule_id))
                if fet_func:
                    insert_cols.append(fet_func)
                    insert_vals.append(self._sanitize(func))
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

                comment = f"-- {func} | {feat_name} | OP={int(float(menu_oper)) if menu_oper is not None else '?'} | {feat_info.get('access', '?')}"
                lines.append(comment)
                lines.append(f"INSERT INTO SYS_RULES_FEATURES ({', '.join(insert_cols)})")
                lines.append(f"VALUES ({', '.join(insert_vals)});")
                lines.append("")
                generated_count += 1

        if routines_without_priv:
            lines.append(f"-- Rotinas SEM privilegio explicito ({len(routines_without_priv)} rotinas)")
            lines.append("-- (serao inseridas com features padrao: Incluir, Alterar, Excluir, Consultar)")
            lines.append("")
            for routine in routines_without_priv:
                func = routine.get("routine", "")
                desc = routine.get("description", "")
                if not func:
                    continue
                comment = f"-- {func}: {desc}"
                lines.append(comment)
                lines.append(f"-- (sem privilegio original definido, necessario revisar manualmente)")
                self._append_transact_row(
                    lines, new_rule_id, routine, generated_transact,
                    trn_rul, trn_func, trn_desc, trn_access, trn_checksum, trn_del,
                )
                lines.append("")

        if cfg.LINK_NEGATION_GROUP:
            user_ids = [self.report.get("user_id")]
            lines.extend(build_negation_group_section(self._resolve_col, self._sanitize, user_ids))

        lines.extend(transaction_end())
        lines.append("")
        insert_lines_at(lines, guard_index, id_collision_guard("SYS_RULES", rules_pk, [new_rule_id], "regra"))
        reserve_rule_sequence(new_rule_seq)

        plan = RollbackPlan(f"privilegios do usuario {self.report['user']} (regra {new_rule_id})")
        plan.add_new_rules([(new_rule_id, rule_name)], {
            "rules_pk": rules_pk,
            "rules_name": rules_name,
            "usr_rul": self._resolve_col("SYS_RULES_USR_RULES", ["USR_RL_ID", "RUL_ID", "URR_RUL_ID", "RUR_RUL_ID"]),
            "fet_rul": fet_rul,
            "trn_rul": trn_rul,
        })
        if cfg.LINK_NEGATION_GROUP:
            manual = negation_group_rollback(self._resolve_col, self._sanitize, [self.report.get("user_id")])
            if manual:
                plan.add_manual(*manual)
        self.rollback_sql = plan.render()
        lines.append(f"-- Total de INSERTs gerados em SYS_RULES_FEATURES: {generated_count}")
        lines.append("-- ATENCAO: Verifique os valores antes de executar em producao!")

        return "\n".join(lines)

    def save_sql(self, sql_content, filename="privilege_inserts.sql"):
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        filepath = os.path.join(OUTPUT_DIR, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(sql_content)
        if self.rollback_sql:
            with open(rollback_path_for(filepath), "w", encoding="utf-8") as f:
                f.write(self.rollback_sql)
        return filepath

    def _resolve_col(self, table, candidates):
        from src.discovery import column_exists
        return column_exists(self.schema, table, candidates)

    def _fit_column_value(self, table, column_name, value):
        from src.discovery import column_max_length
        text = "" if value is None else str(value)
        max_length = column_max_length(self.schema, table, column_name)
        if max_length:
            return text[:max_length]
        return text

    def _get_max_id(self, table, pk_col):
        return get_max_id(self.report.get("_conn"), table, pk_col)

    def _next_auto_rule_sequence(self, table, pk_col):
        db_max = max_auto_rule_sequence(self.report.get("_conn"), table, pk_col)
        if not db_max:
            db_max = extract_auto_rule_sequence(self._get_max_id(table, pk_col))
        return next_rule_sequence(db_max)

    def _append_transact_row(self, lines, rule_id, routine, generated_transact,
                            trn_rul, trn_func, trn_desc, trn_access, trn_checksum, trn_del):
        routine_code = str(routine.get("routine", "")).strip()
        if not routine_code or routine_code in generated_transact:
            return

        insert_cols = []
        insert_vals = []
        if trn_rul:
            insert_cols.append(trn_rul)
            insert_vals.append(self._sanitize(rule_id))
        if trn_func:
            insert_cols.append(trn_func)
            insert_vals.append(self._sanitize(routine_code))
        if trn_desc:
            insert_cols.append(trn_desc)
            insert_vals.append(self._sanitize(self._fit_column_value("SYS_RULES_TRANSACT", trn_desc, routine.get("description", ""))))
        if trn_access:
            insert_cols.append(trn_access)
            insert_vals.append(self._sanitize(self._routine_access_value(routine)))
        if trn_checksum:
            insert_cols.append(trn_checksum)
            insert_vals.append(self._sanitize(""))
        if trn_del:
            insert_cols.append(trn_del)
            insert_vals.append(self._sanitize(" "))

        if insert_cols:
            lines.append(f"INSERT INTO SYS_RULES_TRANSACT ({', '.join(insert_cols)})")
            lines.append(f"VALUES ({', '.join(insert_vals)});")
            generated_transact.add(routine_code)

    def _routine_access_value(self, routine):
        features = routine.get("features", {}) or {}
        for feat_info in features.values():
            access_value = str(feat_info.get("access_raw", "")).strip()
            if access_value:
                return access_value
        return "1"


def save_report_json(report, login="usr001", filename=None):
    if filename is None:
        filename = f"{login}_access.json"
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    filepath = os.path.join(OUTPUT_DIR, filename)
    serializable = {}
    for key, value in report.items():
        if key.startswith("_"):
            continue
        if isinstance(value, dict):
            cleaned = {}
            for k, v in value.items():
                try:
                    json.dumps({k: v})
                    cleaned[k] = v
                except (TypeError, ValueError):
                    cleaned[k] = str(v)
            serializable[key] = cleaned
        elif isinstance(value, list):
            serializable[key] = value
        else:
            serializable[key] = value

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(serializable, f, indent=2, ensure_ascii=False, default=str)
    return filepath

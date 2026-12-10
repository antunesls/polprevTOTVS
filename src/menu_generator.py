"""Gera menus canonicos por modulo no formato do Protheus (MPMENU_*).

Estrutura reproduzida dos menus personalizados (M_DEFAULT = '2') de uma base Protheus:

  MPMENU_MENU      M_ID (hex 32), M_NAME, M_MODULE (numero do modulo), M_VERSION, M_DEFAULT '2', M_ARQMENU
  MPMENU_ITEM      pasta raiz: I_FATHER = M_ID, I_TP_MENU '1'
                   rotinas:    I_FATHER = pasta, I_TP_MENU '2', I_ID_FUNC -> MPMENU_FUNCTION
  MPMENU_I18N      N_PAREN_TP '1' (menu) ou '2' (item), N_LANG 1=pt 2=es 3=en
  SYS_USR_MODULE   USR_ID, USR_MODULO (numero), USR_CODMOD (SIGAxxx), USR_ARQMENU = M_ID

Atributos de cada rotina (I_TYPE, I_ACCESS, I_OWNER, I_TABLES, I_RESNAME) e as traducoes sao copiados,
na execucao, do item padrao que ja chama a mesma funcao; sem item padrao, usa valores neutros.
"""

import hashlib
import os

from src.config import OUTPUT_DIR
from src.diagnostics import report_failure
from src.discovery import column_max_length
from src.sql_utils import RollbackPlan, id_collision_guard, insert_lines_at, rollback_path_for, sql_literal, transaction_begin, transaction_end

LANGS = ("1", "2", "3")
FOLDER_LABELS = {"1": "&Rotinas", "2": "&Rutinas", "3": "&Routines"}

REQUIRED_COLUMNS = {
    "MPMENU_MENU": ["M_ID", "M_NAME", "M_MODULE", "M_VERSION", "M_DEFAULT", "M_ARQMENU", "D_E_L_E_T_"],
    "MPMENU_ITEM": ["I_ID_MENU", "I_ID", "I_FATHER", "I_ORDER", "I_TP_MENU", "I_STATUS", "I_ID_FUNC", "I_RESNAME",
                    "I_TYPE", "I_TABLES", "I_ACCESS", "I_OWNER", "I_MODULE", "I_DEFAULT", "D_E_L_E_T_"],
    "MPMENU_FUNCTION": ["F_ID", "F_FUNCTION", "F_DEFAULT", "D_E_L_E_T_"],
    "MPMENU_I18N": ["N_PAREN_TP", "N_PAREN_ID", "N_LANG", "N_DESC", "N_DEFAULT", "D_E_L_E_T_"],
    "SYS_USR_MODULE": ["USR_ID", "USR_MODULO", "USR_CODMOD", "USR_ACESSO", "USR_NIVEL", "USR_ARQMENU", "D_E_L_E_T_"],
}


class CanonicalMenuGenerator:
    def __init__(self, reports, schema, conn=None):
        self.reports = reports or []
        self.schema = schema or {}
        self.conn = conn
        self.rollback_sql = None
        self.skipped_modules = []

    # ------------------------------------------------------------- utilidades
    def _sanitize(self, value):
        return sql_literal(value)

    def _fit(self, table, column, value):
        text = "" if value is None else str(value)
        max_length = column_max_length(self.schema, table, column)
        return text[:max_length] if max_length else text

    def _menu_name_for_module(self, module_name):
        return self._fit("MPMENU_MENU", "M_NAME", f"{module_name}_CANONICO")

    @staticmethod
    def _hex_id(seed):
        return hashlib.md5(seed.encode()).hexdigest().upper()

    def _missing_columns(self):
        missing = []
        for table, columns in REQUIRED_COLUMNS.items():
            if table not in self.schema:
                continue  # sem informacao de schema: assume a estrutura padrao do Protheus
            rows = self.schema.get(table)
            if not rows:
                missing.append(f"{table} (tabela nao encontrada)")
                continue
            present = {str(row.get("COLUMN_NAME", "")).upper() for row in rows}
            missing.extend(f"{table}.{col}" for col in columns if col not in present)
        return missing

    def _fetch(self, sql, failure, consequence):
        if not self.conn:
            return []
        try:
            cursor = self.conn.cursor()
            cursor.execute(sql)
            return cursor.fetchall()
        except Exception as exc:
            report_failure(failure, exc, consequence)
            return []

    def _load_module_numbers(self):
        """Codigo do modulo (SIGACOM) -> numero (2), lido de SYS_USR_MODULE e dos menus existentes."""
        result = {}
        rows = self._fetch(
            "SELECT DISTINCT RTRIM(USR_CODMOD), USR_MODULO FROM SYS_USR_MODULE WHERE D_E_L_E_T_ = ' ' AND USR_MODULO > 0",
            "Nao foi possivel ler os modulos de SYS_USR_MODULE",
            "modulos sem numero conhecido ficarao fora do menu canonico",
        )
        rows += self._fetch(
            "SELECT DISTINCT RTRIM(M_NAME), M_MODULE FROM MPMENU_MENU WHERE D_E_L_E_T_ = ' ' AND M_MODULE > 0",
            "Nao foi possivel ler os modulos de MPMENU_MENU",
            "modulos sem numero conhecido ficarao fora do menu canonico",
        )
        for code, number in rows:
            code = str(code or "").strip().upper()
            if code and number is not None and code not in result:
                result[code] = int(float(number))
        return result

    def _load_existing_function_ids(self):
        rows = self._fetch(
            "SELECT RTRIM(F_FUNCTION), F_ID FROM MPMENU_FUNCTION WHERE D_E_L_E_T_ = ' '",
            "Nao foi possivel ler MPMENU_FUNCTION",
            "funcoes ja cadastradas serao resolvidas so na execucao do script",
        )
        return {str(code).strip().upper(): str(fid).strip() for code, fid in rows if code}

    def _load_user_menu_links(self, user_ids):
        """(usuario, numero do modulo) -> USR_ARQMENU atual, para o rollback restaurar.

        Retorna None quando nao foi possivel ler (sem conexao ou erro)."""
        if not user_ids:
            return {}
        if not self.conn:
            return None
        ids = ", ".join(self._sanitize(u) for u in sorted(user_ids))
        try:
            cursor = self.conn.cursor()
            cursor.execute(f"SELECT USR_ID, USR_MODULO, USR_ARQMENU FROM SYS_USR_MODULE WHERE D_E_L_E_T_ = ' ' AND USR_ID IN ({ids})")
            rows = cursor.fetchall()
        except Exception as exc:
            report_failure(
                "Nao foi possivel ler os vinculos atuais de SYS_USR_MODULE", exc,
                "o rollback nao restaura o menu anterior dos usuarios automaticamente",
            )
            return None
        return {(str(u).strip(), int(float(m))): str(a or "").rstrip() for u, m, a in rows if m is not None}

    # --------------------------------------------------------------- catalogo
    def build_module_catalog(self):
        modules = {}
        for report in self.reports:
            user_id = str(report.get("user_id", "")).strip()
            for routine_info in report.get("routines_summary", []):
                module_name = str(routine_info.get("module", "")).strip().upper()
                routine_code = str(routine_info.get("routine", "")).strip().upper()
                if not module_name or not routine_code:
                    continue
                bucket = modules.setdefault(module_name, {"user_ids": set(), "routines": {}})
                if user_id:
                    bucket["user_ids"].add(user_id)
                bucket["routines"].setdefault(routine_code, {
                    "routine": routine_code,
                    "description": str(routine_info.get("description", "")).strip(),
                })

        return {
            module_name: {
                "module": module_name,
                "menu_name": self._menu_name_for_module(module_name),
                "user_ids": sorted(data["user_ids"]),
                "routines": sorted(data["routines"].values(), key=lambda item: item["routine"]),
            }
            for module_name, data in modules.items()
        }

    # -------------------------------------------------------------------- SQL
    def generate_sql(self, link_mode="replace"):
        """link_mode: 'replace' aponta o menu do modulo dos usuarios para o canonico;
        'add' so cria o vinculo para quem ainda nao tem o modulo."""
        catalog = self.build_module_catalog()
        header = [
            "-- ==============================================",
            "-- Script de criacao de menus canonicos por modulo",
            f"-- Modulos processados: {len(catalog)}",
            f"-- Vinculos de usuario: {link_mode}",
            "-- ==============================================",
            "",
        ]
        missing = self._missing_columns()
        if missing:
            self.rollback_sql = None
            return "\n".join(header + [
                "-- ERRO: a estrutura das tabelas de menu nao e a esperada do Protheus.",
                f"-- Colunas ausentes: {', '.join(missing)}",
                "-- Nenhum comando foi gerado.",
            ])

        module_numbers = self._load_module_numbers()
        existing_functions = self._load_existing_function_ids()
        all_users = {u for data in catalog.values() for u in data["user_ids"]}
        current_links = self._load_user_menu_links(all_users)

        lines = header + transaction_begin()
        guard_index = len(lines)
        name_guards = []
        planned = {"MPMENU_MENU": [], "MPMENU_ITEM": [], "MPMENU_FUNCTION": []}
        created_functions = {}
        menus = []
        self.skipped_modules = []

        for module_name in sorted(catalog):
            data = catalog[module_name]
            module_number = module_numbers.get(module_name)
            if module_number is None:
                self.skipped_modules.append(module_name)
                report_failure(
                    f"Modulo {module_name} sem numero conhecido em SYS_USR_MODULE/MPMENU_MENU",
                    consequence="o menu canonico desse modulo nao foi gerado",
                    once_key=f"menu-module-{module_name}",
                )
                lines += [f"-- Modulo {module_name} ignorado: numero do modulo desconhecido", ""]
                continue

            menu_id = self._hex_id(f"CANON_MENU_{module_name}")
            folder_id = self._hex_id(f"CANON_FOLDER_{module_name}")
            menu_name = data["menu_name"]
            planned["MPMENU_MENU"].append(menu_id)
            planned["MPMENU_ITEM"].append(folder_id)
            menus.append((module_name, module_number, menu_id, menu_name, data["user_ids"]))
            name_guards.append(
                f"IF EXISTS (SELECT 1 FROM MPMENU_MENU WHERE M_NAME = {self._sanitize(menu_name)} AND D_E_L_E_T_ = ' ') "
                f"THROW 50001, {self._sanitize(f'Menu {menu_name} ja existe: execute o rollback anterior antes', )}, 1;"
            )

            lines.append(f"-- Modulo {module_name} ({module_number}): {len(data['routines'])} rotinas")
            lines += self._menu_lines(menu_id, menu_name, module_number)
            lines += self._folder_lines(menu_id, folder_id)

            for order, routine in enumerate(data["routines"], start=2):
                code = routine["routine"]
                if code not in existing_functions and code not in created_functions:
                    func_id = self._hex_id(f"CANON_FUNC_{code}")
                    created_functions[code] = func_id
                    planned["MPMENU_FUNCTION"].append(func_id)
                    lines += self._function_lines(func_id, code)
                item_id = self._hex_id(f"CANON_ITEM_{module_name}_{code}")
                planned["MPMENU_ITEM"].append(item_id)
                lines += self._item_lines(menu_id, folder_id, item_id, code, order, module_number, routine["description"] or code)

            lines += self._user_link_lines(module_name, module_number, menu_id, data["user_ids"], link_mode)
            lines.append("")

        lines += transaction_end()
        guards = list(name_guards)
        guards += id_collision_guard("MPMENU_MENU", "M_ID", planned["MPMENU_MENU"], "menu")
        guards += id_collision_guard("MPMENU_ITEM", "I_ID", planned["MPMENU_ITEM"], "item de menu")
        guards += id_collision_guard("MPMENU_FUNCTION", "F_ID", planned["MPMENU_FUNCTION"], "funcao de menu")
        insert_lines_at(lines, guard_index, guards)

        self.rollback_sql = self._rollback(menus, planned, created_functions, current_links, link_mode)
        return "\n".join(lines)

    def _menu_lines(self, menu_id, menu_name, module_number):
        mid, name = self._sanitize(menu_id), self._sanitize(menu_name)
        arq = self._sanitize(self._fit("MPMENU_MENU", "M_ARQMENU", menu_name))
        desc = self._sanitize(self._fit("MPMENU_I18N", "N_DESC", menu_name))
        return [
            "INSERT INTO MPMENU_MENU (M_ID, M_NAME, M_VERSION, M_MODULE, M_DEFAULT, M_ARQMENU, D_E_L_E_T_)",
            f"SELECT {mid}, {name}, ISNULL(MAX(M_VERSION), '10.1'), {module_number}, '2', {arq}, ' ' FROM MPMENU_MENU WHERE D_E_L_E_T_ = ' ';",
            "INSERT INTO MPMENU_I18N (N_PAREN_TP, N_PAREN_ID, N_LANG, N_DESC, N_DEFAULT, D_E_L_E_T_)",
            f"VALUES ('1', {mid}, '1', {desc}, '2', ' ');",
        ]

    def _folder_lines(self, menu_id, folder_id):
        mid, fid = self._sanitize(menu_id), self._sanitize(folder_id)
        lines = [
            "INSERT INTO MPMENU_ITEM (I_ID_MENU, I_ID, I_FATHER, I_ORDER, I_TP_MENU, I_STATUS, I_ID_FUNC, I_TYPE, I_MODULE, I_DEFAULT, D_E_L_E_T_)",
            f"VALUES ({mid}, {fid}, {mid}, 1, '1', '1', '', 0, 0, '2', ' ');",
        ]
        for lang in LANGS:
            lines.append(
                f"INSERT INTO MPMENU_I18N (N_PAREN_TP, N_PAREN_ID, N_LANG, N_DESC, N_DEFAULT, D_E_L_E_T_) "
                f"VALUES ('2', {fid}, '{lang}', {self._sanitize(FOLDER_LABELS[lang])}, '2', ' ');"
            )
        return lines

    def _function_lines(self, func_id, code):
        code_sql = self._sanitize(code)
        return [
            f"IF NOT EXISTS (SELECT 1 FROM MPMENU_FUNCTION WHERE F_FUNCTION = {code_sql} AND D_E_L_E_T_ = ' ')",
            f"INSERT INTO MPMENU_FUNCTION (F_ID, F_FUNCTION, F_DEFAULT, D_E_L_E_T_) VALUES ({self._sanitize(func_id)}, {code_sql}, '1', ' ');",
        ]

    def _item_lines(self, menu_id, folder_id, item_id, code, order, module_number, description):
        mid, fid, iid, code_sql = (self._sanitize(v) for v in (menu_id, folder_id, item_id, code))
        func_ref = f"(SELECT TOP 1 F_ID FROM MPMENU_FUNCTION WHERE F_FUNCTION = {code_sql} AND D_E_L_E_T_ = ' ' ORDER BY R_E_C_N_O_)"
        # Item padrao que ja chama a mesma funcao (fonte de atributos e traducoes).
        std_item = (
            f"SELECT TOP 1 * FROM MPMENU_ITEM WHERE I_ID_FUNC = {func_ref} AND I_TP_MENU = '2' "
            f"AND I_DEFAULT = '1' AND D_E_L_E_T_ = ' ' ORDER BY R_E_C_N_O_"
        )
        lines = [
            f"-- {' '.join(code.split())}",
            "INSERT INTO MPMENU_ITEM (I_ID_MENU, I_ID, I_FATHER, I_ORDER, I_TP_MENU, I_STATUS, I_ID_FUNC, I_RESNAME, I_TYPE, "
            "I_TABLES, I_ACCESS, I_OWNER, I_MODULE, I_DEFAULT, D_E_L_E_T_)",
            f"SELECT {mid}, {iid}, {fid}, {order}, '2', '1', {func_ref}, ISNULL(s.I_RESNAME, ''), ISNULL(s.I_TYPE, 1), "
            f"ISNULL(s.I_TABLES, ''), ISNULL(s.I_ACCESS, 'xxxxxxxxxx'), ISNULL(s.I_OWNER, '0'), {module_number}, '2', ' '",
            f"FROM (SELECT 1 AS x) d LEFT JOIN ({std_item}) s ON 1 = 1;",
        ]
        fallback = self._sanitize(self._fit("MPMENU_I18N", "N_DESC", description))
        for lang in LANGS:
            std_desc = (
                f"(SELECT TOP 1 n.N_DESC FROM MPMENU_I18N n WHERE n.N_PAREN_TP = '2' AND n.N_LANG = '{lang}' AND n.D_E_L_E_T_ = ' ' "
                f"AND n.N_PAREN_ID = (SELECT I_ID FROM ({std_item}) s))"
            )
            desc_sql = fallback if lang == "1" and description != code else f"ISNULL({std_desc}, {fallback})"
            lines.append(
                f"INSERT INTO MPMENU_I18N (N_PAREN_TP, N_PAREN_ID, N_LANG, N_DESC, N_DEFAULT, D_E_L_E_T_) "
                f"VALUES ('2', {iid}, '{lang}', {desc_sql}, '2', ' ');"
            )
        return lines

    def _user_link_lines(self, module_name, module_number, menu_id, user_ids, link_mode):
        mid, mod_sql = self._sanitize(menu_id), self._sanitize(module_name)
        lines = []
        for user_id in user_ids:
            uid = self._sanitize(user_id)
            where = f"USR_ID = {uid} AND USR_MODULO = {module_number} AND D_E_L_E_T_ = ' '"
            insert = (
                "INSERT INTO SYS_USR_MODULE (USR_ID, USR_ACESSO, USR_MODULO, USR_CODMOD, USR_NIVEL, USR_ARQMENU, D_E_L_E_T_) "
                f"VALUES ({uid}, 'T', {module_number}, {mod_sql}, 5, {mid}, ' ');"
            )
            if link_mode == "replace":
                lines += [
                    f"IF EXISTS (SELECT 1 FROM SYS_USR_MODULE WHERE {where})",
                    f"    UPDATE SYS_USR_MODULE SET USR_ARQMENU = {mid}, USR_ACESSO = 'T' WHERE {where};",
                    "ELSE",
                    f"    {insert}",
                ]
            else:
                lines += [f"IF NOT EXISTS (SELECT 1 FROM SYS_USR_MODULE WHERE {where})", f"    {insert}"]
        return lines

    def _rollback(self, menus, planned, created_functions, current_links, link_mode):
        plan = RollbackPlan(f"menus canonicos por modulo (vinculos: {link_mode})")
        for _module, _number, menu_id, menu_name, _users in menus:
            plan.add_name_guard("MPMENU_MENU", "M_ID", menu_id, "M_NAME", menu_name)
        for code, func_id in created_functions.items():
            plan.add_name_guard("MPMENU_FUNCTION", "F_ID", func_id, "F_FUNCTION", code)

        restore = []
        for module_name, number, menu_id, _name, user_ids in (menus if current_links is not None else []):
            mid = self._sanitize(menu_id)
            for user_id in user_ids:
                previous = current_links.get((user_id, number))
                where = f"USR_ID = {self._sanitize(user_id)} AND USR_MODULO = {number} AND USR_ARQMENU = {mid}"
                if previous is None:
                    restore.append(f"DELETE FROM SYS_USR_MODULE WHERE {where};")
                elif link_mode == "replace":
                    restore.append(f"UPDATE SYS_USR_MODULE SET USR_ARQMENU = {self._sanitize(previous)} WHERE {where};")
        if restore:
            plan.add_statements(
                "Vinculos SYS_USR_MODULE: volta ao menu anterior (lido na geracao) ou remove os vinculos criados",
                restore,
            )
        if current_links is None and menus:
            plan.add_manual(
                "Os vinculos atuais de SYS_USR_MODULE nao foram lidos na geracao: o menu anterior de cada usuario "
                "e desconhecido. Ajuste USR_ARQMENU (ou remova os vinculos criados) antes de apagar o menu",
                [f"UPDATE SYS_USR_MODULE SET USR_ARQMENU = '<menu anterior>' WHERE USR_ARQMENU = {self._sanitize(m[2])};" for m in menus],
            )

        item_ids = planned["MPMENU_ITEM"] + planned["MPMENU_MENU"]
        plan.add_delete("MPMENU_I18N", "N_PAREN_ID", item_ids)
        plan.add_delete("MPMENU_ITEM", "I_ID", planned["MPMENU_ITEM"])
        plan.add_delete("MPMENU_FUNCTION", "F_ID", planned["MPMENU_FUNCTION"])
        plan.add_delete("MPMENU_MENU", "M_ID", planned["MPMENU_MENU"])
        return plan.render()

    def save_sql(self, sql_content, filename="canonical_menus.sql"):
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        filepath = os.path.join(OUTPUT_DIR, filename)
        with open(filepath, "w", encoding="utf-8") as file_handle:
            file_handle.write(sql_content)
        if self.rollback_sql:
            with open(rollback_path_for(filepath), "w", encoding="utf-8") as rollback_file:
                rollback_file.write(self.rollback_sql)
        return filepath

"""Utilitarios compartilhados para geracao de scripts SQL (SQL Server)."""

from src.database import fetch_all
from src.diagnostics import report_failure


def sql_literal(value):
    """Converte um valor Python em literal SQL Server, escapando aspas simples."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    escaped = str(value).replace("'", "''")
    return f"'{escaped}'"


def transaction_begin():
    """Abre a transacao com XACT_ABORT ON: qualquer erro aborta e desfaz tudo."""
    return [
        "SET XACT_ABORT ON;",
        "BEGIN TRANSACTION;",
        "",
    ]


def transaction_end():
    return ["COMMIT TRANSACTION;"]


def id_collision_guard(table, pk_col, ids, label=None):
    """Gera um bloco que aborta o script se algum ID planejado ja existir na tabela.

    Os IDs sao calculados no momento da geracao (MAX atual). Se o script for
    executado depois que outra regra/menu foi criado, a trava evita colisao de
    chave e o XACT_ABORT desfaz a transacao inteira.
    """
    unique_ids = []
    seen = set()
    for value in ids or []:
        if value is None:
            continue
        key = str(value).strip()
        if not key or key in seen:
            continue
        seen.add(key)
        unique_ids.append(value)
    if not table or not pk_col or not unique_ids:
        return []

    message = (
        f"polprevTOTVS: IDs planejados ja existem em {table}.{pk_col}. "
        "O banco mudou desde a geracao; gere o script novamente."
    ).replace("'", "''")
    lines = [f"-- Trava de seguranca: IDs novos de {label or table} nao podem existir"]
    chunk_size = 500
    for start in range(0, len(unique_ids), chunk_size):
        chunk = unique_ids[start:start + chunk_size]
        values = ", ".join(sql_literal(v) for v in chunk)
        lines.append(f"IF EXISTS (SELECT 1 FROM {table} WHERE {pk_col} IN ({values}))")
        lines.append(f"    THROW 50001, '{message}', 1;")
    lines.append("")
    return lines


def insert_lines_at(lines, index, extra):
    """Insere `extra` em `lines` na posicao `index` (in-place)."""
    if extra:
        lines[index:index] = extra
    return lines


def get_max_id(conn, table, pk_col):
    """Retorna MAX(pk_col) como int, ou None se indisponivel/nao numerico."""
    if not conn or not pk_col:
        return None
    try:
        _, rows = fetch_all(conn, f"SELECT MAX({pk_col}) FROM {table}")
    except Exception as exc:
        report_failure(f"Nao foi possivel ler MAX({pk_col}) de {table}", exc, "IDs novos podem colidir; a trava do script vai abortar nesse caso")
        return None
    if rows and rows[0][0] is not None:
        try:
            return int(rows[0][0])
        except (TypeError, ValueError):
            return None
    return None


def _parse_auto_rule_sequence(value):
    text = str(value or "").strip().upper()
    if len(text) == 6 and text.startswith("A") and text[1:].isdigit():
        return int(text[1:])
    return None


def max_auto_rule_sequence(conn, table, pk_col):
    """Maior sequencia numerica de IDs no formato A99999 existente na tabela (0 se nenhum).

    Le os IDs em Python para funcionar tanto em SQL Server quanto no SQLite do
    modo offline, e para ignorar IDs com letras (ex.: 'ADMIN1').
    """
    if not conn or not pk_col:
        return 0
    try:
        _, rows = fetch_all(conn, f"SELECT {pk_col} FROM {table} WHERE {pk_col} LIKE 'A%'")
    except Exception as exc:
        report_failure(f"Nao foi possivel ler os IDs de {table}", exc, "a numeracao de regras novas comecara em A00001; a trava do script vai abortar se colidir")
        return 0
    best = 0
    for row in rows or []:
        seq = _parse_auto_rule_sequence(row[0])
        if seq is not None and seq > best:
            best = seq
    return best


# Sequencias de regra ja reservadas nesta execucao. Varios scripts gerados na
# mesma execucao (um por usuario, organizacional + relatorios) nao podem
# reaproveitar o mesmo ID, pois nenhum deles foi executado no banco ainda.
_reserved_rule_seq = 0


def next_rule_sequence(db_max_seq):
    """Primeira sequencia livre considerando o banco e o que ja foi reservado."""
    return max(int(db_max_seq or 0), _reserved_rule_seq) + 1


def reserve_rule_sequence(last_used_seq):
    global _reserved_rule_seq
    if last_used_seq and int(last_used_seq) > _reserved_rule_seq:
        _reserved_rule_seq = int(last_used_seq)


def reset_rule_sequence_reservations():
    global _reserved_rule_seq
    _reserved_rule_seq = 0


def rollback_path_for(sql_path):
    """Caminho do script de desfazer: <nome>_rollback.sql ao lado do script original."""
    base, ext = sql_path.rsplit(".", 1) if "." in sql_path else (sql_path, "sql")
    return f"{base}_rollback.{ext}"


class RollbackPlan:
    """Acumula o que um script cria para gerar o script de desfazer.

    So entra na parte automatica o que o script criou com ID novo (regras e
    itens de menu). Antes de apagar, o rollback confere que cada ID ainda tem
    o nome que o script gravou: se o script original abortou porque o ID ja
    pertencia a outra regra, o rollback aborta em vez de apagar a regra alheia.

    Alteracoes em dados que ja existiam (vinculos IF NOT EXISTS, complementos,
    soft deletes, vinculos substituidos) entram como comandos comentados para
    revisao manual, porque o script nao sabe como estavam antes.
    """

    def __init__(self, title):
        self.title = title
        self.guards = []      # (table, pk_col, id, name_col, expected_name)
        self.deletes = []     # (table, key_col, ids), executados na ordem
        self.statements = []  # (descricao, [comandos]) executados antes dos deletes
        self.manual = []      # (descricao, [comandos sugeridos])

    def add_name_guard(self, table, pk_col, row_id, name_col, expected_name):
        if table and pk_col and name_col and row_id is not None:
            self.guards.append((table, pk_col, row_id, name_col, expected_name))

    def add_delete(self, table, key_col, ids):
        ids = [i for i in (ids or []) if i is not None and str(i).strip()]
        if table and key_col and ids:
            self.deletes.append((table, key_col, ids))

    def add_new_rules(self, rules, cols):
        """rules: [(rule_id, rule_name)]; cols: rules_pk, rules_name, usr_rul, fet_rul, trn_rul."""
        rules = [(rid, name) for rid, name in rules or [] if rid]
        if not rules or not cols.get("rules_pk"):
            return
        for rule_id, rule_name in rules:
            self.add_name_guard("SYS_RULES", cols["rules_pk"], rule_id, cols.get("rules_name"), rule_name)
        ids = [rid for rid, _ in rules]
        self.add_delete("SYS_RULES_USR_RULES", cols.get("usr_rul"), ids)
        self.add_delete("SYS_RULES_FEATURES", cols.get("fet_rul"), ids)
        self.add_delete("SYS_RULES_TRANSACT", cols.get("trn_rul"), ids)
        self.add_delete("SYS_RULES", cols["rules_pk"], ids)

    def add_statements(self, description, statements):
        """Comandos executaveis que rodam (na transacao, apos as travas) antes dos deletes."""
        statements = [s for s in statements or [] if s]
        if statements:
            self.statements.append((description, statements))

    def add_manual(self, description, statements=()):
        self.manual.append((description, list(statements)))

    def is_empty(self):
        return not self.deletes and not self.statements and not self.manual

    def render(self):
        lines = [
            "-- ==============================================",
            f"-- ROLLBACK: {' '.join(str(self.title).split())}",
            "-- Desfaz o que o script original criou com IDs novos.",
            "-- Execute somente se o script original foi executado com sucesso.",
            "-- ==============================================",
            "",
        ]
        if self.deletes or self.statements:
            lines.extend(transaction_begin())
            if self.guards:
                lines.append("-- Trava: cada ID ainda deve ter o nome criado pelo script original")
                message = (
                    "polprevTOTVS rollback: um ID nao tem mais o nome criado pelo script original; "
                    "nada foi apagado. Revise manualmente."
                )
                for table, pk_col, row_id, name_col, expected in self.guards:
                    lines.append(
                        f"IF EXISTS (SELECT 1 FROM {table} WHERE {pk_col} = {sql_literal(row_id)} "
                        f"AND {name_col} <> {sql_literal(expected)})"
                    )
                    lines.append(f"    THROW 50002, {sql_literal(message)}, 1;")
                lines.append("")
            for description, statements in self.statements:
                lines.append(f"-- {' '.join(str(description).split())}")
                lines.extend(statements)
                lines.append("")
            for table, key_col, ids in self.deletes:
                chunk_size = 500
                for start in range(0, len(ids), chunk_size):
                    values = ", ".join(sql_literal(v) for v in ids[start:start + chunk_size])
                    lines.append(f"DELETE FROM {table} WHERE {key_col} IN ({values});")
            lines.append("")
            lines.extend(transaction_end())
            lines.append("")
        else:
            lines.append("-- Nada criado com ID novo: nao ha remocao automatica.")
            lines.append("")
        if self.manual:
            lines.append("-- ==============================================")
            lines.append("-- NAO REVERTIDO AUTOMATICAMENTE (revise antes de executar)")
            lines.append("-- O script original alterou dados que podiam existir antes dele.")
            lines.append("-- Os comandos abaixo estao comentados de proposito.")
            lines.append("-- ==============================================")
            for description, statements in self.manual:
                lines.append("")
                lines.append(f"-- {' '.join(str(description).split())}")
                for statement in statements:
                    lines.append(f"-- {' '.join(str(statement).split())}")
        return "\n".join(lines) + "\n"

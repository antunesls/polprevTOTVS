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

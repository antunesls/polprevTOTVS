"""Avisos de falhas recuperaveis.

Varias consultas tem um fallback (ex.: tabela ausente no modo offline). O
fallback e correto, mas o usuario precisa saber quando ele mudou o resultado:
um bloqueio ACBROWSE nao lido, por exemplo, faz uma rotina parecer liberada.
O aviso vai para stderr (gravado tambem no log da sessao) uma vez por tipo.
"""

import sys

_reported = set()


def report_failure(context, exc=None, consequence=None, once_key=None):
    key = once_key or context
    if key in _reported:
        return
    _reported.add(key)
    detail = f" ({type(exc).__name__}: {exc})" if exc is not None else ""
    tail = f" Consequencia: {consequence}" if consequence else ""
    print(f"[AVISO] {context}{detail}.{tail}", file=sys.stderr)


def reset_reported_failures():
    _reported.clear()

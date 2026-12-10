"""Utilitarios compartilhados para os HTMLs gerados."""

import json


def json_for_script_tag(data, indent=None):
    """Serializa JSON seguro para embutir em <script>.

    Um texto vindo do banco contendo '</script>' fecharia a tag e quebraria a
    pagina (ou injetaria HTML). Escapar '</' e os separadores de linha U+2028 e
    U+2029 mantem o JSON valido e inofensivo.
    """
    text = json.dumps(data, indent=indent, ensure_ascii=False)
    return text.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")

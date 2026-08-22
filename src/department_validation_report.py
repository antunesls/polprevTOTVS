import os
import re
import unicodedata


def _escape_html(value):
    text = str(value or "")
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _slug_department(value):
    text = str(value or "SEM_DEPARTAMENTO").strip() or "SEM_DEPARTAMENTO"
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    invalid = '<>:"/\\|?*'
    for char in invalid:
        text = text.replace(char, "_")
    text = re.sub(r"\s+", "_", text).strip("_")
    return text.upper() or "SEM_DEPARTAMENTO"


def _allowed_routines(report):
    has_group_default = any(
        str(group.get("group_id") or "").strip() == "*" or str(group.get("group_name") or "").strip() == "*"
        for group in report.get("groups", [])
    )

    routines = []
    for routine in report.get("routines_summary", []):
        effective_access = str(routine.get("effective_access") or "").strip().upper()
        in_menu = bool(routine.get("in_menu"))
        disabled_by_acbrowse = bool(routine.get("disabled_by_acbrowse"))

        allowed = (effective_access == "PERMITIDO")
        if not allowed and not has_group_default:
            allowed = effective_access == "SEM_REGRA" and in_menu and not disabled_by_acbrowse

        if not allowed:
            continue

        permissions = []
        for name, info in (routine.get("features") or {}).items():
            if str((info or {}).get("access") or "").strip().upper() == "PERMITIDO":
                permissions.append(str(name).strip())
        if not permissions:
            available_ops = []
            unavailable_count = 0
            browse_permissions = routine.get("browse_permissions", []) or []
            browse_names = {
                1: "Pesquisar",
                2: "Visualizar",
                3: "Incluir",
                4: "Alterar",
                5: "Excluir",
                6: "Cod.Barra",
                7: "Copiar",
                8: "Retornar",
                9: "Prep.Doc.Saida",
                10: "Extra",
            }
            for item in browse_permissions:
                menu_oper = int(item.get("menu_oper") or 0)
                if item.get("available"):
                    if menu_oper in browse_names:
                        available_ops.append(browse_names[menu_oper])
                else:
                    unavailable_count += 1
            if available_ops and unavailable_count > 0:
                permissions = available_ops
        if not permissions:
            permissions.append("Acesso a rotina")
        routines.append({
            "routine": str(routine.get("routine") or "").strip(),
            "description": str(routine.get("description") or "").strip(),
            "menu_name": str(routine.get("menu_name") or "").strip(),
            "module": str(routine.get("module") or "").strip(),
            "permissions": permissions,
        })
    return routines


def _code_sort_key(item):
    code = str(item.get("code") or "").strip()
    if code.isdigit():
        return (0, int(code))
    return (1, code)


def _render_access_codes(report):
    grouped = {}
    count = 0
    for item in sorted(report.get("access_codes", []) or [], key=_code_sort_key):
        code = str(item.get("code") or "").strip()
        if not code:
            continue
        name = str(item.get("name") or "").strip()
        desc = str(item.get("description") or "").strip()
        label = name or desc or code
        functions = item.get("functions") or []
        category = "Outros"
        if functions:
            category = str(functions[0] or "").strip() or category
        grouped.setdefault(category, []).append({"code": code, "label": label, "description": desc or label})
        count += 1

    if not count:
        return (
            '<div class="access-section">'
            '<div class="access-title"><strong>Codigos de acesso (SYS_USR_ACCESS)</strong>'
            '<span class="access-count">0</span></div>'
            '<div class="muted">Nenhum codigo ativo</div>'
            '</div>'
        )

    groups_html = []
    for category in sorted(grouped):
        chips = []
        for item in grouped[category]:
            chips.append(
                '<span class="access-chip" title="{description}">'
                '<span class="access-code">{code}</span>'
                '<span class="access-label">{label}</span>'
                '</span>'.format(
                    code=_escape_html(item["code"]),
                    label=_escape_html(item["label"]),
                    description=_escape_html(item["description"]),
                )
            )
        groups_html.append(
            '<div class="access-group">'
            f'<div class="access-group-title">{_escape_html(category)}</div>'
            f'<div class="access-chip-list">{"".join(chips)}</div>'
            '</div>'
        )

    return (
        '<div class="access-section">'
        '<div class="access-title"><strong>Codigos de acesso (SYS_USR_ACCESS)</strong>'
        f'<span class="access-count">{count}</span></div>'
        f'{"".join(groups_html)}'
        '</div>'
    )


def _grouped_reports(reports):
    grouped = {}
    for report in reports or []:
        dept = str(report.get("user_depto") or "").strip() or "SEM_DEPARTAMENTO"
        grouped.setdefault(dept, []).append(report)
    return grouped


def _render_user_page(report):
    allowed = _allowed_routines(report)
    groups = [str(group.get("group_name") or group.get("group_id") or "").strip() for group in report.get("groups", []) if str(group.get("group_name") or group.get("group_id") or "").strip()]

    header = [
        f"<h2>{_escape_html(report.get('user_name') or report.get('user') or '')}</h2>",
        '<div class="summary-grid">',
        f"<div class=\"summary-item\"><span>Login</span><strong>{_escape_html(report.get('user') or '')}</strong></div>",
        f"<div class=\"summary-item\"><span>Departamento</span><strong>{_escape_html(report.get('user_depto') or 'SEM_DEPARTAMENTO')}</strong></div>",
        f"<div class=\"summary-item summary-wide\"><span>Grupos</span><strong>{_escape_html(', '.join(groups) if groups else 'Nenhum grupo informado')}</strong></div>",
        f"<div class=\"summary-item\"><span>Rotinas liberadas</span><strong>{len(allowed)}</strong></div>",
        '</div>',
        _render_access_codes(report),
    ]

    org_context = report.get("organizational_context") or {}
    created_sets = [str(item).strip() for item in org_context.get("global_created_sets", []) if str(item).strip()]
    reused_rules = [str(item).strip() for item in org_context.get("reused_existing_rules", []) if str(item).strip()]
    if created_sets or reused_rules:
        header.append("<div class=\"meta\"><strong>Contexto organizacional:</strong></div>")
        if created_sets:
            header.append(f"<div class=\"meta\"><strong>Conjuntos globais:</strong> {_escape_html(', '.join(created_sets))}</div>")
        if reused_rules:
            header.append(f"<div class=\"meta\"><strong>Regras reaproveitadas:</strong> {_escape_html(', '.join(reused_rules))}</div>")

    if not allowed:
        body = '<div class="empty">Nenhuma permissao liberada encontrada</div>'
    else:
        rows = []
        for routine in allowed:
            rows.append(
                '<tr data-routine="{routine}" data-description="{description}">'.format(
                    routine=_escape_html(routine["routine"]),
                    description=_escape_html(routine["description"]),
                )
                + f"<td>{_escape_html(routine['routine'])}</td>"
                f"<td>{_escape_html(routine['description'])}</td>"
                f"<td>{_escape_html(', '.join(routine['permissions']))}</td>"
                f"<td>{_escape_html(routine['menu_name'])}</td>"
                f"<td>{_escape_html(routine['module'])}</td>"
                "</tr>"
            )
        body = (
            "<table><thead><tr><th>Rotina</th><th>Descricao</th><th>Permissoes</th><th>Menu</th><th>Modulo</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
            '<div class="empty search-empty" hidden>Nenhuma rotina encontrada para a busca</div>'
        )

    return f"<section class=\"user-page\">{''.join(header)}{body}</section>"


def _render_department_html(department, reports, empresa_name=""):
    total_allowed = sum(len(_allowed_routines(report)) for report in reports)
    user_pages = "".join(_render_user_page(report) for report in sorted(reports, key=lambda item: str(item.get("user_name") or item.get("user") or "").upper()))
    title = f"RELATORIO DE VALIDACAO - {department}"
    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{_escape_html(title)}</title>
<style>
* {{ box-sizing: border-box; }}
body {{ font-family: Arial, sans-serif; color: #222; margin: 0; background: #f5f6f8; }}
.cover {{ padding: 32px; background: #fff; border-bottom: 1px solid #d0d7de; }}
.cover h1 {{ margin: 0 0 10px; font-size: 26px; }}
.cover .meta {{ margin: 4px 0; color: #444; }}
.search-bar {{ position: sticky; top: 0; z-index: 10; padding: 14px 32px; background: #eef4ff; border-bottom: 1px solid #c8d7f0; }}
.search-bar label {{ display: block; margin-bottom: 6px; font-size: 12px; font-weight: 700; color: #274472; text-transform: uppercase; letter-spacing: .04em; }}
.search-bar input {{ width: 100%; max-width: 620px; padding: 11px 12px; border: 1px solid #9fb5d5; border-radius: 8px; font-size: 14px; background: #fff; }}
.user-page {{ background: #fff; margin: 18px auto; width: 210mm; min-height: 297mm; padding: 18mm 16mm; box-shadow: 0 2px 8px rgba(0,0,0,0.08); page-break-after: always; }}
.user-page h2 {{ margin: 0 0 14px; font-size: 22px; }}
.user-page .meta {{ margin: 6px 0; font-size: 13px; }}
.summary-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-bottom: 14px; }}
.summary-item {{ padding: 10px 12px; border: 1px solid #d0d7de; border-radius: 8px; background: #f8fafc; }}
.summary-item span {{ display: block; margin-bottom: 4px; color: #667085; font-size: 11px; text-transform: uppercase; letter-spacing: .04em; }}
.summary-item strong {{ font-size: 13px; color: #1f2937; }}
.summary-wide {{ grid-column: 1 / -1; }}
.access-section {{ margin: 14px 0 18px; padding: 12px; border: 1px solid #d8e2ef; border-radius: 10px; background: #fbfdff; }}
.access-title {{ display: flex; align-items: center; gap: 8px; margin-bottom: 10px; color: #1f2937; }}
.access-count {{ display: inline-flex; min-width: 22px; height: 22px; align-items: center; justify-content: center; padding: 0 7px; border-radius: 999px; background: #dbeafe; color: #1d4ed8; font-size: 12px; font-weight: 700; }}
.access-group {{ margin-top: 10px; }}
.access-group-title {{ margin-bottom: 6px; color: #475467; font-size: 12px; font-weight: 700; }}
.access-chip-list {{ display: flex; flex-wrap: wrap; gap: 7px; }}
.access-chip {{ display: inline-flex; align-items: center; gap: 7px; padding: 6px 9px; border: 1px solid #bdd7ff; border-radius: 999px; background: #eff6ff; color: #1f2937; font-size: 12px; }}
.access-code {{ display: inline-flex; min-width: 30px; justify-content: center; padding: 2px 6px; border-radius: 999px; background: #1d4ed8; color: #fff; font-weight: 700; }}
.access-label {{ font-weight: 600; }}
.muted {{ color: #667085; font-size: 12px; }}
table {{ width: 100%; border-collapse: collapse; margin-top: 18px; }}
th, td {{ border: 1px solid #d0d7de; padding: 8px 10px; text-align: left; vertical-align: top; font-size: 12px; }}
th {{ background: #f1f3f5; }}
.empty {{ margin-top: 18px; padding: 12px; border: 1px dashed #d0d7de; color: #666; background: #fafbfc; }}
@media print {{
  body {{ background: #fff; }}
  .search-bar {{ display: none; }}
  .cover {{ page-break-after: always; }}
  .user-page {{ margin: 0; width: auto; min-height: auto; box-shadow: none; }}
}}
</style>
</head>
<body>
<section class="cover">
  <h1>{_escape_html(title)}</h1>
  <div class="meta"><strong>Empresa:</strong> {_escape_html(empresa_name or 'EMPRESA')}</div>
  <div class="meta"><strong>Departamento:</strong> {_escape_html(department)}</div>
  <div class="meta"><strong>Usuarios:</strong> {len(reports)}</div>
  <div class="meta"><strong>Rotinas liberadas:</strong> {total_allowed}</div>
</section>
<section class="search-bar">
  <label for="routineSearch">Busca global</label>
  <input id="routineSearch" type="search" placeholder="Buscar rotina ou descricao..." autocomplete="off">
</section>
{user_pages}
<script>
(function () {{
  function normalizeSearch(value) {{
    return String(value || '')
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .toLowerCase();
  }}

  var input = document.getElementById('routineSearch');
  if (!input) {{
    return;
  }}

  input.addEventListener('input', function () {{
    var query = normalizeSearch(input.value);
    document.querySelectorAll('.user-page').forEach(function (page) {{
      var visibleRows = 0;
      page.querySelectorAll('tbody tr[data-routine]').forEach(function (row) {{
        var text = normalizeSearch(row.dataset.routine + ' ' + row.dataset.description);
        var visible = !query || text.indexOf(query) !== -1;
        row.hidden = !visible;
        if (visible) {{
          visibleRows += 1;
        }}
      }});
      var empty = page.querySelector('.search-empty');
      if (empty) {{
        empty.hidden = !query || visibleRows > 0;
      }}
    }});
  }});
}}());
</script>
</body>
</html>"""


def generate_department_validation_reports(reports, output_dir, empresa_name=""):
    os.makedirs(output_dir, exist_ok=True)
    for file_name in os.listdir(output_dir):
        if file_name.lower().endswith(".html"):
            try:
                os.remove(os.path.join(output_dir, file_name))
            except OSError:
                pass
    output_paths = []
    for department, department_reports in sorted(_grouped_reports(reports).items()):
        file_name = f"{_slug_department(department)}.html"
        output_path = os.path.join(output_dir, file_name)
        html = _render_department_html(department, department_reports, empresa_name)
        with open(output_path, "w", encoding="utf-8") as handle:
            handle.write(html)
        output_paths.append(output_path)
    return output_paths

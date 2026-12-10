#!/usr/bin/env python
# -*- coding: utf-8 -*-
import sys
import os

if sys.version_info < (3, 10):
    sys.exit("polprevTOTVS requer Python 3.10 ou superior.")
import json
import atexit
import fnmatch
import glob

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.database import get_connection, build_connection_string
from src.discovery import discover_columns_for_tables, print_schema_summary
from src.config import SCHEMA_TABLES, OUTPUT_DIR, DB_CONFIG, load_user_config, save_user_config
import src.config as cfg
from src.user_mapper import UserMapper
from src.menu_generator import CanonicalMenuGenerator
from src.privilege_generator import PrivilegeGenerator, save_report_json
from src.sql_utils import max_auto_rule_sequence, next_rule_sequence, rollback_path_for
from src.report_privilege_generator import ReportPrivilegeGenerator, collect_report_routines, extract_report_routines
from src.dashboard import generate_html
from src.department_validation_report import generate_department_validation_reports
from src.file_logger import start_file_logging, stop_file_logging
from src.tier3 import apply_department_canonicalization, build_department_analysis, build_equivalent_profile_groups, build_tier4_users, load_existing_rules, load_existing_rule_ids, normalize_tier3_sets, routine_permissions, user_routine_items
from src.diagnostics import report_failure
from src.cli.ui import (
    BANNER,
    C,
    SPINNER_CHARS,
    error,
    fail,
    info,
    ok,
    section,
    show_offline_banner,
    spin,
    spin_stop,
    spin_text,
    success,
    warn,
    wizard_step,
    wizard_summary,
)

_runtime_log_state = None


def cls():
    os.system("cls" if os.name == "nt" else "clear")


def wait_enter():
    print(f"\n  {C['dim']}{'─' * 54}{C['reset']}")
    input(f"  {C['dim']}Pressione ENTER para voltar ao menu...{C['reset']}")


def initialize_runtime_logging():
    import src.config as runtime_cfg

    if not getattr(runtime_cfg, "FILE_LOGGING_ENABLED", True):
        return None

    state = start_file_logging(runtime_cfg.LOG_DIR)
    info(f"Log da sessao: {state['path']}")
    return state


def shutdown_runtime_logging(state):
    stop_file_logging(state)


def run_export():
    section("EXPORTAR DADOS")
    spin("Conectando ao banco MSSQL...", 0.6)
    try:
        with get_connection() as conn:
            ok("Conectado com sucesso!")

            section("DISCOVERY")
            spin("Descobrindo estrutura das tabelas...", 1.0)
            schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
            ok()
            print_schema_summary(schema)

            section("GERANDO SQL")
            from src.data_exporter import generate_export_sql
            filepath = generate_export_sql(schema)
            ok()
            success(f"Script SQL salvo em: {C['bold']}{filepath}{C['reset']}")
            print()
            info("Instrucoes:")
            info("  1. Abra o arquivo export.sql no SSMS")
            info("  2. Execute contra o banco Protheus")
            info("  3. Salve o resultado (coluna unica) como export.json")
            info("  4. Opcao 6 no menu para importar o JSON")
    except Exception as e:
        fail(str(e))
        warn("Verifique conexao e credenciais.")


def run_import():
    section("IMPORTAR DADOS")
    default_path = os.path.join(OUTPUT_DIR, "export.json")
    json_path = input(f"  Caminho do arquivo JSON [{default_path}]: ").strip()
    if not json_path:
        json_path = default_path

    if not os.path.exists(json_path):
        error(f"Arquivo nao encontrado: {json_path}")
        return

    from src.data_importer import import_and_set_offline
    if import_and_set_offline(json_path):
        info(f"Modo offline ativo. Pronto para processar.")
        print()
        info("Proximos passos:")
        info("  - Opcao 1: Mapear acessos de um usuario")
        info("  - Opcao 2: Mapear + Gerar script de privilegios")
        info("  - Opcao 3: Mapear + Gerar dashboard HTML")
        info("  - O processamento usara os dados importados (sem conexao ao banco)")
    else:
        error("Falha ao importar dados.")


def run_clean_privileges():
    section("LIMPAR TABELAS DE PRIVILEGIOS")

    lines = []
    lines.append("-- ==============================================")
    lines.append("-- Script de limpeza - Tabelas de Privilegios")
    lines.append("-- ATENCAO: Remove TODOS os registros de privilegios")
    lines.append("-- ==============================================")
    lines.append("")
    lines.append("BEGIN TRANSACTION")
    lines.append("")
    lines.append("DELETE FROM SYS_RULES_USR_RULES;")
    lines.append("DELETE FROM SYS_RULES_GRP_RULES;")
    lines.append("DELETE FROM SYS_RULES_FEATURES;")
    lines.append("DELETE FROM SYS_RULES;")
    lines.append("")
    lines.append("COMMIT")
    lines.append("")

    sql_content = "\n".join(lines)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    filepath = os.path.join(OUTPUT_DIR, "clean_privileges.sql")
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(sql_content)

    success(f"Script de limpeza salvo em: {C['bold']}{filepath}{C['reset']}")
    print()
    info("Ordem de execucao recomendada:")
    info("  1. Execute clean_privileges.sql no SSMS")
    info(f"  2. Execute {cfg.EMPRESA_NAME}_organizacional.sql")


def _default_telemetry_metrics_path():
    from src.telemetry_analyzer import default_metrics_path
    return default_metrics_path(OUTPUT_DIR)


def _default_telemetry_export_path():
    from src.telemetry_analyzer import default_export_path
    return default_export_path(OUTPUT_DIR)


def run_telemetry_analysis():
    section("ANALISE DE TELEMETRIA")
    default_metrics = _default_telemetry_metrics_path()
    default_export = _default_telemetry_export_path()

    metrics_path = input(f"  Arquivo de telemetria [{default_metrics}]: ").strip() or default_metrics
    export_path = input(f"  Arquivo de usuarios/acessos [{default_export}]: ").strip() or default_export

    if not os.path.exists(metrics_path):
        error(f"Arquivo de telemetria nao encontrado: {metrics_path}")
        return
    if not os.path.exists(export_path):
        error(f"Arquivo de usuarios/acessos nao encontrado: {export_path}")
        return

    try:
        from src.telemetry_analyzer import analyze_export_telemetry

        def progress(index, total, login):
            if index == 1 or index == total or index % 25 == 0:
                info(f"Mapeando usuario {index}/{total}: {login}")

        result = analyze_export_telemetry(metrics_path, export_path, OUTPUT_DIR, progress=progress)
        json_path = os.path.join(OUTPUT_DIR, "telemetry_analysis.json")
        html_path = os.path.join(OUTPUT_DIR, "telemetry_analysis.html")
        success(f"Analise JSON salva em: {C['bold']}{json_path}{C['reset']}")
        success(f"Dashboard HTML salvo em: {C['bold']}{html_path}{C['reset']}")
        info(f"Rotinas usadas: {result['summary']['routines_used']}")
        info(f"Candidatas a descarte: {result['summary']['unused_allowed_routines']}")
        info(f"Uso sem acesso efetivo: {result['summary']['used_without_effective_access']}")

        stats = result.get("statistics", {}) or {}
        global_stats = stats.get("global", {}) or {}
        by_department = stats.get("by_department", []) or []
        by_user = stats.get("by_user", []) or []
        concentration_users = stats.get("concentration_users", {}) or {}

        info(f"Total de chamadas: {global_stats.get('total_calls', 0)} | Usuarios ativos: {global_stats.get('distinct_users', 0)}")
        if by_department:
            top_dept = by_department[0]
            info(f"Departamento com maior uso: {top_dept.get('depto')} ({top_dept.get('calls', 0)} chamadas)")
        if by_user:
            top_user = by_user[0]
            info(f"Usuario com maior uso: {top_user.get('user')} ({top_user.get('total_calls', 0)} chamadas, perfil {top_user.get('profile', 'medio')})")
        info(f"Concentracao de uso entre usuarios (Gini): {concentration_users.get('gini', 0)}")
    except Exception as e:
        fail(str(e))


def _default_adjusted_rules_path():
    candidates = []
    for folder in (OUTPUT_DIR, os.path.join(os.path.expanduser("~"), "Downloads")):
        for path in glob.glob(os.path.join(folder, "regras_ajustadas*.json")):
            if os.path.isfile(path):
                candidates.append(path)
    if candidates:
        return max(candidates, key=os.path.getmtime)
    return os.path.join(OUTPUT_DIR, "regras_ajustadas.json")


def run_delta_sql_from_adjusted_json(json_path=None):
    """Gera o SQL delta em Python a partir do JSON salvo no Admin Panel.

    E o caminho recomendado: usa as colunas reais do banco, IDs de regra livres,
    vinculos idempotentes e soft delete restrito a regra removida.
    """
    section("SQL DAS REGRAS AJUSTADAS")
    from src.organizational_privileges import generate_delta_sql

    if json_path is None:
        default_path = _default_adjusted_rules_path()
        json_path = input(f"  Arquivo JSON do Admin Panel [{default_path}]: ").strip().strip('"') or default_path
    if not os.path.exists(json_path):
        error(f"Arquivo nao encontrado: {json_path}")
        return None
    try:
        with open(json_path, "r", encoding="utf-8-sig") as f:
            inventory = json.load(f)
    except (OSError, ValueError) as e:
        error(f"Nao foi possivel ler o JSON: {e}")
        return None
    if not isinstance(inventory, dict) or not isinstance(inventory.get("rules"), list):
        error("JSON invalido: esperado um objeto com a lista 'rules' (salvo pelo botao JSON do Admin Panel).")
        return None

    empresa = cfg.EMPRESA_NAME or "EMPRESA"
    try:
        with get_connection() as conn:
            schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
            sql, rollback_sql = generate_delta_sql(inventory, schema, empresa, conn=conn, return_rollback=True)
    except Exception as e:
        fail(str(e))
        return None

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in empresa)
    sql_path = os.path.join(OUTPUT_DIR, f"{safe_name}_delta.sql")
    with open(sql_path, "w", encoding="utf-8") as f:
        f.write(sql)
    rollback_path = rollback_path_for(sql_path)
    with open(rollback_path, "w", encoding="utf-8") as f:
        f.write(rollback_sql)
    success(f"Script delta salvo em: {C['bold']}{sql_path}{C['reset']}")
    info(f"Script de desfazer: {rollback_path}")
    rules = inventory.get("rules", [])
    info(f"Regras no JSON: {len(rules)} | Vinculos removidos: {len(inventory.get('deleted_bindings') or [])}")
    return sql_path


_cached_routine_user_metrics = None

def _load_routine_user_metrics():
    global _cached_routine_user_metrics
    if _cached_routine_user_metrics is not None:
        return _cached_routine_user_metrics
    metrics_path = _default_telemetry_metrics_path()
    if not os.path.exists(metrics_path):
        _cached_routine_user_metrics = False
        return None
    try:
        from src.telemetry_analyzer import load_prometheus_metrics
        metrics = load_prometheus_metrics(metrics_path)
        _cached_routine_user_metrics = metrics.get("routine_users", {}) or {}
        return _cached_routine_user_metrics
    except Exception:
        _cached_routine_user_metrics = False
        return None


def _llm_min_routine_users():
    from src.config import LLM_MIN_ROUTINE_USERS, LLM_MIN_ROUTINE_USERS_TELEMETRY
    return LLM_MIN_ROUTINE_USERS_TELEMETRY if _load_routine_user_metrics() else LLM_MIN_ROUTINE_USERS


def _apply_telemetry_filter_for_rules(reports, min_calls=1, metrics=None):
    metrics_path = _default_telemetry_metrics_path()
    if metrics is None and not os.path.exists(metrics_path):
        return reports
    try:
        from src.telemetry_analyzer import filter_reports_by_telemetry
        filtered_reports, summary = filter_reports_by_telemetry(reports, metrics_path=metrics_path if metrics is None else None, metrics=metrics, min_calls=min_calls)
        removed = summary.get("removed_routines", 0)
        print(f"  {C['yellow']}[TELEMETRIA]{C['reset']} Filtro ativo: {removed} rotina(s) sem uso removida(s) das regras.")
        info(f"Arquivo: {metrics_path} | Corte minimo: {min_calls} chamada(s)")
        return filtered_reports
    except Exception as e:
        warn(f"Nao foi possivel aplicar filtro de telemetria: {e}")
        return reports


def wizard_box(title, subtitle=None):
    cls()
    print(BANNER)
    from src.database import is_offline
    if is_offline():
        show_offline_banner()
    CY = C["cyan"]; R = C["reset"]; B = C["bold"]; D = C["dim"]
    print(f"  {CY}{chr(0x2550) * 56}{R}")
    print(f"  {CY}  {B}{title}{R}")
    if subtitle:
        print(f"  {CY}  {D}{subtitle}{R}")
    print(f"  {CY}{chr(0x2550) * 56}{R}")
    print()


def wizard_prompt_yn(question, default="N"):
    B = C["bold"]; D = C["dim"]; R = C["reset"]
    val = input(f"  {B}{question}{R} (S/N) [{D}{default}{R} | X = cancelar]: ").strip().upper()
    if val == "X":
        return None
    if val == "S":
        return True
    if val == "N":
        return False
    return default.upper() == "S"


# ══════════════════════════════════════════════
# WIZARD — Mapeamento de Acessos
# ══════════════════════════════════════════════

def wizard_mapeamento(current_login="usr001"):
    B = C["bold"]; D = C["dim"]; R = C["reset"]; G = C["green"]; Y = C["yellow"]; CY = C["cyan"]; RD = C["red"]
    is_org_mode = (cfg.PRIVILEGE_MODE == "organizational_layer")

    login = current_login
    batch = False
    gen_priv = False
    gen_report_priv = False
    rule_name = ""
    gen_dash = False
    gen_menu = False
    menu_link_mode = "replace"
    clean_files = False
    telemetry_source = False
    metrics_path = ""

    wizard_box("WIZARD — Mapeamento de Acessos", "Passo a passo para mapear usuarios e gerar artefatos")

    # ETAPA 1 — Usuario
    while True:
        wizard_box("WIZARD — Mapeamento de Acessos")
        wizard_step(1, 10, "Qual usuario deseja mapear?")
        info("Digite o login do usuario ou ENTER para mapear TODOS os usuarios.")
        print()
        val = input(f"  {B}Usuario{R} [{D}{login} | ENTER = TODOS | X = cancelar{R}]: ").strip()
        if val.upper() == "X":
            info("Wizard cancelado.")
            return current_login
        if val:
            login = val
            batch = False
        else:
            batch = True
        break

    # ETAPA 2 — Fonte das rotinas
    while True:
        wizard_box("WIZARD — Mapeamento de Acessos")
        wizard_step(2, 10, "Qual a fonte das rotinas para o mapeamento?")
        info("M = menu atribuido aos usuarios (comportamento padrao)")
        info("T = somente telemetria de uso real (rotinas efetivamente utilizadas)")
        print()
        val = input(f"  {B}Fonte{R} [{D}M = menu | T = telemetria | X = cancelar{R}]: ").strip().upper()
        if val == "X":
            info("Wizard cancelado.")
            return current_login
        if not val or val == "M":
            telemetry_source = False
            break
        if val == "T":
            telemetry_source = True
            break
        warn("Opcao invalida. Use M ou T.")

    if telemetry_source:
        default_metrics = _default_telemetry_metrics_path()
        while True:
            wizard_box("WIZARD — Mapeamento de Acessos")
            wizard_step(2, 10, "Arquivo de telemetria (metricas Prometheus)")
            info("Arquivo com as metricas protheus_routine_calls_total /")
            info("protheus_routine_user_calls_total exportadas do ambiente.")
            print()
            val = input(f"  {B}Arquivo{R} [{D}{default_metrics} | X = cancelar{R}]: ").strip()
            if val.upper() == "X":
                info("Wizard cancelado.")
                return current_login
            metrics_path = val or default_metrics
            if not os.path.exists(metrics_path):
                warn(f"Arquivo nao encontrado: {metrics_path}")
                continue
            break

    # ETAPA 3 — Gerar privilegios?
    while True:
        wizard_box("WIZARD — Mapeamento de Acessos")
        wizard_step(3, 10, "Gerar script de privilegios (SQL)?")
        if is_org_mode:
            info("No modo organizacional, gera um SQL consolidado por camadas.")
            info("A geracao usa todos os usuarios, mesmo que um login especifico tenha sido informado.")
        else:
            info("Gera script SQL com INSERTs para a tabela SYS_RULES.")
        print()
        result = wizard_prompt_yn("Gerar script SQL?", "N")
        if result is None:
            info("Wizard cancelado.")
            return login
        gen_priv = result
        break

    # ETAPA 4 — Privilegios de relatorios por modulo?
    reports_implicit = is_org_mode or telemetry_source
    while True:
        wizard_box("WIZARD — Mapeamento de Acessos")
        wizard_step(4, 10, "Gerar/atualizar privilegios de relatorios por modulo?")
        if reports_implicit:
            info("Relatorios sao definidos pelos MENUS (pasta Relatorios ou prefixo xxxR*)")
            info("e consolidados automaticamente em regras REL_<modulo>.")
        else:
            info("Cria ou atualiza regras REL_<modulo> com todos os relatorios do dominio.")
            info("A geracao e modulo-wide: quando habilitada, considera todos os usuarios ativos.")
        print()
        result = wizard_prompt_yn("Gerar privilegios de relatorios?", "N")
        if result is None:
            info("Wizard cancelado.")
            return login
        gen_report_priv = result
        break

    # ETAPA 5 — Nome da regra
    if gen_priv and not is_org_mode:
        if batch:
            default_rule = "ACESSOS_BATCH"
        else:
            default_rule = f"ACESSOS_{login.upper()[:8]}"
        while True:
            wizard_box("WIZARD — Mapeamento de Acessos")
            wizard_step(5, 10, "Nome do grupo de regras")
            info("Identificador do grupo de regras no Protheus (max 10 caracteres).")
            print()
            val = input(f"  {B}Nome da regra{R} [{D}{default_rule} | X = cancelar{R}]: ").strip()
            if val.upper() == "X":
                info("Wizard cancelado.")
                return login
            if val:
                rule_name = val
            else:
                rule_name = default_rule
            break
    else:
        rule_name = ""

    # ETAPA 6 — Menu canonico?
    if telemetry_source:
        gen_menu = False
        info("Menus canonicos exigem mapeamento por menu: opcao desabilitada para fonte telemetria.")
    else:
        while True:
            wizard_box("WIZARD — Mapeamento de Acessos")
            wizard_step(6, 10, "Gerar menu canonico por modulo?")
            info("Cria um menu unico por modulo com todas as rotinas encontradas.")
            info("A exibicao final continua sendo controlada por privilegios.")
            print()
            result = wizard_prompt_yn("Gerar menu canonico + vinculos?", "N")
            if result is None:
                info("Wizard cancelado.")
                return login
            gen_menu = result
            break

    # ETAPA 7 — Modo do vinculo do menu
    if gen_menu:
        while True:
            wizard_box("WIZARD — Mapeamento de Acessos")
            wizard_step(7, 10, "Como tratar os vinculos atuais do modulo?")
            info("S = usuarios que ja tem o modulo passam a usar o menu canonico")
            info("A = mantem o menu atual de quem ja tem o modulo; so adiciona o modulo a quem nao tem")
            print()
            val = input(f"  {B}Modo do vinculo{R} [{D}S = substituir | A = adicionar | X = cancelar{R}]: ").strip().upper()
            if val == "X":
                info("Wizard cancelado.")
                return login
            if not val or val == "S":
                menu_link_mode = "replace"
                break
            if val == "A":
                menu_link_mode = "add"
                break
            warn("Opcao invalida. Use S ou A.")

    # ETAPA 8 — Dashboard?
    while True:
        wizard_box("WIZARD — Mapeamento de Acessos")
        wizard_step(8, 10, "Gerar dashboard HTML?")
        info("Gera um dashboard grafico com a arvore de menus e permissoes.")
        print()
        result = wizard_prompt_yn("Gerar dashboard?", "N")
        if result is None:
            info("Wizard cancelado.")
            return login
        gen_dash = result
        break

    # ETAPA 9 — Reusar ou apagar arquivos anteriores?
    while True:
        wizard_box("WIZARD — Mapeamento de Acessos")
        wizard_step(9, 10, "Reusar arquivos ou apagar e recriar?")
        info("S = apagar arquivos gerados anteriores e mapear do zero")
        info("N = manter arquivos existentes e complementar o mapeamento")
        print()
        result = wizard_prompt_yn("Apagar arquivos gerados anteriores?", "N")
        if result is None:
            info("Wizard cancelado.")
            return login
        clean_files = result
        break

    # ETAPA 10 — Confirmacao
    while True:
        wizard_box("WIZARD — Mapeamento de Acessos")
        wizard_step(10, 10, "Confirmacao")

        user_disp = login if not batch else f"{Y}TODOS (batch){R}"
        fonte_disp = f"{G}TELEMETRIA{R} ({os.path.basename(metrics_path)})" if telemetry_source else f"{D}MENU ATRIBUIDO{R}"
        if gen_priv and is_org_mode:
            priv_disp = f"{G}SIM{R} (SQL organizacional por camadas)"
        else:
            priv_disp = f"{G}SIM{R} ({rule_name})" if gen_priv else f"{D}NAO{R}"
        if reports_implicit:
            report_priv_disp = f"{G}AUTO{R} (REL_<modulo> dos menus)"
        else:
            report_priv_disp = f"{G}SIM{R} (REL_<modulo>, modulo-wide)" if gen_report_priv else f"{D}NAO{R}"
        if telemetry_source:
            menu_disp = f"{D}NAO{R} (exige menu)"
        else:
            menu_disp = f"{G}SIM{R} ({'substituir' if menu_link_mode == 'replace' else 'adicionar'})" if gen_menu else f"{D}NAO{R}"
        dash_disp = f"{G}SIM{R}" if gen_dash else f"{D}NAO{R}"
        clean_disp = f"{G}APAGAR{R}" if clean_files else f"{D}REUSAR{R}"

        wizard_summary("Resumo da operacao", [
            ("Usuario       ", user_disp),
            ("Fonte         ", fonte_disp),
            ("Gerar SQL     ", priv_disp),
            ("Relatorios    ", report_priv_disp),
            ("Gerar Menu    ", menu_disp),
            ("Gerar Dashboard", dash_disp),
            ("Arquivos      ", clean_disp),
        ])

        val = input(f"  {B}[S]{R} Executar  {D}[E]{R} Refazer  {D}[X]{R} Cancelar\n  {B}Opcao:{R} ").strip().upper()

        if val == "X":
            info("Wizard cancelado.")
            return login
        if val == "S":
            break
        if val == "E":
            return wizard_mapeamento(login)

    # EXECUTAR
    cls()
    print(BANNER)

    if clean_files:
        _clear_generated_mapping_files()

    if gen_report_priv and not batch and not reports_implicit:
        warn("Privilegios de relatorios sao modulo-wide. Mapeando todos os usuarios ativos.")
        run_report_privileges()

    if gen_menu and not batch:
        warn("Menus canonicos sao gerados com base em TODOS os usuarios ativos.")
        info(f"O login informado ({login}) sera usado apenas para o mapeamento individual solicitado.")
        report = None
        if gen_priv or gen_dash:
            report, schema, login_result = run_mapping(login, telemetry_source=telemetry_source, metrics_path=metrics_path)
            if report:
                if gen_priv:
                    run_generate_privileges(report, schema, login_result, rule_name=rule_name)
                if gen_dash:
                    run_dashboard(login_result)
        run_batch(gen_priv=False, rule_name="", gen_dash=False, gen_menu=True, menu_link_mode=menu_link_mode)
        return login

    if is_org_mode and gen_priv:
        if telemetry_source:
            info("Fonte telemetria: a geracao organizacional usa todos os usuarios com uso registrado.")
            run_batch_organizational("2", gen_report_priv=gen_report_priv, telemetry_source=True, metrics_path=metrics_path)
            return login

        if not batch:
            org_scope = _ask_org_scope(login)
            if org_scope is None:
                info("Operacao cancelada.")
                return login
            if org_scope == "user":
                report, schema, login_result = run_mapping(login)
                if report:
                    run_scoped_admin("user", login, schema=schema, conn=report.get("_conn"))
                return login
            elif org_scope == "department":
                report, schema, login_result = run_mapping(login)
                if report:
                    dept = report.get("user_depto", "").strip()
                    if not dept:
                        warn("Usuario sem departamento definido. Gerando apenas para o usuario.")
                        run_scoped_admin("user", login, schema=schema, conn=report.get("_conn"))
                    else:
                        run_scoped_admin("department", dept, schema=schema, conn=report.get("_conn"))
                return login
            else:
                run_batch_organizational("2", gen_report_priv=gen_report_priv)
                return login

        run_batch_organizational("2", gen_report_priv=gen_report_priv)
        return login

    if batch:
        run_batch(gen_priv=gen_priv, rule_name=rule_name, gen_dash=gen_dash, gen_menu=gen_menu, menu_link_mode=menu_link_mode, gen_report_priv=gen_report_priv, telemetry_source=telemetry_source, metrics_path=metrics_path)
    else:
        report, schema, login_result = run_mapping(login, telemetry_source=telemetry_source, metrics_path=metrics_path)
        if report:
            if gen_priv:
                run_generate_privileges(report, schema, login_result, rule_name=rule_name)
            if gen_menu:
                run_generate_canonical_menus([report], schema, filename=f"{login}_canonical_menus.sql", link_mode=menu_link_mode)
            if gen_dash:
                run_dashboard(login_result)

    return login


# ══════════════════════════════════════════════
# WIZARD — Exportar Dados
# ══════════════════════════════════════════════

def wizard_export():
    B = C["bold"]; D = C["dim"]; R = C["reset"]; G = C["green"]

    wizard_box("WIZARD — Exportar Dados", "Gerar script SQL para extracao offline")

    # ETAPA 1 — Confirmacao
    while True:
        wizard_box("WIZARD — Exportar Dados")
        wizard_step(1, 2, "Confirmar exportacao")
        info("Sera gerado um script SQL para extrair todas as tabelas do schema.")
        info("Execute o script no SSMS e salve o resultado como export.json.")
        print()
        result = wizard_prompt_yn("Confirmar exportacao?", "S")
        if result is None:
            info("Wizard cancelado.")
            return
        if not result:
            info("Exportacao cancelada.")
            return
        break

    # ETAPA 2 — Executar
    wizard_box("WIZARD — Exportar Dados")
    wizard_step(2, 2, "Executando...")
    run_export()


# ══════════════════════════════════════════════
# WIZARD — Importar Dados
# ══════════════════════════════════════════════

def wizard_import():
    B = C["bold"]; D = C["dim"]; R = C["reset"]; G = C["green"]

    wizard_box("WIZARD — Importar Dados", "Carregar dados offline (export.json)")

    default_path = os.path.join(OUTPUT_DIR, "export.json")
    json_path = default_path

    # ETAPA 1 — Caminho do arquivo
    while True:
        wizard_box("WIZARD — Importar Dados")
        wizard_step(1, 2, "Caminho do arquivo JSON")
        info("Arquivo export.json gerado pela opcao de exportacao.")
        print()
        val = input(f"  {B}Caminho{R} [{D}{default_path} | X = cancelar{R}]: ").strip()
        if val.upper() == "X":
            info("Wizard cancelado.")
            return
        if val:
            json_path = val
        elif not os.path.exists(json_path):
            error(f"Arquivo padrao nao encontrado: {json_path}")
            continue
        if not os.path.exists(json_path):
            error(f"Arquivo nao encontrado: {json_path}")
            continue
        break

    # ETAPA 2 — Confirmar e executar
    while True:
        wizard_box("WIZARD — Importar Dados")
        wizard_step(2, 2, "Confirmacao")
        wizard_summary("Resumo da operacao", [
            ("Arquivo", f"{G}{json_path}{R}"),
        ])
        val = input(f"  {B}[S]{R} Importar  {D}[E]{R} Alterar caminho  {D}[X]{R} Cancelar\n  {B}Opcao:{R} ").strip().upper()
        if val == "X":
            info("Wizard cancelado.")
            return
        if val == "S":
            break
        if val == "E":
            return wizard_import()

    cls()
    print(BANNER)
    section("IMPORTAR DADOS")
    from src.data_importer import import_and_set_offline
    if import_and_set_offline(json_path):
        info("Modo offline ativo. Pronto para processar.")
        print()
        info("Proximos passos:")
        info("  - Opcao 1: Mapear acessos de um usuario")
    else:
        error("Falha ao importar dados.")


# ══════════════════════════════════════════════
# WIZARD — Limpar Tabelas
# ══════════════════════════════════════════════

def wizard_clean():
    B = C["bold"]; D = C["dim"]; R = C["reset"]; G = C["green"]; RD = C["red"]

    wizard_box("WIZARD — Limpar Tabelas", "Gerar script DELETE para tabelas de privilegios")

    # ETAPA 1 — Confirmacao com alerta
    while True:
        wizard_box("WIZARD — Limpar Tabelas")
        wizard_step(1, 2, "Confirmacao — ATENCAO!")
        warn("Esta operacao gera um script SQL que remove TODOS os registros")
        warn("das tabelas de privilegios (SYS_RULES, SYS_RULES_USR_RULES,")
        warn("SYS_RULES_GRP_RULES, SYS_RULES_FEATURES).")
        print()
        result = wizard_prompt_yn("Confirmar geracao do script de limpeza?", "N")
        if result is None:
            info("Wizard cancelado.")
            return
        if not result:
            info("Limpeza cancelada.")
            return
        break

    # ETAPA 2 — Executar
    wizard_box("WIZARD — Limpar Tabelas")
    wizard_step(2, 2, "Executando...")
    run_clean_privileges()


# ══════════════════════════════════════════════
# WIZARD — Analise Organizacional
# ══════════════════════════════════════════════

def wizard_org_analysis():
    B = C["bold"]; D = C["dim"]; R = C["reset"]; G = C["green"]

    wizard_box("WIZARD — Analise Organizacional", "Mapeia usuarios e analisa camadas (Tiers 1-4)")

    # ETAPA 1 — Fonte dos dados
    while True:
        wizard_box("WIZARD — Analise Organizacional")
        wizard_step(1, 2, "Fonte dos dados")
        info("Escolha como obter os dados dos usuarios.")
        print()
        print(f"  {B}[M]{R} Mapear do banco (completo)")
        print(f"     {D}Conecta ao SQL Server e mapeia todos os usuarios{R}")
        print()
        print(f"  {B}[R]{R} Reusar arquivos mapeados (rapido)")
        print(f"     {D}Carrega os *_access.json ja existentes na pasta output/{R}")
        print()
        val = input(f"  {B}Opcao{R} [X = cancelar]: ").strip().upper()
        if val == "X":
            info("Wizard cancelado.")
            return
        if val in ("M", "R"):
            break
        error("Opcao invalida. Use M ou R.")

    # ETAPA 2 — Confirmar e executar
    while True:
        wizard_box("WIZARD — Analise Organizacional")
        wizard_step(2, 2, "Confirmacao")
        fonte_disp = f"{G}Banco SQL Server{R}" if val == "M" else f"{G}Arquivos output/{R}"
        wizard_summary("Resumo da operacao", [
            ("Fonte dos dados", fonte_disp),
            ("Empresa        ", f"{G}{cfg.EMPRESA_NAME}{R}"),
        ])
        action = input(f"  {B}[S]{R} Executar  {D}[E]{R} Alterar  {D}[X]{R} Cancelar\n  {B}Opcao:{R} ").strip().upper()
        if action == "X":
            info("Wizard cancelado.")
            return
        if action == "S":
            break
        if action == "E":
            return wizard_org_analysis()

    cls()
    print(BANNER)
    if val == "R":
        all_reports = _load_reports_from_files()
        if not all_reports:
            error("Nenhum arquivo *_access.json encontrado em output/.")
            return
        print(f"  {C['green']}Carregados {len(all_reports)} relatorios.{C['reset']}")
        _run_org_analysis_with_reports(all_reports)
    else:
        run_organizational_analysis()


def _filter_ignored_group_users(reports):
    ignored_ids = {str(g).strip() for g in cfg.IGNORED_USER_GROUP_IDS if str(g).strip()}
    ignored_user_ids = {str(u).strip() for u in cfg.IGNORED_USER_IDS if str(u).strip()}
    ignored_logins = {str(l).strip().lower() for l in cfg.IGNORED_USER_LOGINS if str(l).strip()}

    filtered = []
    removed = []
    for rep in reports:
        groups = rep.get("groups", []) or []
        if any(str(g.get("group_id", "")).strip() in ignored_ids for g in groups):
            removed.append(rep.get("user", "?"))
            continue
        if str(rep.get("user_id", "")).strip() in ignored_user_ids:
            removed.append(rep.get("user", "?"))
            continue
        if str(rep.get("user", "")).strip().lower() in ignored_logins:
            removed.append(rep.get("user", "?"))
            continue
        filtered.append(rep)

    if removed:
        print(f"  {C['yellow']}[FILTRO]{C['reset']} {len(removed)} usuarios ignorados (admin/grupo): {', '.join(removed)}")

    return filtered


def _run_org_analysis_with_reports(all_reports):
    global _saved_llm_clusters
    G = C["green"]; CY = C["cyan"]; D = C["dim"]; B = C["bold"]; Y = C["yellow"]; R = C["reset"]

    all_reports = _filter_ignored_group_users(all_reports)
    all_reports = _apply_telemetry_filter_for_rules(all_reports)

    zero_routine_users = []
    filtered_reports = []
    for rep in all_reports:
        if len(rep.get("routines_summary", [])) == 0:
            zero_routine_users.append(rep["user"])
        else:
            filtered_reports.append(rep)
    if zero_routine_users:
        print(f"  {Y}[FILTRO]{R} {len(zero_routine_users)} usuarios sem rotinas ignorados.")
    if not filtered_reports:
        warn("Nenhum usuario com rotinas encontrado. Abortando.")
        return
    all_reports = apply_department_canonicalization(filtered_reports)

    section("TIER 1 — GERAL")
    all_sets = []
    for rep in all_reports:
        rset = set(r["routine"] for r in rep.get("routines_summary", []) if r.get("routine"))
        all_sets.append(rset)
    tier1_common = all_sets[0].copy()
    for s in all_sets[1:]:
        tier1_common &= s
    print(f"  Rotinas comuns a TODOS ({len(all_reports)} usuarios): {G}{len(tier1_common)}{R}")

    tier1_routines = []
    routines_details = {}
    for rep in all_reports:
        for r in rep.get("routines_summary", []):
            code = r.get("routine", "")
            if code not in routines_details:
                routines_details[code] = r.get("description", "")
    for code in sorted(tier1_common):
        tier1_routines.append({"code": code, "desc": routines_details.get(code, "")})

    section("TIER 2 — DEPARTAMENTOS")
    dept_users = {}
    for rep in all_reports:
        dept = rep.get("user_depto", "").strip()
        if not dept:
            dept = "SEM_DEPARTAMENTO"
        if dept not in dept_users:
            dept_users[dept] = []
        dept_users[dept].append(rep)
    min_users = cfg.department_min_users()
    common_by_dept = build_department_common_routines(all_reports, min_users=min_users)
    tier2_data = []
    for dept_name in sorted(dept_users.keys()):
        reps = dept_users[dept_name]
        if len(reps) < min_users:
            continue
        common = common_by_dept.get(dept_name, set())
        if common:
            dept_routines = []
            for code in sorted(common):
                dept_routines.append({"code": code, "desc": routines_details.get(code, "")})
            tier2_data.append({
                "depto": dept_name,
                "routines": dept_routines,
                "users": [r["user"] for r in reps],
            })
            print(f"  {G}{dept_name}{R}: {len(reps)} usuarios, {len(common)} rotinas comuns")
    print(f"  Departamentos com rotinas comuns: {G}{len(tier2_data)}{R}")

    section("TIER 3 — PERFIS E CONJUNTOS FUNCIONAIS")
    tier3_clusters = []
    tier2_routines_map = {}
    for d in tier2_data:
        tier2_routines_map[d["depto"]] = set(r["code"] for r in d["routines"])
    profile_groups = build_equivalent_profile_groups(all_reports, tier1_common, tier2_routines_map, routine_user_metrics=_load_routine_user_metrics())
    if profile_groups:
        tier3_clusters.extend(profile_groups)
        print(f"  Perfis equivalentes automaticos: {G}{len(profile_groups)}{R}")
    users_data = []
    for rep in all_reports:
        routines = []
        for r in rep.get("routines_summary", []):
            code = r.get("routine", "")
            desc = r.get("description", "")
            if code:
                routines.append({"code": code, "description": desc, "permissions": routine_permissions(r)})
        users_data.append({"user": rep["user"], "routines": routines})
    if cfg.LLM_API_KEY:
        from src.llm_categorizer import suggest_clusters
        llm_result = suggest_clusters(users_data, min_users=_llm_min_routine_users())
        if llm_result and llm_result.get("clusters"):
            tier3_clusters.extend(normalize_tier3_sets(llm_result.get("clusters", []), all_reports, routine_user_metrics=_load_routine_user_metrics()))
        else:
            warn("LLM nao retornou conjuntos funcionais validos.")
    else:
        info("Sem LLM configurada. Tier 3 vazio — ajuste manualmente no dashboard.")
    tier3_users = set()
    for c in tier3_clusters:
        tier3_users.update(c.get("users", []))
    tier3_unclustered = sorted(set(rep["user"] for rep in all_reports) - tier3_users)

    section("TIER 4 — EXCLUSIVO POR USUARIO")
    tier4_users = build_tier4_users(all_reports, tier1_common, tier2_routines_map, tier3_clusters)
    exclusive_count = sum(1 for u in tier4_users if u["exclusive_count"] > 0)
    print(f"  Usuarios com rotinas exclusivas: {G}{exclusive_count}{R}")

    _generate_org_dashboards(all_reports, tier1_routines, tier2_data, tier3_clusters, tier3_unclustered, tier4_users)
    json_path = os.path.join(OUTPUT_DIR, f"clusters_{cfg.EMPRESA_NAME}.json")
    print(f"  {CY}{chr(0x2554)}{'═' * 54}{chr(0x2557)}{R}")
    print(f"  {CY}{chr(0x2551)}{R} {B}[C]{R} Carregar JSON de {OUTPUT_DIR}/clusters_{cfg.EMPRESA_NAME}.json")
    print(f"  {CY}{chr(0x2551)}{R} {B}[V]{R} Voltar (descartar tudo)")
    print(f"  {CY}{chr(0x255A)}{'═' * 54}{chr(0x255D)}{R}")
    action2 = input(f"  Opcao: ").strip().upper()
    if action2 == "V":
        info("Conjuntos funcionais descartados.")
        return
    if action2 == "C":
        if not os.path.exists(json_path):
            warn(f"Arquivo nao encontrado: {json_path}")
            return
        with open(json_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        tier3_saved = loaded.get("tier3", loaded).get("clusters", loaded.get("clusters", []))
        if not tier3_saved:
            warn("JSON nao contem conjuntos funcionais do Tier 3.")
            return
        _saved_llm_clusters = tier3_saved
        ok(f"{len(tier3_saved)} conjuntos funcionais carregados. Use opcao 3 para gerar o SQL.")
    else:
        warn("Opcao invalida. Conjuntos funcionais descartados.")


def _load_existing_links(conn):
    from src.database import fetch_dicts
    from src.discovery import column_exists
    links = {}
    try:
        usr_rows = fetch_dicts(conn, "SELECT USER_ID, USR_RL_ID FROM SYS_RULES_USR_RULES")
        rul_rows = fetch_dicts(conn, "SELECT RL__ID, RL__CODIGO FROM SYS_RULES")
        usr_del = column_exists({}, "SYS_USR", ["D_E_L_E_T_"])
        usr_block = column_exists({}, "SYS_USR", ["USR_MSBLQL"])
        usr_where = ""
        if usr_del:
            usr_where = " WHERE D_E_L_E_T_ = ' '"
            if usr_block:
                usr_where += " AND USR_MSBLQL != '1'"
        usr_info_rows = fetch_dicts(conn, f"SELECT USR_ID, USR_CODIGO FROM SYS_USR{usr_where}")
    except Exception:
        return links

    rule_id_to_name = {}
    for row in rul_rows:
        rule_id_to_name[str(row.get("RL__ID", "")).strip()] = str(row.get("RL__CODIGO", "")).strip()

    user_id_to_login = {}
    for row in usr_info_rows:
        user_id_to_login[str(row.get("USR_ID", "")).strip()] = str(row.get("USR_CODIGO", "")).strip()

    for row in usr_rows:
        rule_id = str(row.get("USR_RL_ID", "")).strip()
        user_id = str(row.get("USER_ID", "")).strip()
        rule_name = rule_id_to_name.get(rule_id, "")
        if not rule_name:
            continue
        links.setdefault(rule_name, {"linked_users": [], "linked_groups": []})
        login = user_id_to_login.get(user_id, "")
        links[rule_name]["linked_users"].append({"user_id": user_id, "login": login})

    try:
        grp_rows = fetch_dicts(conn, "SELECT GROUP_ID, GR__RL_ID FROM SYS_RULES_GRP_RULES")
        grp_info_rows = fetch_dicts(conn, "SELECT GR__ID, GR__NOME FROM SYS_GRP_GROUP")
    except Exception:
        grp_rows = []
        grp_info_rows = []

    grp_id_to_name = {}
    for row in grp_info_rows:
        grp_id_to_name[str(row.get("GR__ID", "")).strip()] = str(row.get("GR__NOME", "")).strip()

    for row in grp_rows:
        rule_id = str(row.get("GR__RL_ID", "")).strip()
        group_id = str(row.get("GROUP_ID", "")).strip()
        rule_name = rule_id_to_name.get(rule_id, "")
        if not rule_name:
            continue
        links.setdefault(rule_name, {"linked_users": [], "linked_groups": []})
        group_name = grp_id_to_name.get(group_id, "")
        links[rule_name]["linked_groups"].append({"group_id": group_id, "group_name": group_name})

    return links


def _next_free_rule_sequence(conn):
    """Primeira sequencia A99999 livre em SYS_RULES (considera reservas desta execucao)."""
    return next_rule_sequence(max_auto_rule_sequence(conn, "SYS_RULES", "RL__ID"))


def _generate_org_dashboards(all_reports, tier1_routines, tier2_data, tier3_clusters, tier3_unclustered, tier4_users, existing_rules=None, existing_links=None, conn=None, menu_reports=None):
    G = C["green"]; CY = C["cyan"]; R = C["reset"]
    section("DASHBOARD")

    if existing_rules is None and conn is not None:
        try:
            existing_rules = load_existing_rules(conn)
        except Exception:
            existing_rules = {}

    if existing_links is None and conn is not None:
        try:
            from src.user_mapper import UserMapper
            from src.discovery import discover_columns_for_tables
            existing_links = _load_existing_links(conn)
        except Exception:
            existing_links = {}

    if existing_links:
        active_logins = {str(rep.get("user", "")).strip().lower() for rep in all_reports or []}
        for link_info in existing_links.values():
            link_info["linked_users"] = [
                user_info for user_info in link_info.get("linked_users", [])
                if str(user_info.get("login", "")).strip().lower() in active_logins
            ]

    tier4_map = {}
    for user_entry in (tier4_users or []):
        login = user_entry.get("login", "")
        if login:
            tier4_map[login] = set(user_entry.get("exclusive_routines", []) or [])

    rule_name_to_id = {}
    if conn is not None:
        try:
            rule_name_to_id = load_existing_rule_ids(conn)
        except Exception as exc:
            report_failure("Nao foi possivel ler os IDs das regras existentes", exc, "o Admin Panel mostrara regras existentes sem rule_id")

    from src.consolidated_inventory import build_consolidated_inventory
    consolidated = build_consolidated_inventory(
        all_reports,
        existing_rules or {},
        existing_links or {},
        set(r.get("code", "") for r in (tier1_routines or []) if r.get("code")),
        {item["depto"]: set(r["code"] for r in item.get("routines", [])) for item in (tier2_data or [])},
        {c.get("name", f"CLUSTER_{i}"): {"routines": c.get("routines", []), "members": c.get("users", []), "reuses_existing_rule": c.get("reuses_existing_rule")} for i, c in enumerate(tier3_clusters or [])},
        tier4_map,
        rule_name_to_id,
        menu_reports=menu_reports,
    )

    from src.html_admin import generate_admin_html
    admin_path = os.path.join(OUTPUT_DIR, "camadas_admin.html")
    generate_admin_html(consolidated, admin_path, cfg.EMPRESA_NAME, next_rule_seq=_next_free_rule_sequence(conn))

    import webbrowser
    webbrowser.open(f"file://{os.path.abspath(admin_path)}")
    print(f"  {G}Admin Panel gerado:{R} {admin_path}")
    print(f"  {CY}O navegador foi aberto com o Admin Panel.{R}")
    print()


def _ask_org_scope(login):
    B = C["bold"]; D = C["dim"]; R = C["reset"]; CY = C["cyan"]; G = C["green"]
    while True:
        cls()
        print(BANNER)
        print(f"  {CY}  {B}Escopo da Geracao{R}")
        print(f"  {CY}  {D}Para quem gerar as regras?{R}")
        print()
        print(f"  {B}[U]{R} Apenas o usuario {G}{login}{R}")
        print(f"  {D}Gera regra P_US_{login.upper()[:15]} e Admin Panel individual.{R}")
        print()
        print(f"  {B}[D]{R} Departamento do usuario {G}{login}{R}")
        print(f"  {D}Gera regra departamental comum + excecoes individuais.{R}")
        print()
        print(f"  {B}[T]{R} Todos os usuarios (organizacional completo)")
        print(f"  {D}Analise por camadas com todos os tiers (1-4).{R}")
        print()
        val = input(f"  {B}Opcao{R} [{G}U{R} | {G}D{R} | {G}T{R} | X = cancelar]: ").strip().upper()
        if val == "X":
            return None
        if val in ("U", "D", "T"):
            return {"U": "user", "D": "department", "T": "all"}[val]


def run_scoped_admin(scope_type, scope_value, mapper=None, schema=None, conn=None):
    B = C["bold"]; D = C["dim"]; R = C["reset"]; G = C["green"]; Y = C["yellow"]; RD = C["red"]; CY = C["cyan"]

    if not cfg.EMPRESA_NAME:
        warn("Nome da empresa nao definido. Configure em Parametrizacao -> Nome da empresa.")
        return None

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    own_conn = False
    if conn is None:
        section("CONEXAO")
        spin("Conectando ao banco MSSQL...", 0.6)
        conn_ctx = get_connection()
        conn = conn_ctx.__enter__()
        own_conn = True

    try:
        if schema is None:
            section("DISCOVERY")
            spin("Descobrindo estrutura das tabelas...", 1.0)
            schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
            ok()
            print_schema_summary(schema)

        if mapper is None:
            mapper = UserMapper(schema, conn)

        if scope_type == "user":
            section(f"USUARIO: {scope_value}")
            report = mapper.build_full_report(scope_value)
            if report is None:
                error(f"Usuario '{scope_value}' nao encontrado ou sem dados.")
                return None
            report["_conn"] = conn
            json_path = save_report_json(report, scope_value)
            all_reports = apply_department_canonicalization([report])

            login = scope_value
            user_routines = set(r["routine"] for r in report.get("routines_summary", []) if r.get("routine"))
            tier1_routines = set()
            tier2_routines = {}
            tier4_routines = {login: user_routines}

        elif scope_type == "department":
            section(f"DEPARTAMENTO: {scope_value}")

            users = mapper.list_non_blocked_users()
            if not users:
                warn("Nenhum usuario nao bloqueado encontrado.")
                return None

            dept_users = [
                u for u in users
                if str(u.get("depto", "")).strip().upper() == scope_value.upper()
            ]
            if not dept_users:
                dept_users = [
                    u for u in users
                    if scope_value.upper() in str(u.get("depto", "")).strip().upper()
                ]
            if not dept_users:
                error(f"Nenhum usuario encontrado no departamento '{scope_value}'.")
                return None

            print(f"\n  {G}{len(dept_users)}{R} usuarios encontrados no departamento '{scope_value}'.")

            all_reports = []
            failed = 0
            for i, user_info in enumerate(dept_users, 1):
                ulogin = user_info["login"]
                spin(f"[{i}/{len(dept_users)}] Mapeando {ulogin}...", 0.3)
                try:
                    ureport = mapper.build_full_report(ulogin)
                    if ureport is None:
                        failed += 1
                        continue
                    ureport["_conn"] = conn
                    json_path = save_report_json(ureport, ulogin)
                    all_reports.append(ureport)
                except Exception as e:
                    warn(f"Falha ao mapear {ulogin}: {e}")
                    failed += 1

            ok(f"Mapeados: {G}{len(all_reports)}{R} | Falhas: {RD}{failed}{R}")

            if not all_reports:
                error("Nenhum relatorio gerado. Abortando.")
                return None

            all_reports = _filter_ignored_group_users(all_reports)
            all_reports = _apply_telemetry_filter_for_rules(all_reports)

            if not all_reports:
                error("Todos os usuarios do departamento foram ignorados pelo filtro de grupo. Abortando.")
                return None

            all_reports = apply_department_canonicalization(all_reports)

            user_routine_sets = {}
            for rep in all_reports:
                ulogin = rep["user"]
                routines = set(r["routine"] for r in rep.get("routines_summary", []) if r.get("routine"))
                user_routine_sets[ulogin] = routines

            all_sets = list(user_routine_sets.values())
            common_routines = all_sets[0].copy() if all_sets else set()
            for s in all_sets[1:]:
                common_routines &= s

            print(f"\n  Rotinas comuns ao departamento: {G}{len(common_routines)}{R}")

            tier1_routines = set()
            tier2_routines = {scope_value: common_routines}

            tier4_routines = {}
            for ulogin, routines in user_routine_sets.items():
                exclusive = routines - common_routines
                if exclusive:
                    tier4_routines[ulogin] = exclusive
                    print(f"  {Y}{ulogin}{R}: {len(exclusive)} rotinas exclusivas")

        else:
            error(f"Escopo desconhecido: {scope_type}")
            return None

        section("REGRAS EXISTENTES")
        spin("Inventariando regras do banco...", 0.8)
        try:
            existing_rules = load_existing_rules(conn)
            existing_links = _load_existing_links(conn)
            ok(f"{len(existing_rules)} regras, {len(existing_links)} vinculos encontrados")
        except Exception:
            existing_rules = {}
            existing_links = {}
            warn("Nao foi possivel carregar regras existentes.")

        try:
            rule_name_to_id = load_existing_rule_ids(conn)
        except Exception:
            rule_name_to_id = {}

        section("INVENTARIO")
        from src.consolidated_inventory import build_consolidated_inventory

        tier4_map = {login: routines for login, routines in tier4_routines.items()}

        consolidated = build_consolidated_inventory(
            all_reports,
            existing_rules,
            existing_links,
            tier1_routines,
            tier2_routines,
            {},
            tier4_map,
            rule_name_to_id,
        )

        total_rules = len(consolidated.get("rules", []))
        new_rules = sum(1 for r in consolidated.get("rules", []) if r.get("action") == "CRIAR")
        complement = sum(1 for r in consolidated.get("rules", []) if r.get("action") == "COMPLEMENTAR")
        maintain = sum(1 for r in consolidated.get("rules", []) if r.get("action") == "MANTER")

        print(f"  Regras no inventario: {G}{total_rules}{R}")
        print(f"    {G}Novas:{R} {new_rules}  {Y}Complementar:{R} {complement}  {D}Manter:{R} {maintain}")

        section("ADMIN PANEL")
        from src.html_admin import generate_admin_html

        safe_name = scope_value.upper().replace(" ", "_")
        admin_path = os.path.join(OUTPUT_DIR, f"{safe_name}_admin.html")
        generate_admin_html(consolidated, admin_path, cfg.EMPRESA_NAME, next_rule_seq=_next_free_rule_sequence(conn))

        import webbrowser
        webbrowser.open(f"file://{os.path.abspath(admin_path)}")
        print(f"  {G}Admin Panel gerado:{R} {admin_path}")
        print(f"  {CY}O navegador foi aberto com o Admin Panel.{R}")

        return admin_path

    except Exception as e:
        fail(str(e))
        warn("Verifique:")
        info("  - SQL Server esta rodando?")
        info("  - ODBC Driver 17 instalado?")
        info("  - Credenciais corretas?")
        return None
    finally:
        if own_conn:
            conn_ctx.__exit__(None, None, None)


def run_department_validation_only():
    if not cfg.EMPRESA_NAME:
        warn("Nome da empresa nao definido. Configure em Parametrizacao -> Nome da empresa.")
        return

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    section("CONEXAO")
    spin("Conectando ao banco MSSQL...", 0.6)
    try:
        with get_connection() as conn:
            ok("Conectado com sucesso!")

            section("DISCOVERY")
            spin("Descobrindo estrutura das tabelas...", 1.0)
            schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
            ok()
            print_schema_summary(schema)

            section("RELATORIO POR DEPARTAMENTO")
            mapper = UserMapper(schema, conn)
            users = mapper.list_non_blocked_users()
            if not users:
                warn("Nenhum usuario nao bloqueado encontrado.")
                return

            all_reports = []
            for user_info in users:
                login = user_info["login"]
                report = mapper.build_full_report(login)
                if report is not None:
                    all_reports.append(report)

            if not all_reports:
                warn("Nenhum relatorio gerado. Abortando.")
                return

            all_reports = _filter_ignored_group_users(all_reports)

            filtered_reports = [rep for rep in all_reports if len(rep.get("routines_summary", [])) > 0]
            if not filtered_reports:
                warn("Nenhum usuario com rotinas. Abortando.")
                return

            filtered_reports = apply_department_canonicalization(filtered_reports)
            output_dir = os.path.join(OUTPUT_DIR, "departamentos")
            generated_paths = generate_department_validation_reports(filtered_reports, output_dir, cfg.EMPRESA_NAME)
            success(f"Relatorios por departamento gerados em: {C['bold']}{output_dir}{C['reset']}")
            info(f"Arquivos gerados: {len(generated_paths)}")

    except Exception as e:
        fail(str(e))


# ══════════════════════════════════════════════
# WIZARD — Gerar SQL Organizacional
# ══════════════════════════════════════════════

def wizard_org_sql():
    B = C["bold"]; D = C["dim"]; R = C["reset"]; G = C["green"]

    wizard_box("WIZARD — Gerar SQL Organizacional", "Carrega JSON ajustado e gera script INSERTs SYS_RULES")

    json_path = os.path.join(OUTPUT_DIR, f"clusters_{cfg.EMPRESA_NAME}.json")

    # ETAPA 1 — Confirmar arquivo
    while True:
        wizard_box("WIZARD — Gerar SQL Organizacional")
        wizard_step(1, 2, "Confirmar arquivo de conjuntos")
        info(f"Arquivo esperado: {D}{json_path}{R}")
        if not os.path.exists(json_path):
            warn(f"Arquivo nao encontrado: {json_path}")
            info("Execute a opcao 2 (Analise Organizacional) primeiro.")
            return
        print()
        val = input(f"  {B}Confirmar arquivo?{R} (S/N) [S | X = cancelar]: ").strip().upper()
        if val == "X":
            info("Wizard cancelado.")
            return
        if val == "N":
            info("Operacao cancelada.")
            return
        break

    # ETAPA 2 — Executar
    wizard_box("WIZARD — Gerar SQL Organizacional")
    wizard_step(2, 2, "Executando...")
    run_generate_org_sql()


def wizard_ferramentas():
    B = C["bold"]; D = C["dim"]; W = C["white"]; RD = C["red"]; R = C["reset"]
    while True:
        cls()
        print(BANNER)
        from src.database import is_offline
        if is_offline():
            show_offline_banner()
        L = C["cyan"]; CY = C["cyan"]
        BOX = 52
        def row(text):
            import re
            v = re.sub(r"\033\[[0-9;]*m", "", text)
            pad = BOX - len(v) + 1
            return f"  {text}{' ' * pad}{L}║{R}"
        print(f"  {L}╔{'═' * BOX}╗{R}")
        print(row(f"{L}║{R}  {B}FERRAMENTAS{R}"))
        print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
        print(row(f"{L}║{R}  {B}1{R} │ {W}Exportar dados (SQL){R}"))
        print(row(f"{L}║{R}    │ {D}Gerar query para extracao offline{R}"))
        print(row(f"{L}║{R}  {B}2{R} │ {W}Importar dados (JSON){R}"))
        print(row(f"{L}║{R}    │ {D}Carregar export.json p/ modo offline{R}"))
        print(row(f"{L}║{R}  {B}3{R} │ {W}Limpar tabelas de privilegios{R}"))
        print(row(f"{L}║{R}    │ {D}Script DELETE p/ SYS_RULES e relacionadas{R}"))
        print(row(f"{L}║{R}  {B}4{R} │ {W}Analisar telemetria{R}"))
        print(row(f"{L}║{R}    │ {D}Confrontar uso real x acessos exportados{R}"))
        print(row(f"{L}║{R}  {B}5{R} │ {W}SQL das regras ajustadas (JSON){R}"))
        print(row(f"{L}║{R}    │ {D}regras_ajustadas.json do Admin Panel{R}"))
        print(row(f"{L}║{R}  {B}0{R} │ {RD}Voltar{R}"))
        print(f"  {L}╚{'═' * BOX}╝{R}")
        print()
        sub = input(f"  {B}Opcao:{R} ").strip()
        cls()
        if sub == "0":
            break
        elif sub == "1":
            wizard_export()
        elif sub == "2":
            wizard_import()
        elif sub == "3":
            wizard_clean()
        elif sub == "4":
            run_telemetry_analysis()
        elif sub == "5":
            run_delta_sql_from_adjusted_json()
            wait_enter()
        else:
            print(f"\n  {C['red']}Opcao invalida!{C['reset']}\n")


def menu_camadas_org():
    B = C["bold"]; D = C["dim"]; W = C["white"]; RD = C["red"]; R = C["reset"]
    while True:
        cls()
        print(BANNER)
        from src.database import is_offline
        if is_offline():
            show_offline_banner()
        L = C["cyan"]
        BOX = 52
        def row(text):
            import re
            v = re.sub(r"\033\[[0-9;]*m", "", text)
            pad = BOX - len(v) + 1
            return f"  {text}{' ' * pad}{L}║{R}"
        print(f"  {L}╔{'═' * BOX}╗{R}")
        print(row(f"{L}║{R}  {B}CAMADAS ORGANIZACIONAIS{R}"))
        print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
        print(row(f"{L}║{R}  {B}1{R} │ {W}Analisar camadas (Tiers 1-4){R}"))
        print(row(f"{L}║{R}    │ {D}Wizard: mapeia TODOS → Dashboard 4 tiers{R}"))
        print(row(f"{L}║{R}  {B}2{R} │ {W}Gerar SQL organizacional{R}"))
        print(row(f"{L}║{R}    │ {D}Wizard: JSON ajustado → Script SYS_RULES{R}"))
        print(row(f"{L}║{R}  {B}3{R} │ {W}Wizard Organizacional{R}"))
        print(row(f"{L}║{R}    │ {D}Configurar modo por camada (passo a passo){R}"))
        print(row(f"{L}║{R}  {B}0{R} │ {RD}Voltar{R}"))
        print(f"  {L}╚{'═' * BOX}╝{R}")
        print()
        sub = input(f"  {B}Opcao:{R} ").strip()
        cls()
        if sub == "0":
            break
        elif sub == "1":
            wizard_org_analysis()
        elif sub == "2":
            wizard_org_sql()
        elif sub == "3":
            wizard_organizacional()
        else:
            print(f"\n  {C['red']}Opcao invalida!{C['reset']}\n")


def menu():
    cls()
    print(BANNER)
    from src.database import is_offline
    if is_offline():
        show_offline_banner()
    L = C["cyan"]; R = C["reset"]; B = C["bold"]; D = C["dim"]; W = C["white"]; RD = C["red"]; G = C["green"]
    BOX = 52

    def row(text):
        import re
        v = re.sub(r"\033\[[0-9;]*m", "", text)
        pad = BOX - len(v) + 1
        return f"  {text}{' ' * pad}{L}║{R}"

    is_org = (cfg.PRIVILEGE_MODE == "organizational_layer")

    print(f"  {L}╔{'═' * BOX}╗{R}")
    print(row(f"{L}║{R}  {B}1{R} │ {W}Mapear acessos de usuarios (Wizard){R}"))
    print(row(f"{L}║{R}    │ {D}Relatorio JSON + SQL + Dashboard{R}"))

    print(row(f"{L}║{R}  {B}2{R} │ {W}Ferramentas{R}"))
    print(row(f"{L}║{R}    │ {D}Exportar, importar e limpar tabelas{R}"))

    if is_org:
        print(row(f"{L}║{R}  {B}3{R} │ {W}Camadas organizacionais{R}"))
        print(row(f"{L}║{R}    │ {D}Analisar, gerar SQL e configurar modo{R}"))
        print(row(f"{L}║{R}  {B}6{R} │ {W}Relatorio por departamento{R}"))
        print(row(f"{L}║{R}    │ {D}HTML por usuario pronto para PDF{R}"))

    print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
    print(row(f"{L}║{R}  {B}4{R} │ {W}Parametrizacao{R}"))
    print(row(f"{L}║{R}    │ {D}Configurar banco, LLM e preferencias{R}"))

    print(row(f"{L}║{R}  {B}5{R} │ {W}Validacao API (Protheus){R}"))
    print(row(f"{L}║{R}    │ {D}Saneamento e validacao cruzada via API{R}"))

    if is_org:
        print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
        print(row(f"{L}║{R}  {D}  Modo: {G}CAMADA ORGANIZACIONAL{R}"))
        print(row(f"{L}║{R}    │ Empresa: {G}{cfg.EMPRESA_NAME}{R}  |  LLM: {G}{'ON' if cfg.LLM_API_KEY else 'OFF'}{R}"))

    print(row(f"{L}║{R}  {B}0{R} │ {RD}Sair{R}"))
    print(f"  {L}╚{'═' * BOX}╝{R}")
    print()
    return input(f"  {B}Opcao:{R} ").strip()


def _build_telemetry_reports(mapper, conn, login=None, metrics_path=None, progress=None):
    from src.telemetry_analyzer import build_reports_from_telemetry, load_prometheus_metrics
    from src.tier3 import load_existing_rules

    resolved_path = metrics_path or _default_telemetry_metrics_path()
    if not os.path.exists(resolved_path):
        raise FileNotFoundError(f"Arquivo de telemetria nao encontrado: {resolved_path}")

    metrics = load_prometheus_metrics(resolved_path)
    existing_rules = load_existing_rules(conn)
    logins = [login] if login else None
    reports, summary = build_reports_from_telemetry(
        metrics, mapper, existing_rules=existing_rules, logins=logins, progress=progress
    )
    return reports, summary, resolved_path, metrics.get("routine_users", {})


def _print_telemetry_summary(summary, metrics_path):
    print(f"  {C['yellow']}[TELEMETRIA]{C['reset']} Fonte: {C['bold']}{metrics_path}{C['reset']} | Corte minimo: {summary.get('min_calls', 1)} chamada(s)")
    info(f"Usuarios com uso registrado: {summary.get('users_with_usage', 0)} | Sem uso (ignorados): {summary.get('users_skipped_no_usage', 0)}")
    if summary.get("unknown_logins"):
        warn(f"Logins da telemetria nao encontrados no banco (ignorados): {', '.join(summary['unknown_logins'])}")


def _extract_report_routines_for_tiers(reports, report_routine_codes=None):
    """Remove rotinas de relatorio dos reports antes dos Tiers.

    report_routine_codes (opcional) e a autoridade de relatorios para reports
    sem menus (telemetria); quando ausente, usa os menus de cada report.
    """
    filtered_reports, removed_total = extract_report_routines(reports, report_routine_codes=report_routine_codes)
    if removed_total:
        if report_routine_codes is not None:
            domain_disp = ""
            print(f"  {C['yellow']}[RELATORIOS]{C['reset']} {removed_total} rotina(s) de relatorio extraida(s) dos Tiers (catalogo de menus: {len(report_routine_codes)} relatorios){domain_disp}")
        else:
            domains = {}
            for report in reports:
                for item in collect_report_routines(report):
                    domains.setdefault(item["domain"], set()).add(item["routine"])
            domain_disp = ", ".join(f"{domain}={len(routines)}" for domain, routines in sorted(domains.items()))
            print(f"  {C['yellow']}[RELATORIOS]{C['reset']} {removed_total} rotina(s) de relatorio extraida(s) dos Tiers (REL_<modulo>: {domain_disp})")
    return filtered_reports, removed_total


def _map_all_menu_reports(mapper, conn, progress=None):
    """Mapeia os menus de todos os usuarios nao bloqueados (fonte autoritativa de relatorios)."""
    users = mapper.list_non_blocked_users()
    reports = []
    total = len(users)
    for i, user_info in enumerate(users, 1):
        login = user_info["login"]
        if progress:
            progress(i, total, login)
        try:
            report = mapper.build_full_report(login)
        except Exception:
            report = None
        if report is None:
            continue
        report["_conn"] = conn
        reports.append(report)
    return reports


def _menu_report_codes(menu_reports):
    """Conjunto de rotinas de relatorio derivado EXCLUSIVAMENTE dos menus."""
    codes = set()
    for report in menu_reports:
        for item in collect_report_routines(report):
            codes.add(item["routine"])
    return codes


def run_mapping(login, telemetry_source=False, metrics_path=None):
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    section("CONEXAO")
    spin("Conectando ao banco MSSQL...", 0.6)
    try:
        with get_connection() as conn:
            ok("Conectado com sucesso!")

            section("DISCOVERY")
            spin("Descobrindo estrutura das tabelas...", 1.0)
            schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
            ok()
            print_schema_summary(schema)

            section("MAPEAMENTO")
            info(f"Usuario: {C['bold']}{login}{C['reset']}")
            mapper = UserMapper(schema, conn)

            report_for_sql = None
            if telemetry_source:
                reports, telemetry_summary, resolved_path, _ = _build_telemetry_reports(mapper, conn, login=login, metrics_path=metrics_path)
                _print_telemetry_summary(telemetry_summary, resolved_path)
                if not reports:
                    print()
                    error("Usuario sem uso registrado na telemetria. Nenhum mapeamento gerado.")
                    return None, None, login
                report = reports[0]
                report["_conn"] = conn
                menu_reports = _map_all_menu_reports(mapper, conn)
                report_codes = _menu_report_codes(menu_reports)
                filtered_reports, removed_reports = _extract_report_routines_for_tiers(reports, report_routine_codes=report_codes)
                if removed_reports:
                    report_for_sql = filtered_reports[0]
                    report_for_sql["_conn"] = conn
                    _generate_report_privileges(menu_reports, schema, conn)
            else:
                report = mapper.build_full_report(login)

            if report is None:
                print()
                error("Falha ao mapear usuario. Verifique o login e a conexao.")
                return None, None, login

            report["_conn"] = conn

            section("SALVANDO")
            spin("Gerando relatorio JSON...", 0.4)
            json_path = save_report_json(report, login)
            ok()
            success(f"Relatorio salvo em: {C['bold']}{json_path}{C['reset']}")

            if report_for_sql is not None:
                return report_for_sql, schema, login
            return report, schema, login

    except Exception as e:
        fail(str(e))
        warn("Verifique:")
        info("  - SQL Server esta rodando?")
        info("  - ODBC Driver 17 instalado?")
        info("  - Credenciais corretas?")
        return None, None, login


def run_generate_privileges(report, schema, login, rule_name=None):
    if report is None:
        warn("Sem dados de mapeamento. Execute a opcao 1 primeiro.")
        return

    if not report.get("routines_summary"):
        warn("Usuario sem rotinas transacionais (somente relatorios): SQL individual dispensado.")
        info("Rotinas de relatorio sao consolidadas em regras REL_<modulo>.")
        return

    section("PRIVILEGIOS")
    info("Gerando script SQL...")
    if rule_name is None:
        default_rule = f"ACESSOS_{login.upper()[:8]}"
        rule_name = input(f"  {C['bold']}Nome do grupo de regras [{C['dim']}{default_rule}{C['reset']}]:{C['reset']} ").strip()
        if not rule_name:
            rule_name = default_rule

    if report.get("_telemetry_source"):
        info("Fonte telemetria: rotinas ja restringidas ao uso real (filtro adicional dispensado).")
        report_for_sql = report
    else:
        filtered_reports = _apply_telemetry_filter_for_rules([report])
        report_for_sql = filtered_reports[0] if filtered_reports else report

    generator = PrivilegeGenerator(report_for_sql, schema)
    sql = generator.generate_sql(rule_name)
    sql_path = generator.save_sql(sql, f"{login}_privileges.sql")

    ok()
    success(f"Script SQL salvo em: {C['bold']}{sql_path}{C['reset']}")
    info(f"Script de desfazer: {rollback_path_for(sql_path)}")

    routines_count = len(report_for_sql.get("routines_summary", []))
    routines_with_priv = sum(1 for r in report_for_sql.get("routines_summary", []) if r.get("has_explicit_privilege"))

    print()
    print(f"  {C['cyan']}{'─' * 45}{C['reset']}")
    print(f"  Rotinas no script .............. {routines_count}")
    print(f"  Com privilegio explicito ....... {C['green']}{routines_with_priv}{C['reset']}")
    print(f"  Sem privilegio (revisar) ....... {C['yellow']}{routines_count - routines_with_priv}{C['reset']}")
    print(f"  {C['cyan']}{'─' * 45}{C['reset']}")


def run_dashboard(login):
    json_path = os.path.join(OUTPUT_DIR, f"{login}_access.json")
    if not os.path.exists(json_path):
        warn(f"Arquivo JSON nao encontrado: {json_path}. Execute a opcao 1 ou 3 primeiro.")
        return

    section("DASHBOARD")
    spin("Gerando dashboard HTML...", 0.6)
    html_path = generate_html(json_path)
    ok()
    success(f"Dashboard salvo em: {C['bold']}{html_path}{C['reset']}")
    info(f"Abra o arquivo no navegador para visualizar.")


def run_generate_canonical_menus(reports, schema, filename="canonical_menus.sql", link_mode="replace", conn=None):
    if not reports:
        warn("Sem dados de mapeamento para gerar menus canonicos.")
        return

    if conn is None:
        # O gerador le o numero de cada modulo e os menus atuais dos usuarios no banco.
        try:
            with get_connection() as own_conn:
                return run_generate_canonical_menus(reports, schema, filename, link_mode, conn=own_conn)
        except Exception as exc:
            report_failure("Nao foi possivel conectar para gerar os menus canonicos", exc,
                           "modulos sem numero conhecido ficarao fora do script")

    section("MENUS")
    info("Gerando script SQL de menus canonicos...")
    generator = CanonicalMenuGenerator(reports, schema, conn=conn)
    sql = generator.generate_sql(link_mode=link_mode)
    sql_path = generator.save_sql(sql, filename)
    ok()
    success(f"Script de menus salvo em: {C['bold']}{sql_path}{C['reset']}")
    info(f"Script de desfazer: {rollback_path_for(sql_path)}")
    if generator.skipped_modules:
        warn(f"Modulos ignorados (numero desconhecido): {', '.join(generator.skipped_modules)}")
    warn("Antes de usar em producao, abra o menu gerado no Protheus (Configurador) numa base de teste.")


def _generate_report_privileges(all_reports, schema, conn):
    all_reports = _filter_ignored_group_users(all_reports)
    generator = ReportPrivilegeGenerator(all_reports, schema, conn=conn)
    catalog = generator.build_catalog()
    if not catalog:
        warn("Nenhum relatorio identificado nos menus dos usuarios.")
        return None

    sql = generator.generate_sql()
    sql_path = generator.save_sql(sql)
    routines_count = sum(len(data.get("routines", {})) for data in catalog.values())
    links_count = sum(len(data.get("user_ids", [])) for data in catalog.values())

    ok()
    success(f"Script de privilegios de relatorios salvo em: {C['bold']}{sql_path}{C['reset']}")
    info(f"Script de desfazer: {rollback_path_for(sql_path)}")
    print()
    print(f"  {C['cyan']}{'─' * 45}{C['reset']}")
    print(f"  Modulos/dominios ............... {C['green']}{len(catalog)}{C['reset']}")
    print(f"  Relatorios no script ........... {routines_count}")
    print(f"  Vinculos usuario/regra ......... {links_count}")
    print(f"  {C['cyan']}{'─' * 45}{C['reset']}")
    return sql_path


def run_report_privileges():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    section("CONEXAO")
    spin("Conectando ao banco MSSQL...", 0.6)
    try:
        with get_connection() as conn:
            ok("Conectado com sucesso!")

            section("DISCOVERY")
            spin("Descobrindo estrutura das tabelas...", 1.0)
            schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
            ok()
            print_schema_summary(schema)

            section("RELATORIOS")
            mapper = UserMapper(schema, conn)
            users = mapper.list_non_blocked_users()
            if not users:
                warn("Nenhum usuario nao bloqueado encontrado.")
                return

            all_reports = []
            fail_count = 0
            total = len(users)
            print(f"\n  {C['cyan']}{chr(0x250C)}{'─' * 45}{chr(0x2510)}{C['reset']}")
            for index, user_info in enumerate(users, 1):
                login = user_info["login"]
                login_display = login if login else f"ID_{user_info['id']}"
                print(f"\r  {C['cyan']}[{index}/{total}]{C['reset']} \033[1m{login_display}\033[0m", end="", flush=True)
                try:
                    report = mapper.build_full_report(login)
                    if report is None:
                        fail_count += 1
                        continue
                    report["_conn"] = conn
                    save_report_json(report, login)
                    all_reports.append(report)
                except Exception as e:
                    error(f"Erro ao mapear {login_display}: {e}")
                    fail_count += 1
            print(f"\n  {C['cyan']}{chr(0x2514)}{'─' * 45}{chr(0x2518)}{C['reset']}")
            print(f"  Mapeados: {C['green']}{len(all_reports)}{C['reset']} | Falhas: {C['red']}{fail_count}{C['reset']}")

            if not all_reports:
                warn("Nenhum relatorio gerado. Abortando.")
                return

            _generate_report_privileges(all_reports, schema, conn)
    except Exception as e:
        fail(str(e))
        warn("Verifique:")
        info("  - SQL Server esta rodando?")
        info("  - ODBC Driver 17 instalado?")
        info("  - Credenciais corretas?")


def run_batch(choice=None, gen_priv=False, rule_name="", gen_dash=False, gen_menu=False, menu_link_mode="replace", gen_report_priv=False, telemetry_source=False, metrics_path=None):
    if choice is not None:
        gen_priv = (choice == "2")
        gen_dash = (choice == "3")
        rule_name = ""

    if cfg.PRIVILEGE_MODE == "organizational_layer" and gen_priv:
        warn("Modo organizacional ativo: redirecionando para geracao SQL por camadas.")
        run_batch_organizational("2", gen_report_priv=gen_report_priv, telemetry_source=telemetry_source, metrics_path=metrics_path)
        return

    if telemetry_source and gen_menu:
        warn("Menus canonicos exigem mapeamento por menu: desabilitados para fonte telemetria.")
        gen_menu = False

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    section("CONEXAO")
    spin("Conectando ao banco MSSQL...", 0.6)
    try:
        with get_connection() as conn:
            ok("Conectado com sucesso!")

            section("DISCOVERY")
            spin("Descobrindo estrutura das tabelas...", 1.0)
            schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
            ok()
            print_schema_summary(schema)

            section("BATCH")
            mapper = UserMapper(schema, conn)
            users = mapper.list_non_blocked_users()

            if not users:
                warn("Nenhum usuario nao bloqueado encontrado.")
                return

            telemetry_reports = None
            if telemetry_source:
                def _progress(index, total, login):
                    if index == 1 or index == total or index % 25 == 0:
                        info(f"Analisando telemetria {index}/{total}: {login}")

                telemetry_reports, telemetry_summary, resolved_path, _ = _build_telemetry_reports(mapper, conn, metrics_path=metrics_path, progress=_progress)
                _print_telemetry_summary(telemetry_summary, resolved_path)
                if not telemetry_reports:
                    warn("Nenhum usuario com uso registrado na telemetria. Abortando.")
                    return

                for report in telemetry_reports:
                    report["_conn"] = conn

            telemetry_filtered_by_user = {}
            telemetry_removed_reports = 0
            menu_reports = None
            if telemetry_source and gen_priv:
                menu_reports = _map_all_menu_reports(mapper, conn)
                report_codes = _menu_report_codes(menu_reports)
                filtered_reports, telemetry_removed_reports = _extract_report_routines_for_tiers(telemetry_reports, report_routine_codes=report_codes)
                telemetry_filtered_by_user = {rep["user"]: rep for rep in filtered_reports}

            success_count = 0
            fail_count = 0
            total = len(users)
            all_reports = []
            telemetry_metrics = None
            if not telemetry_source and gen_priv and os.path.exists(_default_telemetry_metrics_path()):
                from src.telemetry_analyzer import load_prometheus_metrics
                telemetry_metrics = load_prometheus_metrics(_default_telemetry_metrics_path())

            print(f"\n  {C['cyan']}{chr(0x250C)}{'─' * 45}{chr(0x2510)}{C['reset']}")

            if telemetry_source:
                for i, report in enumerate(telemetry_reports, 1):
                    login = report["user"]
                    print(f"\n  {C['cyan']}[{i}/{len(telemetry_reports)}]{C['reset']} \033[1m{login}\033[0m")
                    try:
                        json_path = save_report_json(report, login)
                        info(f"  JSON salvo: {json_path}")
                        all_reports.append(report)

                        if gen_priv:
                            report_for_sql = telemetry_filtered_by_user.get(login, report)
                            if not report_for_sql.get("routines_summary"):
                                warn("  Somente rotinas de relatorio: SQL individual dispensado (consolidado em REL_<modulo>).")
                            else:
                                default_rule = rule_name if rule_name else f"ACESSOS_{login.upper()[:8]}"
                                generator = PrivilegeGenerator(report_for_sql, schema)
                                sql = generator.generate_sql(default_rule)
                                sql_path = generator.save_sql(sql, f"{login}_privileges.sql")
                                info(f"  Script SQL: {sql_path}")
                                info(f"  Desfazer:   {rollback_path_for(sql_path)}")

                        if gen_dash:
                            html_path = generate_html(json_path)
                            per_user_html = os.path.join(OUTPUT_DIR, f"{login}_dashboard.html")
                            if os.path.exists(html_path):
                                os.replace(html_path, per_user_html)
                            info(f"  Dashboard: {per_user_html}")

                        success_count += 1
                    except Exception as e:
                        error(f"Erro: {e}")
                        fail_count += 1
            else:
                for i, user in enumerate(users, 1):
                    login = user["login"]
                    login_display = login if login else f"ID_{user['id']}"
                    print(f"\n  {C['cyan']}[{i}/{total}]{C['reset']} \033[1m{login_display}\033[0m")

                    try:
                        report = mapper.build_full_report(login)
                        if report is None:
                            error(f"Falha ao mapear usuario")
                            fail_count += 1
                            continue

                        report["_conn"] = conn

                        json_path = save_report_json(report, login)
                        info(f"  JSON salvo: {json_path}")
                        all_reports.append(report)

                        if gen_priv:
                            default_rule = rule_name if rule_name else f"ACESSOS_{login.upper()[:8]}"
                            filtered_reports = _apply_telemetry_filter_for_rules([report], metrics=telemetry_metrics)
                            report_for_sql = filtered_reports[0] if filtered_reports else report
                            generator = PrivilegeGenerator(report_for_sql, schema)
                            sql = generator.generate_sql(default_rule)
                            sql_path = generator.save_sql(sql, f"{login}_privileges.sql")
                            info(f"  Script SQL: {sql_path}")
                            info(f"  Desfazer:   {rollback_path_for(sql_path)}")

                        if gen_dash:
                            html_path = generate_html(json_path)
                            per_user_html = os.path.join(OUTPUT_DIR, f"{login}_dashboard.html")
                            if os.path.exists(html_path):
                                os.replace(html_path, per_user_html)
                            info(f"  Dashboard: {per_user_html}")

                        success_count += 1

                    except Exception as e:
                        error(f"Erro: {e}")
                        fail_count += 1

            print(f"\n  {C['cyan']}{chr(0x2514)}{'─' * 45}{chr(0x2518)}{C['reset']}")
            print()
            summary_ok = f"{C['green']}Sucesso: {success_count}{C['reset']}"
            summary_fail = f"{C['red']}Falhas: {fail_count}{C['reset']}"
            print(f"  Processados: {total} | {summary_ok} | {summary_fail}")

            if gen_menu and all_reports:
                run_generate_canonical_menus(
                    all_reports,
                    schema,
                    filename="canonical_menus.sql",
                    link_mode=menu_link_mode,
                    conn=conn,
                )

            if gen_report_priv and all_reports and not telemetry_source:
                section("RELATORIOS")
                _generate_report_privileges(all_reports, schema, conn)
            elif telemetry_source and gen_priv and telemetry_removed_reports:
                section("RELATORIOS")
                info("Rotinas de relatorio extraidas dos SQLs individuais: consolidando em REL_<modulo> (menus).")
                _generate_report_privileges(menu_reports, schema, conn)

    except Exception as e:
        fail(str(e))
        warn("Verifique:")
        info("  - SQL Server esta rodando?")
        info("  - ODBC Driver 17 instalado?")
        info("  - Credenciais corretas?")


def menu_parametrizacao():
    while True:
        cls()
        print(BANNER)
        L = C["cyan"]; R = C["reset"]; B = C["bold"]; D = C["dim"]; W = C["white"]; G = C["green"]; Y = C["yellow"]; RD = C["red"]
        BOX = 62

        def row(text):
            import re
            v = re.sub(r"\033\[[0-9;]*m", "", text)
            pad = BOX - len(v) + 1
            return f"  {text}{' ' * pad}{L}║{R}"

        def show_help(desc, exemplo):
            print(f"  {D}{desc}{R}")
            print(f"  {D}Ex: {exemplo}{R}")
            print()

        server_disp = DB_CONFIG["server"][:28]
        db_disp = DB_CONFIG["database"][:28]
        user_disp = DB_CONFIG["username"][:28]
        pass_disp = "****"
        driver_disp = DB_CONFIG["driver"][:28]
        mode_disp = "POR USUARIO" if cfg.PRIVILEGE_MODE == "per_user" else "POR CAMADA ORGANIZACIONAL"
        empresa_disp = cfg.EMPRESA_NAME[:28] if cfg.EMPRESA_NAME else "(nao definido)"
        llm_key_disp = "****" if cfg.LLM_API_KEY else "(nao definido)"
        llm_model_disp = cfg.LLM_MODEL[:28] if cfg.LLM_MODEL else "(nao definido)"
        llm_url_disp = cfg.LLM_BASE_URL[:28] if cfg.LLM_BASE_URL else "(nao definido)"
        min_dept_disp = "2 usuarios" if cfg.IGNORE_SINGLE_USER_DEPARTMENTS else "1 usuario"
        threshold_disp = str(cfg.CLUSTER_SIMILARITY_THRESHOLD)
        min_cluster_disp = str(cfg.MIN_CLUSTER_SIZE)
        ignored_groups_disp = ", ".join(str(g).strip() for g in cfg.IGNORED_USER_GROUP_IDS if str(g).strip()) or "(nenhum)"
        majority_dept_disp = f"{int(round(cfg.TIER3_MAJORITY_DEPT_RATIO * 100))}%"

        from src.config import API_CONFIG
        api_enabled_disp = "SIM" if API_CONFIG.get("enabled") else "NAO"
        api_url_disp = API_CONFIG["base_url"][:28] if API_CONFIG["base_url"] else "(nao definido)"
        api_user_disp = API_CONFIG.get("api_username", "")[:28] if API_CONFIG.get("api_username") else "(nao definido)"
        api_pass_disp = "****" if API_CONFIG.get("api_password") else "(nao definido)"
        api_token_disp = "****" if API_CONFIG.get("bearer_token") else "(nao definido)"
        api_tenant_disp = API_CONFIG.get("tenant_id", "")[:28] if API_CONFIG.get("tenant_id") else "(nao definido)"
        api_erp_db_disp = API_CONFIG.get("erp_database", "")[:28] if API_CONFIG.get("erp_database") else "(nao definido)"
        api_module_disp = API_CONFIG.get("erp_module", "")[:28] if API_CONFIG.get("erp_module") else "(nao definido)"
        api_ssl_disp = "SIM" if API_CONFIG.get("verify_ssl") else "NAO"
        api_timeout_disp = str(API_CONFIG.get("timeout", 30))
        log_enabled_disp = "SIM" if cfg.FILE_LOGGING_ENABLED else "NAO"
        log_dir_disp = cfg.LOG_DIR[:28] if cfg.LOG_DIR else "(nao definido)"
        negation_disp = "SIM" if cfg.LINK_NEGATION_GROUP else "NAO"

        print(f"  {L}╔{'═' * BOX}╗{R}")
        print(row(f"{L}║{R}  {B}PARAMETRIZACAO{R}"))
        print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
        print(row(f"{L}║{R}  {B}1{R} │ {W}Servidor ..........{R} [{D}{server_disp}{R}]"))
        print(row(f"{L}║{R}  {B}2{R} │ {W}Banco de dados ....{R} [{D}{db_disp}{R}]"))
        print(row(f"{L}║{R}  {B}3{R} │ {W}Usuario ...........{R} [{D}{user_disp}{R}]"))
        print(row(f"{L}║{R}  {B}4{R} │ {W}Senha .............{R} [{D}{pass_disp}{R}]"))
        print(row(f"{L}║{R}  {B}5{R} │ {W}Driver ODBC .......{R} [{D}{driver_disp}{R}]"))
        if cfg.PRIVILEGE_MODE == "organizational_layer":
            print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
            print(row(f"{L}║{R}  {B}5{{N}}{R} │ {W}Nome da empresa ...{R} [{D}{empresa_disp}{R}]"))
            print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
            print(row(f"{L}║{R}  {B}5{{A}}{R} │ {W}LLM API Key .......{R} [{D}{llm_key_disp}{R}]"))
            print(row(f"{L}║{R}  {B}5{{B}}{R} │ {W}LLM Model .........{R} [{D}{llm_model_disp}{R}]"))
            print(row(f"{L}║{R}  {B}5{{C}}{R} │ {W}LLM Base URL ......{R} [{D}{llm_url_disp}{R}]"))
            print(row(f"{L}║{R}  {B}5{{D}}{R} │ {W}Min. depto .......{R} [{D}{min_dept_disp}{R}]"))
            print(row(f"{L}║{R}  {B}5{{E}}{R} │ {W}Threshold Jaccard {R} [{D}{threshold_disp}{R}]"))
            print(row(f"{L}║{R}  {B}5{{F}}{R} │ {W}Tam. conjunto ....{R} [{D}{min_cluster_disp}{R}]"))
            print(row(f"{L}║{R}  {B}5{{G}}{R} │ {W}Ignorar grupos ...{R} [{D}{ignored_groups_disp}{R}]"))
            print(row(f"{L}║{R}  {B}5{{H}}{R} │ {W}% depto dominante{R} [{D}{majority_dept_disp}{R}]"))
        print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
        print(row(f"{L}║{R}  {B}6{R} │ {W}Modo de privilegio{R} [{G}{mode_disp}{R}]"))
        print(row(f"{L}║{R}  {B}N{R} │ {W}Grupo negacao * ..{R} [{D}{negation_disp}{R}]"))
        print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
        print(row(f"{L}║{R}  {B}7{R} │ {W}Testar conexao{R}"))
        print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
        print(row(f"{L}║{R}  {B}--- API Protheus ---{R}"))
        print(row(f"{L}║{R}  {B}L{R} │ {W}API ativa .........{R} [{D}{api_enabled_disp}{R}]"))
        print(row(f"{L}║{R}  {B}A{R} │ {W}Base URL ..........{R} [{D}{api_url_disp}{R}]"))
        print(row(f"{L}║{R}  {B}B{R} │ {W}Usuario API .......{R} [{D}{api_user_disp}{R}]"))
        print(row(f"{L}║{R}  {B}C{R} │ {W}Senha API .........{R} [{D}{api_pass_disp}{R}]"))
        print(row(f"{L}║{R}  {B}G{R} │ {W}Bearer Token ......{R} [{D}{api_token_disp}{R}]"))
        print(row(f"{L}║{R}  {B}E{R} │ {W}Tenant ID .........{R} [{D}{api_tenant_disp}{R}]"))
        print(row(f"{L}║{R}  {B}H{R} │ {W}ERP Database ......{R} [{D}{api_erp_db_disp}{R}]"))
        print(row(f"{L}║{R}  {B}I{R} │ {W}ERP Modulo ........{R} [{D}{api_module_disp}{R}]"))
        print(row(f"{L}║{R}  {B}J{R} │ {W}Verify SSL ........{R} [{D}{api_ssl_disp}{R}]"))
        print(row(f"{L}║{R}  {B}K{R} │ {W}Timeout API .......{R} [{D}{api_timeout_disp}s{R}]"))
        print(row(f"{L}║{R}  {B}T{R} │ {W}Testar API + Login{R}"))
        print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
        print(row(f"{L}║{R}  {B}--- Logs ---{R}"))
        print(row(f"{L}║{R}  {B}M{R} │ {W}Log arquivo .......{R} [{D}{log_enabled_disp}{R}]"))
        print(row(f"{L}║{R}  {B}O{R} │ {W}Diretorio logs ....{R} [{D}{log_dir_disp}{R}]"))
        print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
        print(row(f"{L}║{R}  {B}8{R} │ {W}Salvar configuracoes{R}"))
        print(row(f"{L}║{R}  {B}0{R} │ {RD}Voltar{R}"))
        print(f"  {L}╚{'═' * BOX}╝{R}")
        print()

        try:
            sub = input(f"  {B}Opcao:{R} ").strip()
        except (EOFError, KeyboardInterrupt):
            break

        cls()

        if sub == "0":
            break

        elif sub == "1":
            show_help("Endereco (host) do SQL Server onde esta a base Protheus.", "localhost ou 192.168.0.10\\SQLEXPRESS")
            val = input(f"  Servidor [{DB_CONFIG['server']}]: ").strip()
            if val:
                DB_CONFIG["server"] = val
                success(f"Servidor alterado para: {val}")

        elif sub == "2":
            show_help("Nome do banco SQL Server (base Protheus).", "TOTVS_2510")
            val = input(f"  Banco de dados [{DB_CONFIG['database']}]: ").strip()
            if val:
                DB_CONFIG["database"] = val
                success(f"Banco alterado para: {val}")

        elif sub == "3":
            show_help("Usuario de login no SQL Server.", "TOTVS12")
            val = input(f"  Usuario [{DB_CONFIG['username']}]: ").strip()
            if val:
                DB_CONFIG["username"] = val
                success(f"Usuario alterado para: {val}")

        elif sub == "4":
            show_help("Senha do usuario do SQL Server.", "********")
            val = input(f"  Senha [****]: ").strip()
            if val:
                DB_CONFIG["password"] = val
                success("Senha alterada.")

        elif sub == "5":
            show_help("Driver ODBC instalado para conectar ao SQL Server.", "ODBC Driver 17 for SQL Server")
            val = input(f"  Driver ODBC [{DB_CONFIG['driver']}]: ").strip()
            if val:
                DB_CONFIG["driver"] = val
                success(f"Driver alterado para: {val}")

        elif sub == "5N":
            show_help("Nome usado no prefixo da regra geral P_<empresa> e nos arquivos gerados.", "CPQ")
            val = input(f"  Nome da empresa [{cfg.EMPRESA_NAME}]: ").strip()
            if val:
                cfg.EMPRESA_NAME = val
                success(f"Empresa alterada para: {val}")

        elif sub == "5A":
            show_help("Chave da API de IA (OpenRouter) para gerar os conjuntos funcionais do Tier 3.", "sk-or-v1-...")
            val = input(f"  LLM API Key [{cfg.LLM_API_KEY[:8] + '...' if cfg.LLM_API_KEY else '(vazio)'}]: ").strip()
            if val:
                cfg.LLM_API_KEY = val
                success("LLM API Key alterada.")

        elif sub == "5B":
            show_help("Modelo de linguagem usado na analise automatica dos conjuntos funcionais.", "deepseek/deepseek-v4-flash")
            val = input(f"  LLM Model [{cfg.LLM_MODEL}]: ").strip()
            if val:
                cfg.LLM_MODEL = val
                success(f"LLM Model alterado para: {val}")

        elif sub == "5C":
            show_help("URL base do provedor da API de IA.", "https://openrouter.ai/api/v1")
            val = input(f"  LLM Base URL [{cfg.LLM_BASE_URL}]: ").strip()
            if val:
                cfg.LLM_BASE_URL = val
                success(f"LLM Base URL alterada para: {val}")

        elif sub == "5D":
            show_help("Ignora departamentos com 1 unico usuario ao calcular as rotinas comuns do departamento (Tier 2).", "ON: depto CPD com 1 usuario nao gera regra P_CPD")
            cfg.IGNORE_SINGLE_USER_DEPARTMENTS = not cfg.IGNORE_SINGLE_USER_DEPARTMENTS
            min_users = cfg.department_min_users()
            success(f"Minimo por departamento alterado para: {min_users} usuario(s)")

        elif sub == "5E":
            show_help("Similaridade minima (0 a 1) para agrupar usuarios de departamentos diferentes em um conjunto manual.", "0.4: agrupa quem tem 40%+ de rotinas em comum")
            val = input(f"  Threshold Jaccard [{cfg.CLUSTER_SIMILARITY_THRESHOLD}]: ").strip()
            if val:
                try:
                    threshold = float(val)
                    if 0.0 <= threshold <= 1.0:
                        cfg.CLUSTER_SIMILARITY_THRESHOLD = threshold
                        import src.organizational_privileges as org_priv
                        org_priv.CLUSTER_SIMILARITY_THRESHOLD = threshold
                        success(f"Threshold Jaccard alterado para: {threshold}")
                    else:
                        error("Valor deve estar entre 0.0 e 1.0.")
                except ValueError:
                    error("Valor invalido. Use numero decimal, ex: 0.4.")

        elif sub == "5F":
            show_help("Numero minimo de usuarios para validar um conjunto.", "2: conjunto com menos de 2 usuarios e descartado")
            val = input(f"  Tamanho minimo do conjunto [{cfg.MIN_CLUSTER_SIZE}]: ").strip()
            if val:
                try:
                    min_size = int(val)
                    if min_size >= 1:
                        cfg.MIN_CLUSTER_SIZE = min_size
                        import src.organizational_privileges as org_priv
                        org_priv.MIN_CLUSTER_SIZE = min_size
                        success(f"Tamanho minimo do conjunto alterado para: {min_size}")
                    else:
                        error("Valor deve ser maior ou igual a 1.")
                except ValueError:
                    error("Valor invalido. Use numero inteiro, ex: 2.")

        elif sub == "5G":
            show_help("IDs de grupos do Protheus cujos usuarios sao removidos da analise (ex.: administradores).", "000000: ignora usuarios do grupo admin")
            current = ", ".join(str(g).strip() for g in cfg.IGNORED_USER_GROUP_IDS if str(g).strip()) or "(nenhum)"
            val = input(f"  IDs de grupos a ignorar [{current}]: ").strip()
            if val == "-":
                cfg.IGNORED_USER_GROUP_IDS = []
                success("Lista de grupos ignorados limpa. Nenhum grupo sera filtrado.")
            elif val:
                new_ids = [g.strip() for g in val.split(",") if g.strip()]
                cfg.IGNORED_USER_GROUP_IDS = new_ids
                success(f"Grupos ignorados alterados para: {', '.join(new_ids)}")

        elif sub == "5H":
            show_help("Percentual minimo de usuarios do mesmo departamento para mover um conjunto Tier 3 para o privilegio do departamento (Tier 2); a minoria recebe a rotina no Tier 4.", "90: 90%+ do mesmo depto vira regra P_<depto>")
            current_pct = int(round(cfg.TIER3_MAJORITY_DEPT_RATIO * 100))
            val = input(f"  Percentual de usuarios do depto dominante [{current_pct}%]: ").strip()
            if val:
                try:
                    pct = float(val)
                    if 1.0 <= pct <= 100.0:
                        ratio = pct / 100.0
                        cfg.TIER3_MAJORITY_DEPT_RATIO = ratio
                        import src.organizational_privileges as org_priv
                        org_priv.TIER3_MAJORITY_DEPT_RATIO = ratio
                        success(f"Percentual do depto dominante alterado para: {pct}%")
                    else:
                        error("Valor deve estar entre 1 e 100.")
                except ValueError:
                    error("Valor invalido. Use um percentual, ex: 90.")

        elif sub == "6":
            show_help("Alterna entre POR USUARIO (uma regra por usuario) e POR CAMADA ORGANIZACIONAL (Tiers 1-4).", "POR CAMADA ORGANIZACIONAL")
            if cfg.PRIVILEGE_MODE == "per_user":
                cfg.PRIVILEGE_MODE = "organizational_layer"
            else:
                cfg.PRIVILEGE_MODE = "per_user"
            mode_label = "POR USUARIO" if cfg.PRIVILEGE_MODE == "per_user" else "POR CAMADA ORGANIZACIONAL"
            success(f"Modo alterado para: {mode_label}")

        elif sub.upper() == "N":
            show_help("Vincula os usuarios mantidos ao grupo de negacao '*' (nega acesso por padrao).", "SIM: rotinas sem regra explicita ficam NAO_PERMITIDO")
            cfg.LINK_NEGATION_GROUP = not cfg.LINK_NEGATION_GROUP
            success(f"Grupo de negacao alterado para: {'SIM' if cfg.LINK_NEGATION_GROUP else 'NAO'}")

        elif sub == "7":
            spin("Testando conexao...", 0.6)
            try:
                import pyodbc
                conn_str = build_connection_string()
                test_conn = pyodbc.connect(conn_str, timeout=5)
                test_conn.close()
                ok()
                success("Conexao estabelecida com sucesso!")
            except Exception as e:
                fail()
                error(str(e))

        elif sub == "8":
            save_user_config()
            success(f"Configuracoes salvas em config_user.json")

        elif sub.upper() == "A":
            show_help("URL base da API do Protheus.", "https://localhost:1234/app-root")
            from src.config import API_CONFIG
            val = input(f"  Base URL [{API_CONFIG['base_url']}]: ").strip()
            if val:
                API_CONFIG["base_url"] = val
                success(f"Base URL alterada para: {val}")

        elif sub.upper() == "B":
            show_help("Usuario de autenticacao na API do Protheus.", "admin")
            from src.config import API_CONFIG
            val = input(f"  Usuario API [{API_CONFIG.get('api_username', '')}]: ").strip()
            if val:
                API_CONFIG["api_username"] = val
                success(f"Usuario API alterado para: {val}")

        elif sub.upper() == "C":
            show_help("Senha do usuario da API do Protheus.", "********")
            from src.config import API_CONFIG
            val = input(f"  Senha API [****]: ").strip()
            if val:
                API_CONFIG["api_password"] = val
                success("Senha API atualizada.")

        elif sub.upper() == "E":
            show_help("Identificador do tenant/empresa na API do Protheus.", "99,01")
            from src.config import API_CONFIG
            val = input(f"  Tenant ID [{API_CONFIG.get('tenant_id', '')}]: ").strip()
            if val:
                API_CONFIG["tenant_id"] = val
                success(f"Tenant ID alterado para: {val}")

        elif sub.upper() == "G":
            show_help("Bearer Token para autenticacao na API (alternativa a usuario/senha).", "eyJhbGciOi...")
            from src.config import API_CONFIG
            val = input(f"  Bearer Token [{'****' if API_CONFIG.get('bearer_token') else '(vazio)'}]: ").strip()
            if val:
                API_CONFIG["bearer_token"] = val
                success("Bearer Token atualizado.")

        elif sub.upper() == "H":
            show_help("Base (database) do ERP usada pela API do Protheus.", "99")
            from src.config import API_CONFIG
            val = input(f"  ERP Database [{API_CONFIG.get('erp_database', '')}]: ").strip()
            if val:
                API_CONFIG["erp_database"] = val
                success(f"ERP Database alterado para: {val}")

        elif sub.upper() == "I":
            show_help("Modulo do ERP consultado pela API do Protheus.", "CFG")
            from src.config import API_CONFIG
            val = input(f"  ERP Modulo [{API_CONFIG.get('erp_module', '')}]: ").strip()
            if val:
                API_CONFIG["erp_module"] = val.upper()
                success(f"ERP Modulo alterado para: {API_CONFIG['erp_module']}")

        elif sub.upper() == "J":
            show_help("Valida o certificado SSL nas chamadas a API do Protheus. Mantenha SIM em producao; use NAO so com certificado autoassinado em ambiente local.", "SIM / NAO")
            from src.config import API_CONFIG
            API_CONFIG["verify_ssl"] = not bool(API_CONFIG.get("verify_ssl"))
            success(f"Verify SSL alterado para: {'SIM' if API_CONFIG['verify_ssl'] else 'NAO'}")

        elif sub.upper() == "K":
            show_help("Tempo maximo (segundos) de espera por resposta da API.", "30")
            from src.config import API_CONFIG
            val = input(f"  Timeout API em segundos [{API_CONFIG.get('timeout', 30)}]: ").strip()
            if val:
                try:
                    timeout = int(val)
                    if timeout > 0:
                        API_CONFIG["timeout"] = timeout
                        success(f"Timeout API alterado para: {timeout}s")
                    else:
                        error("Valor deve ser maior que zero.")
                except ValueError:
                    error("Valor invalido. Use numero inteiro, ex: 30.")

        elif sub.upper() == "L":
            show_help("Habilita/desabilita a integracao com a API do Protheus.", "SIM / NAO")
            from src.config import API_CONFIG
            API_CONFIG["enabled"] = not bool(API_CONFIG.get("enabled"))
            success(f"API alterada para: {'ativa' if API_CONFIG['enabled'] else 'inativa'}")

        elif sub.upper() == "M":
            show_help("Grava os logs em arquivo alem de exibir no console.", "SIM / NAO")
            cfg.FILE_LOGGING_ENABLED = not cfg.FILE_LOGGING_ENABLED
            success(f"Log em arquivo alterado para: {'SIM' if cfg.FILE_LOGGING_ENABLED else 'NAO'}")

        elif sub.upper() == "O":
            show_help("Pasta onde os arquivos de log sao gravados.", "output/logs")
            val = input(f"  Diretorio de logs [{cfg.LOG_DIR}]: ").strip()
            if val:
                cfg.LOG_DIR = val
                success(f"Diretorio de logs alterado para: {val}")

        elif sub.upper() == "T":
            from src.config import API_CONFIG
            has_auth = bool(API_CONFIG["bearer_token"]) or (bool(API_CONFIG.get("api_username")) and bool(API_CONFIG.get("api_password")))
            if not has_auth:
                warn("Configure usuario/senha (B e C) ou bearer_token manual (G) primeiro.")
            else:
                spin("Autenticando e testando API...", 1.0)
                ok_status, msg = _test_api_connection()
                if ok_status:
                    ok()
                    success(msg)
                else:
                    fail()
                    error(msg)

        else:
            print(f"\n  {C['red']}Opcao invalida!{C['reset']}\n")

        if sub != "0":
            wait_enter()


def wizard_organizacional():
    cls()
    print(BANNER)
    L = C["cyan"]; R = C["reset"]; B = C["bold"]; D = C["dim"]
    W = C["white"]; G = C["green"]; Y = C["yellow"]; RD = C["red"]; CY = C["cyan"]

    print(f"  {CY}{chr(0x2550) * 56}{R}")
    print(f"  {CY}  {B}WIZARD — Modo Organizacional{R}")
    print(f"  {CY}  {D}Configure privilegios por camada (passo a passo){R}")
    print(f"  {CY}{chr(0x2550) * 56}{R}")
    print()
    info("Este wizard vai configurar:")
    info("  1. Nome da empresa (obrigatorio)")
    info("  2. Metodo de agrupamento (LLM ou Jaccard)")
    info("  3. Parametros do metodo escolhido")
    print()
    info(f"{D}A qualquer momento digite 'X' para cancelar.{R}")
    wait_enter()

    # etapa 1: nome da empresa
    while True:
        cls()
        print(BANNER)
        print(f"  {CY}{chr(0x2550) * 56}{R}")
        print(f"  {CY}  {B}ETAPA 1/4 — Nome da Empresa{R}")
        print(f"  {CY}{chr(0x2550) * 56}{R}")
        print()
        info("Identificador usado nos nomes das regras (ex: P_POLPREV).")
        info("Use um nome curto, sem espacos ou caracteres especiais.")
        print()

        current = cfg.EMPRESA_NAME if cfg.EMPRESA_NAME else ""
        prompt = f"  {B}Nome da empresa{R}"
        if current:
            prompt += f" [{G}{current}{R}]"
        prompt += ": "

        val = input(prompt).strip()
        if val.upper() == "X":
            info("Wizard cancelado.")
            return
        if val:
            cfg.EMPRESA_NAME = val.upper().replace(" ", "_")
        elif not cfg.EMPRESA_NAME:
            error("Nome da empresa e obrigatorio.")
            wait_enter()
            continue

        success(f"Empresa: {G}{cfg.EMPRESA_NAME}{R}")
        wait_enter()
        break

    # etapa 2: metodo de agrupamento
    clustering_method = "llm" if cfg.LLM_API_KEY else "jaccard"
    while True:
        cls()
        print(BANNER)
        print(f"  {CY}{chr(0x2550) * 56}{R}")
        print(f"  {CY}  {B}ETAPA 2/4 — Metodo de Agrupamento{R}")
        print(f"  {CY}{chr(0x2550) * 56}{R}")
        print()
        info("Como agrupar usuarios com rotinas similares?")
        print()
        print(f"  {B}[L]{R} {W}LLM (OpenRouter){R}")
        print(f"     {D}IA analisa dominios funcionais e sugere conjuntos de rotinas.{R}")
        print(f"     {D}Requer API Key gratuita do OpenRouter.{R}")
        print()
        print(f"  {B}[J]{R} {W}Jaccard (Manual){R}")
        print(f"     {D}Algoritmo de similaridade entre conjuntos de rotinas.{R}")
        print(f"     {D}Nao requer API externa, funciona offline.{R}")
        print()

        current_method = "LLM" if cfg.LLM_API_KEY else "Jaccard"
        val = input(f"  {B}Metodo{R} [{G}{current_method}{R} | X = cancelar]: ").strip().upper()

        if val == "X":
            info("Wizard cancelado.")
            return
        if val == "L":
            clustering_method = "llm"
            break
        if val == "J":
            clustering_method = "jaccard"
            break
        if not val:
            break

    # etapa 3: parametros do metodo
    if clustering_method == "llm":
        while True:
            cls()
            print(BANNER)
            print(f"  {CY}{chr(0x2550) * 56}{R}")
            print(f"  {CY}  {B}ETAPA 3/4 — LLM API Key{R}")
            print(f"  {CY}{chr(0x2550) * 56}{R}")
            print()
            info("Chave de API do OpenRouter (gratuita).")
            info(f"Obtenha em: {D}https://openrouter.ai/keys{R}")
            print()

            current_disp = "****" if cfg.LLM_API_KEY else "(vazio)"
            val = input(f"  {B}API Key{R} [{D}{current_disp}{R} | X = cancelar]: ").strip()

            if val.upper() == "X":
                info("Wizard cancelado.")
                return
            if val:
                cfg.LLM_API_KEY = val
                success("API Key configurada.")
            elif not cfg.LLM_API_KEY:
                error("API Key e obrigatoria para o metodo LLM.")
                wait_enter()
                continue

            wait_enter()
            break

        cls()
        print(BANNER)
        print(f"  {CY}{chr(0x2550) * 56}{R}")
        print(f"  {CY}  {B}ETAPA 4/4 — LLM Model e URL{R}")
        print(f"  {CY}{chr(0x2550) * 56}{R}")
        print()
        info("Modelo LLM para analise de conjuntos funcionais.")
        info(f"{D}Recomendado: openai/gpt-4o-mini (custo baixo){R}")
        print()

        val = input(f"  {B}Modelo{R} [{G}{cfg.LLM_MODEL}{R} | ENTER = manter | X = cancelar]: ").strip()
        if val.upper() == "X":
            info("Wizard cancelado.")
            return
        if val:
            cfg.LLM_MODEL = val

        print()
        val = input(f"  {B}Base URL{R} [{D}{cfg.LLM_BASE_URL}{R} | ENTER = manter]: ").strip()
        if val.upper() == "X":
            info("Wizard cancelado.")
            return
        if val:
            cfg.LLM_BASE_URL = val

        wait_enter()

    else:
        import src.organizational_privileges as org_priv

        while True:
            cls()
            print(BANNER)
            print(f"  {CY}{chr(0x2550) * 56}{R}")
            print(f"  {CY}  {B}ETAPA 3/4 — Threshold de Similaridade{R}")
            print(f"  {CY}{chr(0x2550) * 56}{R}")
            print()
            info("Limiar de similaridade Jaccard para formar conjuntos no modo manual.")
            info(f"{D}0.0 = tudo agrupado | 1.0 = nada agrupado{R}")
            info(f"{D}Recomendado: 0.4 (agrupamento moderado){R}")
            print()

            current = str(org_priv.CLUSTER_SIMILARITY_THRESHOLD)
            val = input(f"  {B}Threshold{R} [{G}{current}{R} | ENTER = manter | X = cancelar]: ").strip()

            if val.upper() == "X":
                info("Wizard cancelado.")
                return
            if val:
                try:
                    t = float(val)
                    if 0.0 <= t <= 1.0:
                        org_priv.CLUSTER_SIMILARITY_THRESHOLD = t
                        cfg.CLUSTER_SIMILARITY_THRESHOLD = t
                        success(f"Threshold: {G}{t}{R}")
                        break
                    else:
                        error("Valor deve estar entre 0.0 e 1.0.")
                        wait_enter()
                except ValueError:
                    error("Valor invalido. Use um numero (ex: 0.4).")
                    wait_enter()
            else:
                break

        cls()
        print(BANNER)
        print(f"  {CY}{chr(0x2550) * 56}{R}")
        print(f"  {CY}  {B}ETAPA 4/4 — Tamanho Minimo do Conjunto Manual{R}")
        print(f"  {CY}{chr(0x2550) * 56}{R}")
        print()
        info("Numero minimo de usuarios para formar um conjunto no modo manual.")
        info(f"{D}Recomendado: 2{R}")
        print()

        current = str(org_priv.MIN_CLUSTER_SIZE)
        val = input(f"  {B}Tamanho minimo{R} [{G}{current}{R} | ENTER = manter | X = cancelar]: ").strip()

        if val.upper() == "X":
            info("Wizard cancelado.")
            return
        if val:
            try:
                s = int(val)
                if s >= 1:
                    org_priv.MIN_CLUSTER_SIZE = s
                    cfg.MIN_CLUSTER_SIZE = s
                    success(f"Tamanho minimo: {G}{s}{R}")
                else:
                    error("Valor deve ser maior ou igual a 1.")
            except ValueError:
                error("Valor invalido. Use um numero inteiro (ex: 2).")

        wait_enter()

    # etapa final: confirmacao
    while True:
        cls()
        print(BANNER)
        print(f"  {CY}{chr(0x2550) * 56}{R}")
        print(f"  {CY}  {B}CONFIRMACAO{R}")
        print(f"  {CY}{chr(0x2550) * 56}{R}")
        print()

        method_disp = "LLM (OpenRouter)" if clustering_method == "llm" else "Jaccard (Manual)"
        key_disp = "****" if cfg.LLM_API_KEY else "(nao definido)"

        import src.organizational_privileges as org_priv

        print(f"  {B}Empresa.......:{R} {G}{cfg.EMPRESA_NAME}{R}")
        print(f"  {B}Modo..........:{R} {G}POR CAMADA ORGANIZACIONAL{R}")
        print(f"  {B}Agrupamento...:{R} {G}{method_disp}{R}")
        if clustering_method == "llm":
            print(f"  {B}LLM API Key...:{R} {D}{key_disp}{R}")
            print(f"  {B}LLM Model.....:{R} {D}{cfg.LLM_MODEL}{R}")
            print(f"  {B}LLM Base URL..:{R} {D}{cfg.LLM_BASE_URL}{R}")
        else:
            print(f"  {B}Threshold.....:{R} {D}{org_priv.CLUSTER_SIMILARITY_THRESHOLD}{R}")
            print(f"  {B}Tam. minimo...:{R} {D}{org_priv.MIN_CLUSTER_SIZE}{R}")
        print()
        print(f"  {CY}{chr(0x2500) * 56}{R}")
        print()
        print(f"  {B}[S]{R} Salvar e ativar  {D}[E]{R} Editar etapa  {D}[X]{R} Cancelar")
        action = input(f"  {B}Opcao:{R} ").strip().upper()

        if action == "X":
            info("Wizard cancelado. Nada foi salvo.")
            return

        if action == "S":
            cfg.PRIVILEGE_MODE = "organizational_layer"
            save_user_config()
            print()
            success("Configuracao salva com sucesso!")
            success(f"Modo ativo: {G}POR CAMADA ORGANIZACIONAL{R}")
            print()
            info("Proximos passos:")
            info("  - Opcao 2: Gerar script de privilegios organizacional")
            if cfg.LLM_API_KEY:
                info("  - Opcao 7: Pre-visualizar conjuntos funcionais via LLM")
            return

        if action == "E":
            print()
            print(f"  {B}Editar:{R}")
            print(f"  {D}[1]{R} Nome da empresa")
            print(f"  {D}[2]{R} Metodo de agrupamento")
            if clustering_method == "llm":
                print(f"  {D}[A]{R} LLM API Key")
                print(f"  {D}[M]{R} LLM Model / URL")
            else:
                print(f"  {D}[T]{R} Threshold")
                print(f"  {D}[N]{R} Tamanho minimo")
            step = input(f"  {B}Etapa:{R} ").strip().upper()

            if step == "1":
                val = input(f"  {B}Nome da empresa{R} [{G}{cfg.EMPRESA_NAME}{R}]: ").strip()
                if val:
                    cfg.EMPRESA_NAME = val.upper().replace(" ", "_")
                    success(f"Empresa: {cfg.EMPRESA_NAME}")

            elif step == "2":
                print(f"  {B}[L]{R} LLM  {D}[J]{R} Jaccard")
                val = input(f"  {B}Metodo{R} [{G}{'LLM' if clustering_method == 'llm' else 'Jaccard'}{R}]: ").strip().upper()
                if val == "L":
                    clustering_method = "llm"
                elif val == "J":
                    clustering_method = "jaccard"

            elif step == "A" and clustering_method == "llm":
                val = input(f"  {B}LLM API Key{R} [****]: ").strip()
                if val:
                    cfg.LLM_API_KEY = val
                    success("API Key atualizada.")

            elif step == "M" and clustering_method == "llm":
                val = input(f"  {B}LLM Model{R} [{cfg.LLM_MODEL}]: ").strip()
                if val:
                    cfg.LLM_MODEL = val
                val = input(f"  {B}LLM Base URL{R} [{cfg.LLM_BASE_URL}]: ").strip()
                if val:
                    cfg.LLM_BASE_URL = val

            elif step == "T" and clustering_method == "jaccard":
                val = input(f"  {B}Threshold{R} [{org_priv.CLUSTER_SIMILARITY_THRESHOLD}]: ").strip()
                if val:
                    try:
                        org_priv.CLUSTER_SIMILARITY_THRESHOLD = float(val)
                        cfg.CLUSTER_SIMILARITY_THRESHOLD = org_priv.CLUSTER_SIMILARITY_THRESHOLD
                    except ValueError:
                        pass

            elif step == "N" and clustering_method == "jaccard":
                val = input(f"  {B}Tamanho minimo{R} [{org_priv.MIN_CLUSTER_SIZE}]: ").strip()
                if val:
                    try:
                        org_priv.MIN_CLUSTER_SIZE = int(val)
                        cfg.MIN_CLUSTER_SIZE = org_priv.MIN_CLUSTER_SIZE
                    except ValueError:
                        pass

            wait_enter()


_saved_llm_clusters = None


def run_llm_preview():
    global _saved_llm_clusters

    if not cfg.LLM_API_KEY:
        warn("LLM API Key nao configurada. Configure em Parametrizacao.")
        return

    if not cfg.EMPRESA_NAME:
        warn("Nome da empresa nao definido. Configure em Parametrizacao.")
        return

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    section("CONEXAO")
    spin("Conectando ao banco MSSQL...", 0.6)
    try:
        with get_connection() as conn:
            ok("Conectado com sucesso!")

            section("DISCOVERY")
            spin("Descobrindo estrutura das tabelas...", 1.0)
            schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
            ok()
            print_schema_summary(schema)

            section("MAPEANDO USUARIOS")
            mapper = UserMapper(schema, conn)
            users = mapper.list_non_blocked_users()

            if not users:
                warn("Nenhum usuario nao bloqueado encontrado.")
                return

            total = len(users)
            all_reports = []
            fail_count = 0

            for i, user_info in enumerate(users, 1):
                login = user_info["login"]
                login_display = login if login else f"ID_{user_info['id']}"
                print(f"\r  {C['cyan']}[{i}/{total}]{C['reset']} \033[1m{login_display}\033[0m", end="", flush=True)

                try:
                    report = mapper.build_full_report(login)
                    if report is None:
                        fail_count += 1
                        continue
                    report["_conn"] = conn
                    json_path = save_report_json(report, login)
                    all_reports.append(report)
                except Exception as e:
                    error(f"Erro ao mapear {login_display}: {e}")
                    fail_count += 1

            print()
            success_count = len(all_reports)
            print(f"  Mapeados: {C['green']}{success_count}{C['reset']} | Falhas: {C['red']}{fail_count}{C['reset']}")

            if not all_reports:
                warn("Nenhum relatorio gerado. Abortando.")
                return

            all_reports = _filter_ignored_group_users(all_reports)
            all_reports = _apply_telemetry_filter_for_rules(all_reports)

            zero_routine_users = []
            filtered_reports = []
            for rep in all_reports:
                routines_count = len(rep.get("routines_summary", []))
                if routines_count == 0:
                    zero_routine_users.append(rep["user"])
                else:
                    filtered_reports.append(rep)

            if zero_routine_users:
                print(f"  {C['yellow']}[FILTRO]{C['reset']} {len(zero_routine_users)} usuarios sem rotinas ignorados:")
                print(f"         {', '.join(zero_routine_users[:10])}{'...' if len(zero_routine_users) > 10 else ''}")

            if not filtered_reports:
                warn("Nenhum usuario com rotinas encontrado. Abortando.")
                return

            all_reports = apply_department_canonicalization(filtered_reports)

            from src.llm_categorizer import suggest_clusters, build_prompt

            users_data = []
            for rep in all_reports:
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

            print(f"\n  {C['cyan']}[LLM]{C['reset']} Enviando {len(users_data)} usuarios para analise...")
            llm_result = suggest_clusters(users_data, min_users=_llm_min_routine_users())

            if not llm_result or not llm_result.get("clusters"):
                warn("LLM nao retornou conjuntos funcionais validos. Use opcao 2 para modo manual (Jaccard).")
                return

            llm_clusters = normalize_tier3_sets(llm_result.get("clusters", []), all_reports, routine_user_metrics=_load_routine_user_metrics())
            clustered_users = set()
            for c in llm_clusters:
                clustered_users.update(c.get("users", []))
            unclustered_list = sorted(set(rep["user"] for rep in all_reports) - clustered_users)

            users_detail = {}
            user_routines_raw = {}
            user_dept_map = {}
            for rep in all_reports:
                login = rep["user"]
                top_routines = []
                for r in rep.get("routines_summary", [])[:20]:
                    code = r.get("routine", "")
                    desc = r.get("description", "")
                    top_routines.append(f"{code} - {desc}" if desc else code)
                users_detail[login] = {
                    "name": rep.get("user_name", login),
                    "login": login,
                    "depto": rep.get("user_depto", ""),
                    "total_routines": rep.get("total_routines", 0),
                    "top_routines": top_routines,
                    "all_routines": top_routines,
                }
                user_routines_raw[login] = user_routine_items(rep)
                user_dept_map[login] = rep.get("user_depto", "").strip() or "SEM_DEPARTAMENTO"

            html_path = os.path.join(OUTPUT_DIR, f"clusters_{cfg.EMPRESA_NAME}.html")
            from src.html_report import generate_cluster_html
            generate_cluster_html(
                {"routines": [], "total_users": len(all_reports), "empresa": cfg.EMPRESA_NAME},
                [],
                llm_clusters,
                unclustered_list,
                {"users": []},
                users_detail,
                user_routines_raw,
                user_dept_map,
                html_path,
                cfg.EMPRESA_NAME,
            )

            import webbrowser
            webbrowser.open(f"file://{os.path.abspath(html_path)}")
            print(f"\n  {C['green']}HTML gerado:{C['reset']} {html_path}")
            print(f"  {C['cyan']}O navegador foi aberto para ajuste dos conjuntos funcionais.{C['reset']}")
            print()
            print(f"  {C['bold']}No navegador:{C['reset']}")
            print(f"    - Arraste rotinas para os conjuntos funcionais")
            print(f"    - Duplo clique no nome do conjunto para renomear")
            print(f"    - Clique no x da rotina para remove-la do conjunto")
            print(f"    - Clique em {C['bold']}Salvar JSON{C['reset']} e salve na pasta output/")
            print(f"    - Renomeie o arquivo para clusters_{cfg.EMPRESA_NAME}.json")
            print()
            json_path = os.path.join(OUTPUT_DIR, f"clusters_{cfg.EMPRESA_NAME}.json")

            print(f"  {C['cyan']}╔{'═' * 54}╗{C['reset']}")
            print(f"  {C['cyan']}║{C['reset']} {C['bold']}[C]{C['reset']} Carregar JSON de {OUTPUT_DIR}/clusters_{cfg.EMPRESA_NAME}.json")
            print(f"  {C['cyan']}║{C['reset']} {C['bold']}[P]{C['reset']} Colar JSON manualmente (Ctrl+V)")
            print(f"  {C['cyan']}║{C['reset']} {C['bold']}[V]{C['reset']} Voltar (descartar tudo)")
            print(f"  {C['cyan']}╚{'═' * 54}╝{C['reset']}")
            action = input(f"  Opcao: ").strip().upper()

            if action == "V":
                info("Conjuntos funcionais descartados.")
                return

            if action == "P":
                print()
                print(f"  Cole o JSON (termine com Ctrl+Z + Enter no Windows, ou Ctrl+D no Linux):")
                print()
                lines = []
                try:
                    while True:
                        line = input()
                        lines.append(line)
                except EOFError:
                    pass
                json_str = "\n".join(lines)
                try:
                    loaded = json.loads(json_str)
                    llm_clusters = loaded.get("tier3", loaded).get("clusters", loaded.get("clusters", []))
                    if not llm_clusters:
                        warn("JSON nao contem conjuntos funcionais do Tier 3. Abortando.")
                        return
                    with open(json_path, "w", encoding="utf-8") as f:
                        json.dump(loaded, f, indent=2, ensure_ascii=False)
                    ok(f"JSON salvo em {json_path}")
                except json.JSONDecodeError:
                    warn("JSON invalido. Abortando.")
                    return

            elif action == "C":
                if not os.path.exists(json_path):
                    warn(f"Arquivo nao encontrado: {json_path}")
                    print(f"  Salve o JSON do navegador nesta pasta primeiro.")
                    return
                with open(json_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                llm_clusters = loaded.get("tier3", loaded).get("clusters", loaded.get("clusters", []))
                if not llm_clusters:
                    warn("Arquivo JSON nao contem conjuntos funcionais do Tier 3. Abortando.")
                    return
                llm_clusters = normalize_tier3_sets(llm_clusters, all_reports, routine_user_metrics=_load_routine_user_metrics())
                ok(f"{len(llm_clusters)} conjuntos funcionais carregados de {json_path}")
            else:
                warn("Opcao invalida. Conjuntos funcionais descartados.")
                return

            llm_clusters = normalize_tier3_sets(llm_clusters, all_reports, routine_user_metrics=_load_routine_user_metrics())

            G = C["green"]; CY = C["cyan"]; Y = C["yellow"]; R = C["reset"]; D = C["dim"]; B = C["bold"]
            print()
            for idx, c in enumerate(llm_clusters, 1):
                name = c.get("name", f"CONJUNTO_{idx}")
                reason = c.get("reason", "")
                users_list = c.get("users", [])
                routines_list = c.get("routines", c.get("common_routines", []))

                print(f"  {CY}{chr(0x250C)}{'─' * 52}{chr(0x2510)}{R}")
                print(f"  {CY}{chr(0x2502)}{R} {B}Conjunto #{idx}: {G}{name}{R}")
                if reason:
                    print(f"  {CY}{chr(0x2502)}{R} {D}Motivo: {reason}{R}")
                print(f"  {CY}{chr(0x2502)}{R} Usuarios ({len(users_list)}): {', '.join(users_list[:6])}{'...' if len(users_list) > 6 else ''}")
                print(f"  {CY}{chr(0x2502)}{R} Rotinas relacionadas: {len(routines_list)}")
                sample = routines_list[:6]
                print(f"  {CY}{chr(0x2502)}{R}   Ex: {', '.join(sample)}{'...' if len(routines_list) > 6 else ''}")
                print(f"  {CY}{chr(0x2514)}{'─' * 52}{chr(0x2518)}{R}")

            print()
            print(f"  {B}[G]{R} Gerar SQL completo (4 tiers) com estes conjuntos")
            print(f"  {B}[E]{R} Editar nomes antes de gerar")
            print(f"  {B}[V]{R} Voltar (nao gerar nada)")
            action = input(f"  Opcao: ").strip().upper()

            if action == "V":
                info("Conjuntos funcionais descartados.")
                return

            if action == "E":
                print(f"\n  {B}Edicao de nomes:{R}")
                for idx, c in enumerate(llm_clusters):
                    name = c.get("name", f"CONJUNTO_{idx}")
                    users_list = c.get("users", [])
                    val = input(f"  Conjunto #{idx} ({', '.join(users_list[:3])}...) [{name}]: ").strip()
                    if val:
                        c["name"] = val.upper()

            _saved_llm_clusters = llm_clusters
            info(f"Conjuntos funcionais salvos ({len(llm_clusters)}). Use opcao 2 para gerar o SQL.")

    except Exception as e:
        fail(str(e))


def _load_reports_from_files():
    output_dir = OUTPUT_DIR
    if not os.path.isdir(output_dir):
        return []
    reports = []
    best_by_user = {}
    for fname in sorted(os.listdir(output_dir)):
        if not fname.endswith('_access.json'):
            continue
        fpath = os.path.join(output_dir, fname)
        try:
            with open(fpath, 'r', encoding='utf-8') as f:
                rep = json.load(f)
            if 'user' not in rep or 'routines_summary' not in rep:
                continue
            user_key = str(rep.get('user') or '').strip().lower()
            if not user_key:
                continue
            rep['user'] = user_key
            mtime = os.path.getmtime(fpath)
            current = best_by_user.get(user_key)
            if current is None or mtime > current[0]:
                best_by_user[user_key] = (mtime, rep)
        except Exception as exc:
            report_failure(f"Arquivo de mapeamento ignorado: {fpath}", exc, "esse usuario fica fora da analise", once_key=f"report:{fpath}")
            continue
    reports = [rep for _, rep in best_by_user.values()]
    return reports


def _clear_generated_mapping_files():
    patterns = [
        "*_access.json",
        "*_dashboard.html",
        "*_privileges.sql",
        "*_canonical_menus.sql",
        "canonical_menus.sql",
        "camadas_*.html",
        "clusters_*.html",
        "clusters_*.json",
        "*_organizacional.sql",
        "relatorios_privileges.sql",
    ]
    preserved_files = {"clean_privileges.sql"}

    if not os.path.isdir(OUTPUT_DIR):
        return []

    removed = []
    for file_name in os.listdir(OUTPUT_DIR):
        if file_name in preserved_files:
            continue
        file_path = os.path.join(OUTPUT_DIR, file_name)
        if not os.path.isfile(file_path):
            continue
        if not any(fnmatch.fnmatch(file_name, pattern) for pattern in patterns):
            continue
        try:
            os.remove(file_path)
            removed.append(file_path)
        except OSError:
            pass

    if removed:
        info(f"Arquivos gerados anteriores removidos: {len(removed)}")
    return removed


def run_organizational_analysis():
    global _saved_llm_clusters

    if not cfg.EMPRESA_NAME:
        warn("Nome da empresa nao definido. Configure em Parametrizacao -> Nome da empresa.")
        return

    if not cfg.LLM_API_KEY:
        warn("LLM nao configurada. O Tier 3 sera gerado por Jaccard (sem LLM).")
        print(f"  {C['dim']}Configure LLM em Parametrizacao para sugestoes automaticas.{C['reset']}")

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    cls()
    print(BANNER)
    G = C["green"]; CY = C["cyan"]; D = C["dim"]; B = C["bold"]; Y = C["yellow"]; R = C["reset"]
    print(f"  {CY}{chr(0x2500) * 56}{R}")
    print(f"  {CY}  {B}FONTE DOS DADOS{R}")
    print(f"  {CY}  {D}Escolha como obter os dados dos usuarios{R}")
    print(f"  {CY}{chr(0x2500) * 56}{R}")
    print()
    print(f"  {B}[M]{R} Mapear do banco (completo)")
    print(f"     {D}Conecta ao SQL Server e mapeia todos os usuarios{D}")
    print()
    print(f"  {B}[R]{R} Reusar arquivos mapeados (rapido)")
    print(f"     {D}Carrega os *_access.json ja existentes na pasta output/{D}")
    print()
    print(f"  {B}[V]{R} Voltar")
    print()
    action = input(f"  Opcao: ").strip().upper()

    if action == "V":
        return

    if action == "R":
        all_reports = _load_reports_from_files()
        if not all_reports:
            warn("Nenhum arquivo *_access.json encontrado em output/. Execute o mapeamento primeiro.")
            return
        print(f"  {C['green']}Carregados {len(all_reports)} relatorios da pasta output/{C['reset']}")
        schema = None
    elif action == "M":
        _clear_generated_mapping_files()
        all_reports = None
        schema = None
    else:
        warn("Opcao invalida.")
        return

    if all_reports is None:
        section("CONEXAO")
        spin("Conectando ao banco MSSQL...", 0.6)
        try:
            with get_connection() as conn:
                ok("Conectado com sucesso!")

                section("DISCOVERY")
                spin("Descobrindo estrutura das tabelas...", 1.0)
                schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
                ok()
                print_schema_summary(schema)

                section("MAPEANDO USUARIOS")
                mapper = UserMapper(schema, conn)
                users = mapper.list_non_blocked_users()

                if not users:
                    warn("Nenhum usuario nao bloqueado encontrado.")
                    return

                total = len(users)
                all_reports = []
                fail_count = 0

                for i, user_info in enumerate(users, 1):
                    login = user_info["login"]
                    login_display = login if login else f"ID_{user_info['id']}"
                    print(f"\r  {C['cyan']}[{i}/{total}]{C['reset']} \033[1m{login_display}\033[0m", end="", flush=True)

                    try:
                        report = mapper.build_full_report(login)
                        if report is None:
                            fail_count += 1
                            continue
                        report["_conn"] = conn
                        json_path = save_report_json(report, login)
                        all_reports.append(report)
                    except Exception as e:
                        error(f"Erro ao mapear {login_display}: {e}")
                        fail_count += 1

                print()
                success_count = len(all_reports)
                print(f"  Mapeados: {C['green']}{success_count}{C['reset']} | Falhas: {C['red']}{fail_count}{C['reset']}")
        except Exception as e:
            fail(str(e))
            return

    if not all_reports:
        warn("Nenhum relatorio gerado. Abortando.")
        return

    all_reports = _filter_ignored_group_users(all_reports)
    all_reports = _apply_telemetry_filter_for_rules(all_reports)

    zero_routine_users = []
    filtered_reports = []
    for rep in all_reports:
        if len(rep.get("routines_summary", [])) == 0:
            zero_routine_users.append(rep["user"])
        else:
            filtered_reports.append(rep)

    if zero_routine_users:
        print(f"  {C['yellow']}[FILTRO]{C['reset']} {len(zero_routine_users)} usuarios sem rotinas ignorados.")

    if not filtered_reports:
        warn("Nenhum usuario com rotinas encontrado. Abortando.")
        return

    all_reports = apply_department_canonicalization(filtered_reports)

    section("TIER 1 — GERAL")
    all_sets = []
    for rep in all_reports:
        rset = set(r["routine"] for r in rep.get("routines_summary", []) if r.get("routine"))
        all_sets.append(rset)
    tier1_common = all_sets[0].copy()
    for s in all_sets[1:]:
        tier1_common &= s
    print(f"  Rotinas comuns a TODOS ({len(all_reports)} usuarios): {C['green']}{len(tier1_common)}{C['reset']}")

    tier1_routines = []
    routines_details = {}
    for rep in all_reports:
        for r in rep.get("routines_summary", []):
            code = r.get("routine", "")
            if code not in routines_details:
                routines_details[code] = r.get("description", "")
    for code in sorted(tier1_common):
        tier1_routines.append({"code": code, "desc": routines_details.get(code, "")})

    section("TIER 2 — DEPARTAMENTOS")
    dept_users = {}
    for rep in all_reports:
        dept = rep.get("user_depto", "").strip()
        if not dept:
            dept = "SEM_DEPARTAMENTO"
        if dept not in dept_users:
            dept_users[dept] = []
        dept_users[dept].append(rep)

    min_users = cfg.department_min_users()
    common_by_dept = build_department_common_routines(all_reports, min_users=min_users)
    tier2_data = []
    for dept_name in sorted(dept_users.keys()):
        reps = dept_users[dept_name]
        if len(reps) < min_users:
            continue
        common = common_by_dept.get(dept_name, set())
        if common:
            dept_routines = []
            for code in sorted(common):
                dept_routines.append({"code": code, "desc": routines_details.get(code, "")})
            tier2_data.append({
                "depto": dept_name,
                "routines": dept_routines,
                "users": [r["user"] for r in reps],
            })

    tier2_routines_map = {}
    for d in tier2_data:
        tier2_routines_map[d["depto"]] = set(r["code"] for r in d["routines"])

    profile_groups = build_equivalent_profile_groups(all_reports, tier1_common, tier2_routines_map, routine_user_metrics=_load_routine_user_metrics())
    if profile_groups:
        tier3_clusters.extend(profile_groups)
        print(f"  Perfis equivalentes automaticos: {C['green']}{len(profile_groups)}{C['reset']}")

    users_data = []
    for rep in all_reports:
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

    if cfg.LLM_API_KEY:
        from src.llm_categorizer import suggest_clusters
        llm_result = suggest_clusters(users_data, min_users=_llm_min_routine_users())
        if llm_result and llm_result.get("clusters"):
            tier3_clusters.extend(normalize_tier3_sets(llm_result.get("clusters", []), all_reports, routine_user_metrics=_load_routine_user_metrics()))
        else:
            warn("LLM nao retornou conjuntos funcionais validos.")
    else:
        info("Sem LLM configurada. Tier 3 vazio — ajuste manualmente no dashboard.")

    tier3_users = set()
    for c in tier3_clusters:
        tier3_users.update(c.get("users", []))
    tier3_unclustered = sorted(set(rep["user"] for rep in all_reports) - tier3_users)

    section("TIER 4 — EXCLUSIVO POR USUARIO")
    tier4_users = build_tier4_users(all_reports, tier1_common, tier2_routines_map, tier3_clusters)

    exclusive_count = sum(1 for u in tier4_users if u["exclusive_count"] > 0)
    print(f"  Usuarios com rotinas exclusivas: {C['green']}{exclusive_count}{C['reset']}")

    try:
        with get_connection() as rules_conn:
            existing_rules = load_existing_rules(rules_conn)
    except Exception:
        existing_rules = None
    _generate_org_dashboards(
        all_reports,
        tier1_routines,
        tier2_data,
        tier3_clusters,
        tier3_unclustered,
        tier4_users,
        existing_rules=existing_rules,
    )


def run_generate_org_sql():
    global _saved_llm_clusters

    if not cfg.EMPRESA_NAME:
        warn("Nome da empresa nao definido. Configure em Parametrizacao -> Nome da empresa.")
        return

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    json_path = os.path.join(OUTPUT_DIR, f"clusters_{cfg.EMPRESA_NAME}.json")
    if not os.path.exists(json_path):
        warn(f"Arquivo de conjuntos funcionais nao encontrado: {json_path}")
        info("Execute a opcao 2 primeiro para gerar e ajustar os conjuntos funcionais.")
        return

    with open(json_path, "r", encoding="utf-8") as f:
        loaded = json.load(f)

    tier3_clusters = loaded.get("tier3", {}).get("clusters", loaded.get("clusters", []))
    if not tier3_clusters:
        warn("JSON nao contem conjuntos funcionais do Tier 3.")
        return

    print(f"  {C['green']}Conjuntos funcionais carregados:{C['reset']} {len(tier3_clusters)}")
    for c in tier3_clusters:
        routines = c.get("routines", c.get("common_routines", []))
        print(f"    {c.get('name', '?')}: {len(c.get('users', []))} usuarios, {len(routines)} rotinas")

    section("GERANDO SQL")
    spin("Conectando ao banco MSSQL...", 0.6)
    try:
        with get_connection() as conn:
            ok("Conectado com sucesso!")

            spin("Descobrindo estrutura das tabelas...", 1.0)
            schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
            ok()
            print_schema_summary(schema)

            mapper = UserMapper(schema, conn)
            users = mapper.list_non_blocked_users()

            if not users:
                warn("Nenhum usuario nao bloqueado encontrado.")
                return

            total = len(users)
            all_reports = []
            fail_count = 0

            for i, user_info in enumerate(users, 1):
                login = user_info["login"]
                login_display = login if login else f"ID_{user_info['id']}"
                print(f"\r  {C['cyan']}[{i}/{total}]{C['reset']} \033[1m{login_display}\033[0m", end="", flush=True)
                try:
                    report = mapper.build_full_report(login)
                    if report is None:
                        fail_count += 1
                        continue
                    report["_conn"] = conn
                    all_reports.append(report)
                except Exception as e:
                    error(f"Erro ao mapear {login_display}: {e}")
                    fail_count += 1

            print()
            success_count = len(all_reports)
            print(f"  Mapeados: {C['green']}{success_count}{C['reset']} | Falhas: {C['red']}{fail_count}{C['reset']}")

            if not all_reports:
                warn("Nenhum relatorio gerado. Abortando.")
                return

            all_reports = _filter_ignored_group_users(all_reports)
            all_reports = _apply_telemetry_filter_for_rules(all_reports)

            # Extracao implicita de relatorios (autoridade: menus).
            menu_reports = all_reports
            tier_reports, removed_reports = _extract_report_routines_for_tiers(all_reports)
            if removed_reports:
                section("RELATORIOS")
                info("Rotinas de relatorio extraidas dos Tiers e consolidadas em REL_<modulo> (menus).")
                _generate_report_privileges(menu_reports, schema, conn)
            all_reports = tier_reports

            zero_routine_users = [rep["user"] for rep in all_reports if len(rep.get("routines_summary", [])) == 0]
            all_reports = [rep for rep in all_reports if len(rep.get("routines_summary", [])) > 0]
            if zero_routine_users:
                print(f"  {C['yellow']}[FILTRO]{C['reset']} {len(zero_routine_users)} usuarios sem rotinas ignorados.")

            tier3_clusters = normalize_tier3_sets(tier3_clusters, all_reports, routine_user_metrics=_load_routine_user_metrics())

            from src.organizational_privileges import OrganizationalPrivilegeGenerator
            gen = OrganizationalPrivilegeGenerator(all_reports, schema, cfg.EMPRESA_NAME, conn)
            gen.generate_interactive(llm_clusters=tier3_clusters)

    except Exception as e:
        fail(str(e))


def run_batch_organizational(choice, gen_report_priv=False, telemetry_source=False, metrics_path=None):
    global _saved_llm_clusters
    from src.organizational_privileges import OrganizationalPrivilegeGenerator

    if not cfg.EMPRESA_NAME:
        warn("Nome da empresa nao definido. Configure em Parametrizacao -> Nome da empresa.")
        return

    if cfg.LLM_API_KEY and _saved_llm_clusters is None:
        info(f"LLM configurada. O sistema tentara a analise automatica durante o processamento.")
        info(f"A opcao {C['bold']}7{C['reset']} continua disponivel se voce quiser revisar a pre-visualizacao antes.")

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    section("CONEXAO")
    spin("Conectando ao banco MSSQL...", 0.6)
    try:
        with get_connection() as conn:
            ok("Conectado com sucesso!")

            section("DISCOVERY")
            spin("Descobrindo estrutura das tabelas...", 1.0)
            schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
            ok()
            print_schema_summary(schema)

            section("BATCH ORGANIZACIONAL")
            mapper = UserMapper(schema, conn)
            users = mapper.list_non_blocked_users()

            if not users:
                warn("Nenhum usuario nao bloqueado encontrado.")
                return

            total = len(users)
            print(f"\n  {C['cyan']}{chr(0x250C)}{'─' * 45}{chr(0x2510)}{C['reset']}")
            print(f"  {C['cyan']}{chr(0x2502)}{C['reset']} {C['bold']}Mapeando {total} usuarios...{C['reset']}")

            all_reports = []
            fail_count = 0
            menu_reports = None
            grouping_reports = None
            telemetry_routine_users = None

            if telemetry_source:
                def _progress(index, prog_total, login):
                    if index == 1 or index == prog_total or index % 25 == 0:
                        print(f"\r  {C['cyan']}[{index}/{prog_total}]{C['reset']} {login}", end="", flush=True)

                try:
                    telemetry_reports, telemetry_summary, resolved_path, telemetry_routine_users = _build_telemetry_reports(
                        mapper, conn, metrics_path=metrics_path, progress=_progress
                    )
                except Exception as e:
                    fail(str(e))
                    return
                print()
                _print_telemetry_summary(telemetry_summary, resolved_path)

                for report in telemetry_reports:
                    report["_conn"] = conn

                print(f"  {C['yellow']}[MENUS]{C['reset']} Mapeando menus para catalogo de relatorios...")
                menu_reports = _map_all_menu_reports(mapper, conn, progress=_progress)
                report_codes = _menu_report_codes(menu_reports)

                if cfg.TELEMETRY_MENU_GROUPING:
                    grouping_reports = _filter_ignored_group_users(menu_reports)
                    print(f"  {C['yellow']}[HIBRIDO]{C['reset']} Tier 2/3 verificados pelo menu; telemetria define as rotinas.")

                tier_reports, removed_reports = _extract_report_routines_for_tiers(telemetry_reports, report_routine_codes=report_codes)
                if removed_reports:
                    section("RELATORIOS")
                    info("Rotinas de relatorio nao entram nos Tiers: consolidadas em REL_<modulo> (menus).")
                    _generate_report_privileges(menu_reports, schema, conn)

                for report in tier_reports:
                    try:
                        save_report_json(report, report["user"])
                        all_reports.append(report)
                    except Exception as e:
                        error(f"Erro ao salvar report de {report.get('user', '?')}: {e}")
                        fail_count += 1
            else:
                for i, user_info in enumerate(users, 1):
                    login = user_info["login"]
                    login_display = login if login else f"ID_{user_info['id']}"
                    print(f"\r  {C['cyan']}[{i}/{total}]{C['reset']} \033[1m{login_display}\033[0m", end="", flush=True)

                    try:
                        report = mapper.build_full_report(login)
                        if report is None:
                            fail_count += 1
                            continue

                        report["_conn"] = conn
                        json_path = save_report_json(report, login)

                        all_reports.append(report)

                    except Exception as e:
                        error(f"Erro ao mapear {login_display}: {e}")
                        fail_count += 1

                menu_reports = all_reports

            print()
            success_count = len(all_reports)
            print(f"  Mapeados: {C['green']}{success_count}{C['reset']} | Falhas: {C['red']}{fail_count}{C['reset']}")

            if not all_reports:
                warn("Nenhum relatorio gerado. Abortando.")
                return

            all_reports = _filter_ignored_group_users(all_reports)
            if not telemetry_source:
                all_reports = _apply_telemetry_filter_for_rules(all_reports)

            # Extracao implicita de relatorios (autoridade: catalogo de MENUS).
            # Reports sem menus (telemetria) ja foram podados acima via report_codes.
            if not telemetry_source:
                tier_reports, removed_reports = _extract_report_routines_for_tiers(all_reports)
                if removed_reports:
                    section("RELATORIOS")
                    info("Rotinas de relatorio extraidas dos Tiers e consolidadas em REL_<modulo> (menus).")
                    _generate_report_privileges(menu_reports, schema, conn)
                all_reports = tier_reports

            zero_routine_users = []
            filtered_reports = []
            for rep in all_reports:
                if len(rep.get("routines_summary", [])) == 0:
                    zero_routine_users.append(rep["user"])
                else:
                    filtered_reports.append(rep)
            if zero_routine_users:
                print(f"  {C['yellow']}[FILTRO]{C['reset']} {len(zero_routine_users)} usuarios sem rotinas ignorados.")
            if not filtered_reports:
                warn("Nenhum usuario com rotinas. Abortando.")
                return
            all_reports = apply_department_canonicalization(filtered_reports)

            print(f"\n  {C['cyan']}{chr(0x2502)}{C['reset']} {C['bold']}Analisando camadas organizacionais...{C['reset']}")

            if _saved_llm_clusters is not None:
                _saved_llm_clusters = normalize_tier3_sets(
                    _saved_llm_clusters,
                    all_reports,
                    routine_user_metrics=telemetry_routine_users if telemetry_source else _load_routine_user_metrics(),
                    coverage_reports=grouping_reports if telemetry_source else None,
                )

            gen = OrganizationalPrivilegeGenerator(
                all_reports,
                schema,
                cfg.EMPRESA_NAME,
                conn,
                grouping_reports=grouping_reports if telemetry_source else None,
                routine_user_metrics=telemetry_routine_users if telemetry_source else None,
            )
            gen.generate_interactive(llm_clusters=_saved_llm_clusters)
            _generate_org_dashboards(
                all_reports,
                [{"code": code, "desc": ""} for code in sorted(gen.tier1_routines)],
                [
                    {
                        "depto": dept,
                        "routines": [{"code": code, "desc": ""} for code in sorted(routines)],
                        "users": [rep["user"] for rep in all_reports if (rep.get("user_depto", "").strip() or "SEM_DEPARTAMENTO") == dept],
                    }
                    for dept, routines in sorted(gen.tier2_routines.items())
                ],
                [
                    {
                        "name": name,
                        "routines": list(info.get("routines", [])),
                        "users": list(info.get("members", [])),
                        **({"reuses_existing_rule": info["reuses_existing_rule"]} if info.get("reuses_existing_rule") else {}),
                    }
                    for name, info in sorted(gen.tier3_routines.items())
                ],
                sorted(set(rep["user"] for rep in all_reports) - set().union(*[set(info.get("members", [])) for info in gen.tier3_routines.values()] or [set()])),
                [{"login": user, "exclusive_routines": sorted(routines), "exclusive_count": len(routines)} for user, routines in sorted(gen.tier4_routines.items())],
                conn=conn,
                menu_reports=menu_reports,
            )
            _saved_llm_clusters = None

    except Exception as e:
        fail(str(e))
        warn("Verifique:")
        info("  - SQL Server esta rodando?")
        info("  - ODBC Driver 17 instalado?")
        info("  - Credenciais corretas?")


def wizard_sanitation():
    B = C["bold"]; D = C["dim"]; R = C["reset"]; G = C["green"]; Y = C["yellow"]; CY = C["cyan"]; RD = C["red"]

    wizard_box("WIZARD — Saneamento de Privilegios", "Consulta APIs oficiais do Protheus Framework")

    from src.config import API_CONFIG
    has_auth = bool(API_CONFIG["bearer_token"]) or (bool(API_CONFIG.get("api_username")) and bool(API_CONFIG.get("api_password")))
    if not has_auth:
        warn("API nao configurada. Configure usuario/senha ou bearer_token na opcao 4 (Parametrizacao).")
        return

    while True:
        wizard_box("WIZARD — Saneamento de Privilegios")
        wizard_step(1, 2, "Confirmar consulta")
        info("Serao consultados 6 endpoints de saneamento do Protheus:")
        info("  - Totais de inconsistencias")
        info("  - Menus com privilegios")
        info("  - Usuarios sem privilegios")
        info("  - Usuarios com privilegios exclusivos")
        info("  - Usuarios com privilegios por perfil")
        print()
        result = wizard_prompt_yn("Executar consulta de saneamento?", "S")
        if result is None:
            info("Wizard cancelado.")
            return
        if result:
            break
        info("Operacao cancelada.")
        return

    cls()
    print(BANNER)
    section("SANITATION API")

    try:
        from src.sanitation_report import fetch_sanitation_data, generate_sanitation_html, print_sanitation_summary

        spin_text("Consultando endpoints de saneamento...", "")
        data = fetch_sanitation_data()
        ok("Consulta concluida!")

        has_error = any(d.get("_error") for d in data.values() if isinstance(d, dict))
        if has_error:
            warn("Alguns endpoints retornaram erro. O appserver pode estar offline ou o token expirado.")

        print_sanitation_summary(data)

        section("HTML")
        spin("Gerando dashboard HTML...", 0.6)
        html_path = generate_sanitation_html(data)
        ok()
        success(f"Dashboard de saneamento salvo em: {B}{html_path}{R}")
        info(f"Abra o arquivo no navegador para visualizar.")

        if not has_error:
            import webbrowser
            webbrowser.open(f"file://{os.path.abspath(html_path)}")

    except Exception as e:
        fail(str(e))
        warn("Verifique se o appserver esta rodando e o token JWT e valido.")


def wizard_validation():
    B = C["bold"]; D = C["dim"]; R = C["reset"]; G = C["green"]; Y = C["yellow"]; CY = C["cyan"]; RD = C["red"]

    wizard_box("WIZARD — Validacao Cruzada", "Compara dados SQL Server vs API REST do Protheus")

    from src.config import API_CONFIG
    has_auth = bool(API_CONFIG["bearer_token"]) or (bool(API_CONFIG.get("api_username")) and bool(API_CONFIG.get("api_password")))
    if not has_auth:
        warn("API nao configurada. Configure usuario/senha ou bearer_token na opcao 4 (Parametrizacao).")
        return

    login = "usr001"
    while True:
        wizard_box("WIZARD — Validacao Cruzada")
        wizard_step(1, 3, "Qual usuario validar?")
        info("Digite o login do usuario ou ENTER para validar TODOS.")
        print()
        val = input(f"  {B}Usuario{R} [{D}{login} | ENTER = TODOS | X = cancelar{R}]: ").strip()
        if val.upper() == "X":
            info("Wizard cancelado.")
            return
        break

    cls()
    print(BANNER)

    section("CONEXAO")
    spin("Conectando ao banco MSSQL...", 0.6)
    try:
        from src.database import get_connection
        with get_connection() as conn:
            ok("Conectado com sucesso!")

            from src.discovery import discover_columns_for_tables, print_schema_summary
            from src.user_mapper import UserMapper
            from src.api_validator import APIValidator, generate_validation_html

            section("DISCOVERY")
            spin("Descobrindo estrutura das tabelas...", 1.0)
            schema = discover_columns_for_tables(SCHEMA_TABLES, conn)
            ok()
            print_schema_summary(schema)

            mapper = UserMapper(schema, conn)

            section("USUARIOS SQL")
            if val:
                sql_users = [mapper.find_user(val)] if mapper.find_user(val) else []
            else:
                sql_users = mapper.list_non_blocked_users()
            ok(f"{len(sql_users)} usuarios encontrados via SQL")

            section("API")
            spin_text("Testando conexao com API...", "")
            api_ok, api_msg = _test_api_connection()
            ok(f"API: {api_msg}")
            if not api_ok:
                warn("Validacao parcial — API indisponivel.")
                return

            section("VALIDACAO")
            info("Comparando usuarios SQL vs API...")
            validator = APIValidator(mapper, schema)
            report = validator.run_full_validation(sql_users)

            json_path = validator.save_report()
            ok(f"Relatorio JSON: {json_path}")

            section("HTML")
            spin("Gerando dashboard HTML...", 0.6)
            html_path = generate_validation_html(report)
            ok()
            success(f"Dashboard de validacao salvo em: {B}{html_path}{R}")

            total = report["summary"]["total_divergences"]
            if total == 0:
                success("Nenhuma divergencia encontrada entre SQL e API!")
            else:
                warn(f"{total} divergencias encontradas. Verifique o dashboard.")

            import webbrowser
            webbrowser.open(f"file://{os.path.abspath(html_path)}")

    except Exception as e:
        fail(str(e))


def _test_api_connection():
    try:
        from src.protheus_api import create_api
        api = create_api()
        if api.username and api.password:
            return api.test_full_login()
        return api.test_connection()
    except Exception as e:
        return False, str(e)


def menu_validacao_api():
    B = C["bold"]; D = C["dim"]; W = C["white"]; RD = C["red"]; R = C["reset"]
    while True:
        cls()
        print(BANNER)
        from src.database import is_offline
        if is_offline():
            show_offline_banner()
        L = C["cyan"]
        BOX = 52
        def row(text):
            import re
            v = re.sub(r"\033\[[0-9;]*m", "", text)
            pad = BOX - len(v) + 1
            return f"  {text}{' ' * pad}{L}║{R}"

        from src.config import API_CONFIG
        has_auth = bool(API_CONFIG["bearer_token"]) or (bool(API_CONFIG.get("api_username")) and bool(API_CONFIG.get("api_password")))
        api_status = f"{C['green']}CONFIGURADO{R}" if has_auth else f"{C['red']}NAO CONFIGURADO{R}"

        print(f"  {L}╔{'═' * BOX}╗{R}")
        print(row(f"{L}║{R}  {B}VALIDACAO API (Protheus Framework){R}"))
        print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
        print(row(f"{L}║{R}  {B}1{R} │ {W}Saneamento de Privilegios{R}"))
        print(row(f"{L}║{R}    │ {D}Consultar APIs de saneamento do framework{R}"))
        print(row(f"{L}║{R}  {B}2{R} │ {W}Validacao Cruzada SQL vs API{R}"))
        print(row(f"{L}║{R}    │ {D}Comparar dados do banco com a API oficial{R}"))
        print(row(f"{L}║{R}  {B}3{R} │ {W}Testar Conexao API{R}"))
        print(row(f"{L}║{R}    │ {D}Verificar se o appserver responde{R}"))
        print(row(f"{L}║{R}  {D}{'─' * (BOX - 3)}{R}"))
        print(row(f"{L}║{R}  {D}  Status: {api_status}{R}"))
        print(row(f"{L}║{R}  {B}0{R} │ {RD}Voltar{R}"))
        print(f"  {L}╚{'═' * BOX}╝{R}")
        print()
        sub = input(f"  {B}Opcao:{R} ").strip()
        cls()
        if sub == "0":
            break
        elif sub == "1":
            wizard_sanitation()
        elif sub == "2":
            wizard_validation()
        elif sub == "3":
            ok_status, msg = _test_api_connection()
            if ok_status:
                success(msg)
            else:
                error(msg)
            wait_enter()
        else:
            print(f"\n  {C['red']}Opcao invalida!{C['reset']}\n")


def main():
    current_login = "usr001"
    first_run = True
    is_org = (cfg.PRIVILEGE_MODE == "organizational_layer")

    while True:
        if not first_run:
            wait_enter()
        first_run = False

        try:
            choice = menu()
        except (EOFError, KeyboardInterrupt):
            cls()
            print(f"\n  {C['yellow']}Saindo...{C['reset']}\n")
            break

        cls()

        if choice == "0":
            print(f"\n  {C['yellow']}Saindo...{C['reset']}\n")
            break

        elif choice == "1":
            current_login = wizard_mapeamento(current_login)

        elif choice == "2":
            wizard_ferramentas()

        elif choice == "3":
            if is_org:
                menu_camadas_org()
            else:
                print(f"\n  {C['red']}Opcao invalida!{C['reset']}\n")

        elif choice == "4":
            menu_parametrizacao()

        elif choice == "5":
            menu_validacao_api()

        elif choice == "6":
            if is_org:
                run_department_validation_only()
            else:
                print(f"\n  {C['red']}Opcao invalida!{C['reset']}\n")

        else:
            print(f"\n  {C['red']}Opcao invalida!{C['reset']}\n")


if __name__ == "__main__":
    if not load_user_config():
        print(f"\n  {C['yellow']}A configuracao salva nao foi carregada (detalhes acima).{C['reset']}")
        print(f"  {C['yellow']}Confira o banco em Parametrizacao antes de gerar scripts.{C['reset']}")
        wait_enter()
    _runtime_log_state = initialize_runtime_logging()
    if _runtime_log_state is not None:
        atexit.register(shutdown_runtime_logging, _runtime_log_state)
    try:
        main()
    finally:
        if _runtime_log_state is not None:
            shutdown_runtime_logging(_runtime_log_state)
            _runtime_log_state = None

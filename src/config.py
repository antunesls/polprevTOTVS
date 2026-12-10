import json
import os
import sys

DB_CONFIG = {
    "server": "localhost",
    "database": "TOTVS_2510",
    "username": "TOTVS12",
    "password": "TOTVS12",
    "driver": "ODBC Driver 17 for SQL Server",
}

PRIVILEGE_MODE = "per_user"
IGNORE_SINGLE_USER_DEPARTMENTS = True
CLUSTER_SIMILARITY_THRESHOLD = 0.4
MIN_CLUSTER_SIZE = 2
LLM_MIN_ROUTINE_USERS = 2
LLM_MIN_ROUTINE_USERS_TELEMETRY = 1
TELEMETRY_MENU_GROUPING = True
IGNORED_USER_GROUP_IDS = ["000000"]
IGNORED_USER_IDS = ["000000"]
IGNORED_USER_LOGINS = ["ADMINISTRADOR", "ADMIN"]
TIER3_MAJORITY_DEPT_RATIO = 0.90
LINK_NEGATION_GROUP = True

EMPRESA_NAME = ""

LLM_API_KEY = ""
LLM_BASE_URL = "https://openrouter.ai/api/v1"
LLM_MODEL = "openai/gpt-4o-mini"

API_CONFIG = {
    "enabled": False,
    "base_url": "https://localhost:1234/app-root",
    "api_username": "",
    "api_password": "",
    "bearer_token": "",
    "tenant_id": "",
    "erp_database": "",
    "erp_module": "CFG",
    "verify_ssl": True,
    "timeout": 30,
}

DATA_MODE = "live"

OUTPUT_DIR = "output"
FILE_LOGGING_ENABLED = True
LOG_DIR = os.path.join(OUTPUT_DIR, "logs")

CONFIG_USER_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config_user.json")

SCHEMA_TABLES = [
    "SYS_USR",
    "SYS_USR_MODULE",
    "SYS_USR_GROUPS",
    "SYS_USR_ACCESS",
    "SYS_GRP_GROUP",
    "SYS_RULES",
    "SYS_RULES_FEATURES",
    "SYS_RULES_TRANSACT",
    "SYS_RULES_BUTTONS",
    "SYS_RULES_GRP_RULES",
    "SYS_RULES_USR_RULES",
    "MPMENU_MENU",
    "MPMENU_ITEM",
    "MPMENU_FUNCTION",
    "MPMENU_I18N",
]


# Segredos podem vir de variaveis de ambiente em vez do config_user.json.
# Quando definida, a variavel tem prioridade e o valor NAO e gravado no arquivo.
SECRET_ENV_VARS = {
    "db_password": "POLPREV_DB_PASSWORD",
    "llm_api_key": "POLPREV_LLM_API_KEY",
    "api_password": "POLPREV_API_PASSWORD",
    "api_bearer_token": "POLPREV_API_BEARER_TOKEN",
}

CONFIG_LOAD_ERROR = None


def _env_secret(name):
    value = os.environ.get(SECRET_ENV_VARS[name], "")
    return value if value else None


def _apply_env_secrets():
    db_password = _env_secret("db_password")
    if db_password is not None:
        DB_CONFIG["password"] = db_password
    llm_api_key = _env_secret("llm_api_key")
    if llm_api_key is not None:
        globals()["LLM_API_KEY"] = llm_api_key
    api_password = _env_secret("api_password")
    if api_password is not None:
        API_CONFIG["api_password"] = api_password
    api_token = _env_secret("api_bearer_token")
    if api_token is not None:
        API_CONFIG["bearer_token"] = api_token


def load_user_config():
    """Carrega config_user.json e aplica segredos de variaveis de ambiente.

    Retorna True se carregou (ou se o arquivo nao existe) e False se o arquivo
    existe mas nao pode ser lido. Nesse caso os valores padrao sao mantidos,
    CONFIG_LOAD_ERROR guarda o motivo e um aviso e escrito em stderr, para que
    o usuario nao conecte sem perceber no banco padrao.
    """
    globals()["CONFIG_LOAD_ERROR"] = None
    if not os.path.exists(CONFIG_USER_PATH):
        _apply_env_secrets()
        return True
    try:
        with open(CONFIG_USER_PATH, "r", encoding="utf-8") as f:
            user_cfg = json.load(f)
        if not isinstance(user_cfg, dict):
            raise ValueError("o conteudo deve ser um objeto JSON")
        DB_CONFIG.update(user_cfg.get("db", {}))
        globals()["PRIVILEGE_MODE"] = user_cfg.get("privilege_mode", "per_user")
        globals()["IGNORE_SINGLE_USER_DEPARTMENTS"] = user_cfg.get("ignore_single_user_departments", True)
        globals()["CLUSTER_SIMILARITY_THRESHOLD"] = user_cfg.get("cluster_similarity_threshold", 0.4)
        globals()["MIN_CLUSTER_SIZE"] = user_cfg.get("min_cluster_size", 2)
        globals()["LLM_MIN_ROUTINE_USERS"] = user_cfg.get("llm_min_routine_users", 2)
        globals()["LLM_MIN_ROUTINE_USERS_TELEMETRY"] = user_cfg.get("llm_min_routine_users_telemetry", 1)
        globals()["TELEMETRY_MENU_GROUPING"] = user_cfg.get("telemetry_menu_grouping", True)
        globals()["IGNORED_USER_GROUP_IDS"] = user_cfg.get("ignored_user_group_ids", ["000000"])
        globals()["IGNORED_USER_IDS"] = user_cfg.get("ignored_user_ids", ["000000"])
        globals()["IGNORED_USER_LOGINS"] = user_cfg.get("ignored_user_logins", ["ADMINISTRADOR", "ADMIN"])
        globals()["TIER3_MAJORITY_DEPT_RATIO"] = user_cfg.get("tier3_majority_dept_ratio", 0.90)
        globals()["LINK_NEGATION_GROUP"] = user_cfg.get("link_negation_group", True)
        globals()["EMPRESA_NAME"] = user_cfg.get("empresa_name", "")
        globals()["LLM_API_KEY"] = user_cfg.get("llm_api_key", "")
        globals()["LLM_BASE_URL"] = user_cfg.get("llm_base_url", "https://openrouter.ai/api/v1")
        globals()["LLM_MODEL"] = user_cfg.get("llm_model", "openai/gpt-4o-mini")
        globals()["FILE_LOGGING_ENABLED"] = user_cfg.get("file_logging_enabled", True)
        globals()["LOG_DIR"] = user_cfg.get("log_dir", os.path.join(OUTPUT_DIR, "logs"))
        api_cfg = user_cfg.get("api", {})
        if api_cfg:
            API_CONFIG.update(api_cfg)
        _sync_organizational_privileges_config()
    except Exception as exc:
        message = f"{CONFIG_USER_PATH}: {exc}"
        globals()["CONFIG_LOAD_ERROR"] = message
        print(
            f"[AVISO] Nao foi possivel ler a configuracao salva ({message}). "
            "Usando valores padrao; revise o arquivo ou salve novamente pelo menu de Parametrizacao.",
            file=sys.stderr,
        )
        _apply_env_secrets()
        return False
    _apply_env_secrets()
    return True


def _sync_organizational_privileges_config():
    try:
        import src.organizational_privileges as org_priv
        org_priv.CLUSTER_SIMILARITY_THRESHOLD = CLUSTER_SIMILARITY_THRESHOLD
        org_priv.MIN_CLUSTER_SIZE = MIN_CLUSTER_SIZE
        org_priv.TIER3_MAJORITY_DEPT_RATIO = TIER3_MAJORITY_DEPT_RATIO
    except ImportError:
        # Durante a importacao inicial o modulo ainda nao existe; ele le os valores ao carregar.
        pass


def save_user_config():
    def _secret(name, value):
        return "" if _env_secret(name) is not None else value

    data = {
        "db": {
            **{k: DB_CONFIG[k] for k in ("server", "database", "username", "driver")},
            "password": _secret("db_password", DB_CONFIG["password"]),
        },
        "privilege_mode": PRIVILEGE_MODE,
        "ignore_single_user_departments": IGNORE_SINGLE_USER_DEPARTMENTS,
        "cluster_similarity_threshold": CLUSTER_SIMILARITY_THRESHOLD,
        "min_cluster_size": MIN_CLUSTER_SIZE,
        "llm_min_routine_users": LLM_MIN_ROUTINE_USERS,
        "llm_min_routine_users_telemetry": LLM_MIN_ROUTINE_USERS_TELEMETRY,
        "telemetry_menu_grouping": TELEMETRY_MENU_GROUPING,
        "ignored_user_group_ids": [str(g).strip() for g in IGNORED_USER_GROUP_IDS if str(g).strip()],
        "ignored_user_ids": [str(u).strip() for u in IGNORED_USER_IDS if str(u).strip()],
        "ignored_user_logins": [str(l).strip() for l in IGNORED_USER_LOGINS if str(l).strip()],
        "tier3_majority_dept_ratio": TIER3_MAJORITY_DEPT_RATIO,
        "link_negation_group": LINK_NEGATION_GROUP,
        "empresa_name": EMPRESA_NAME,
        "llm_api_key": _secret("llm_api_key", LLM_API_KEY),
        "llm_base_url": LLM_BASE_URL,
        "llm_model": LLM_MODEL,
        "file_logging_enabled": FILE_LOGGING_ENABLED,
        "log_dir": LOG_DIR,
        "api": {
            "enabled": API_CONFIG["enabled"],
            "base_url": API_CONFIG["base_url"],
            "api_username": API_CONFIG["api_username"],
            "api_password": _secret("api_password", API_CONFIG["api_password"]),
            "bearer_token": _secret("api_bearer_token", API_CONFIG["bearer_token"]),
            "tenant_id": API_CONFIG["tenant_id"],
            "erp_database": API_CONFIG["erp_database"],
            "erp_module": API_CONFIG["erp_module"],
            "verify_ssl": API_CONFIG["verify_ssl"],
            "timeout": API_CONFIG["timeout"],
        },
    }
    if CONFIG_LOAD_ERROR and os.path.exists(CONFIG_USER_PATH):
        # Preserva o arquivo que nao pode ser lido antes de sobrescreve-lo com os padroes.
        backup_path = CONFIG_USER_PATH + ".bak"
        try:
            os.replace(CONFIG_USER_PATH, backup_path)
        except OSError:
            pass
        globals()["CONFIG_LOAD_ERROR"] = None
    with open(CONFIG_USER_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def department_min_users():
    return 2 if IGNORE_SINGLE_USER_DEPARTMENTS else 1

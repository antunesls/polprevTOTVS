# polprevTOTVS

**Mapeador de Acessos e Privilégios — Protheus**

Ferramenta para mapear os acessos de um usuário do Protheus ERP, listando menus, rotinas, funcionalidades de browse e privilégios configurados. Gera relatório JSON, script SQL para criação de regras e dashboard HTML interativo.

---

## Funcionalidades

| Opção | Descrição |
|-------|-----------|
| **1. Mapear acessos** | Conecta ao banco, descobre a estrutura das tabelas, mapeia menus, rotinas e funcionalidades do usuário. Gera `output/{login}_access.json` |
| **2. Mapear + Privilégios** | Além do mapeamento, gera script SQL para criar um novo grupo de privilégios (`SYS_RULES`) baseado nos acessos do usuário. Gera `output/{login}_privileges.sql` |
| **3. Mapear + Dashboard** | Mapeia e gera dashboard HTML com gráficos, árvore de menu e tabela pesquisável. Gera `output/dashboard.html` |
| **4. Menu canônico por módulo** | Gera SQL para criar um menu único por módulo em `MPMENU_*` com todas as rotinas do módulo e vincular usuários em `SYS_USR_MODULE`. Gera `output/canonical_menus.sql` |
| **Wizard > Privilégios de relatórios** | Dentro do wizard principal, gera ou atualiza privilégios `REL_<módulo>` por domínio de relatório (`CTB`, `FIN`, `MAT`...), usando relatórios em pasta "Relatórios" ou prefixo com 4ª letra `R`. A geração é módulo-wide e vincula os usuários que possuem relatórios daquele domínio. Gera `output/relatorios_privileges.sql` |
| **Ferramentas > Analisar telemetria** | Confronta o uso real de rotinas coletado em métricas Prometheus com o JSON exportado de usuários/acessos. Gera relatório estatístico (média/mediana/percentis/Gini/Pareto) segregado por departamento e usuário, em `output/telemetry_analysis.json` e `output/telemetry_analysis.html` |

### Destaques do mapeamento

- **Módulos**: apenas módulos com `USR_ACESSO = 'T'` (permitidos)
- **Rotinas**: apenas itens ativos (`I_STATUS = '1'`) com função associada
- **Funcionalidades de Browse**: parse do `I_ACCESS` (10 posições) e cross-reference com `RL__MENUOPER` do `SYS_RULES_FEATURES`
- **Overrides de perfil**: leitura do `MP_SYSTEM_PROFILE` (ACBROWSE) para bloqueios por usuário — pastas com status `D` desabilitam toda a subárvore
- **Privilégios**: mapeamento de regras por grupo (`SYS_RULES_GRP_RULES`) e por usuário (`SYS_RULES_USR_RULES`)
- **Acesso efetivo**: o relatório separa rotina presente no menu de rotina efetivamente liberada, considerando privilégio explícito, Grupo Default e bloqueios por `ACBROWSE`
- **Códigos SYS_USR_ACCESS**: o relatório lista os códigos ativos do usuário em `SYS_USR_ACCESS` quando a tabela existir, usando `USR_ACESSO = 'T'`

### Semântica do relatório

- `menus` e `routines_summary` continuam mostrando a estrutura encontrada para o usuário.
- `in_menu = true` indica apenas que a rotina foi localizada em algum menu vinculado ao usuário.
- `effective_access` indica a decisão final de acesso da rotina:
  - `PERMITIDO`
  - `NEGADO`
  - `NAO_PERMITIDO`
  - `SEM_REGRA`
- `decision_source` identifica a regra que venceu a consolidação.
- `denial_reason` explica o motivo principal quando a rotina não está liberada, por exemplo `GROUP_DEFAULT`, `NO_EXPLICIT_RULE` ou `ACBROWSE`.
- Quando o usuário pertence ao `Grupo Default` (`*`), rotinas sem privilégio explícito passam a ser tratadas como `NAO_PERMITIDO`.
- `access_codes` lista os códigos ativos de `SYS_USR_ACCESS` para diagnóstico operacional do usuário.
- `SYS_USR_ACCESS` ainda nao altera o `effective_access` de rotina. Ele permanece como camada diagnóstica separada, porque seus códigos representam permissões sistêmicas e não a matriz de privilégio por rotina/menu.

### Fontes do acesso

- **Acesso efetivo por rotina**: determinado pela consolidacao entre menu, `SYS_RULES*`, grupos, `Grupo Default` e bloqueios de `ACBROWSE`.
- **Acesso sistêmico do usuário**: representado por códigos ativos em `SYS_USR_ACCESS`, como permissões operacionais do cadastro do usuário.
- Esses dois conceitos aparecem no mesmo relatório, mas não se substituem:
  - `effective_access` responde se a rotina ficou liberada ou não.
  - `access_codes` responde quais códigos sistêmicos estão ativos para o usuário.

### Analise de telemetria

A ferramenta pode confrontar um arquivo de telemetria de rotinas com o export offline de usuarios/acessos. Por padrao e usado o arquivo de telemetria mais recente em `output/` (`telemetria_*.json`, `metrics_*.json` ou `metrics.json`); apesar da extensao, o conteudo segue o formato Prometheus text.

Entradas padrao:

- Telemetria (`output/telemetria_*.json`, `output/metrics_*.json` ou `output/metrics.json`, o mais recente): metricas `protheus_routine_calls_total` e `protheus_routine_user_calls_total`.
- Export (`output/JSON_*.json` ou `output/export.json`, o mais recente): export das tabelas Protheus para montar os acessos efetivos dos usuarios.

Saidas geradas:

- `output/telemetry_analysis.json`: dados estruturados da analise.
- `output/telemetry_analysis.html`: dashboard interativo com graficos, estatisticas e segregacao por departamento e usuario.

A lista `unused_allowed_routines` indica rotinas com acesso efetivo mapeado, mas sem uso na telemetria, servindo como candidata a descarte na criacao de novas regras. A lista `used_without_effective_access` mostra usuarios que executaram rotinas sem permissao efetiva correspondente no mapeamento, servindo como ponto de auditoria.

### Relatorio estatistico e segregado (departamento x usuario)

Alem das listas de auditoria, a analise gera um bloco `statistics` no JSON e secoes visuais no HTML com:

- **Estatisticas descritivas** de chamadas por rotina e por usuario: media, mediana, desvio padrao, variancia, minimo, maximo e percentis P25/P75/P90/P95/P99.
- **Indices de concentracao**: coeficiente de Gini, indice Herfindahl-Hirschman (HHI) e curva de Pareto (participacao dos top 20% de rotinas/usuarios).
- **Segregacao por departamento** (`by_department`): total de chamadas, participacao no total, usuarios ativos, rotinas e modulos distintos, media/mediana de chamadas por usuario, top rotinas e top usuarios por departamento.
- **Segregacao por usuario** (`by_user`): ranking por chamadas com depto, rotinas/modulos distintos, rotina mais usada, concentracao no top-5 e perfil de uso (pesado / medio / leve, por percentil).
- **Agregacao por modulo** (`by_module`) e **matriz departamento x modulo** (`cross_department_module`).
- **Histograma de usuarios por faixa de chamadas** (`usage_histogram`) e lista `unknown_users` com logins da telemetria nao encontrados no export (agrupados como "NAO MAPEADO").

O dashboard HTML embute o Chart.js (arquivo `src/assets/chart.umd.min.js`) para funcionar offline, com filtro interativo por departamento e busca por usuario. Se o asset local estiver ausente na geracao, o HTML cai para o Chart.js via CDN.

Quando existir um arquivo de telemetria em `output/` (mesma regra de busca acima), a criacao de regras e privilegios passa a usar a telemetria como filtro ativo: rotinas sem chamadas na telemetria sao removidas dos scripts de regras (`SYS_RULES_FEATURES` e `SYS_RULES_TRANSACT`) e dos calculos organizacionais de Tiers. O corte padrao e `min_calls = 1`, ou seja, uma rotina precisa ter pelo menos uma chamada registrada para entrar em nova regra.

### Geracao de privilegios somente por telemetria

Alem do filtro, o Wizard de Mapeamento (opcao 1) oferece na etapa **Fonte das rotinas** a escolha entre:

- `M` — **Menu atribuido** (comportamento padrao): as rotinas vem do menu/perfis atribuidos ao usuario, e a telemetria apenas filtra rotinas sem uso.
- `T` — **Somente telemetria**: a lista de rotinas de cada usuario e construida a partir do uso real registrado nas metricas (`protheus_routine_user_calls_total`), sem consultar o menu atribuido. O arquivo de metricas e perguntado em seguida (default: o arquivo de telemetria mais recente em `output/`).

Na fonte `T`, cada rotina usada pelo usuario (corte fixo `min_calls = 1`) entra no report com `effective_access = PERMITIDO` (o uso real e a evidencia do acesso) e as features sao resolvidas assim:

1. **Regras existentes**: se a rotina ja consta em `SYS_RULES_FEATURES` de uma regra existente, as features (nome, `access_raw`, `menu_oper`) sao reaproveitadas da regra.
2. **Fallback padrao**: sem regra existente, sao sintetizadas as 10 operacoes padrao de browse (`Pesquisar`, `Visualizar`, `Incluir`, `Alterar`, `Excluir`, `Cod.Barra`, `Copiar`, `Retornar`, `Prep.Doc.Saida`, `Extra`) com acesso permitido (`access_raw = 1`, `menu_oper = 1..10`).

O report sintetico mantem o mesmo contrato do mapeamento por menu (`user_id`, `user_depto`, `routines_summary` etc.), portanto toda a cadeia seguinte e preservada: regras `A00001+`, `SYS_RULES_FEATURES`, `SYS_RULES_TRANSACT`, grupo de negacao `*`, modo organizacional com Tiers 1-4 e funcionamento offline. Descricoes de rotina sao buscadas globalmente em `MPMENU_I18N` (qualquer menu que contenha a funcao) com fallback para `SYS_RULES_TRANSACT.RL__DESROT`.

### Relatorios (autoridade exclusiva dos MENUS)

Relatorios sao definidos **somente pelos menus** (pasta "Relatorios" OU prefixo `xxxR*`), nunca pela telemetria. Em toda geracao organizacional — e no modo per_user com fonte telemetria — os relatorios **nao entram nos Tiers nem no SQL individual**: sao extraidos e consolidados automaticamente em regras `REL_<modulo>` (`ReportPrivilegeGenerator`): somente `SYS_RULES_TRANSACT` com acesso `1`, sem matriz de features, com vinculos `SYS_RULES_USR_RULES` por usuario.

- **Fluxo por menu (fonte M)**: a extracao e implicita; `relatorios_privileges.sql` e sempre gerado a partir dos menus, e os relatorios ficam fora dos Tiers/dashboards.
- **Fluxo por telemetria (fonte T)**: no mesmo run, os menus de todos os usuarios sao mapeados para montar o catalogo de relatorios; esse catalogo poda os relatorios dos reports de telemetria e alimenta o `relatorios_privileges.sql` (modulo-wide). Nenhum relatorio e derivado do uso telemetrico.
- **`Camadas → 2. Gerar SQL organizacional`**: mesma extracao implicita (relatorios fora dos Tiers + `REL_<modulo>`).
- O JSON de acesso (`<login>_access.json`) permanece com o conteudo integral (auditoria), incluindo os relatorios.

Limitacoes da fonte `T`:

- **Menu canonico** fica desabilitado (exige mapeamento por menu); dashboards sao gerados sem arvore de menus.
- Relatorios exigem mapeamento de menus no proprio run (mais lento); sem isso, a rotina usada na telemetria mas nao presente em menu nao e classificada como relatorio.
- Usuarios sem uso registrado na telemetria sao ignorados (nao geram regra), e logins da telemetria inexistentes no banco sao reportados e descartados.
- No modo organizacional, a geracao com fonte `T` usa sempre o escopo completo (todos os usuarios com uso registrado); os escopos usuario/departamento do admin permanecem baseados em menu.

---

## Modo Organizacional (Camadas / Tiers 1-4)

No modo `organizational_layer`, em vez de uma regra por usuario, o sistema organiza os privilegios em **4 camadas**:

| Tier | Descricao | Regra gerada |
|------|-----------|--------------|
| **Tier 1** | Rotinas comuns a TODOS os usuarios | `P_<empresa>` |
| **Tier 2** | Rotinas comuns por departamento | `P_<departamento>` |
| **Tier 3** | Conjuntos funcionais cross-departamento | `P_CJ_<dominio>` / `P_PF_<depto>_NN` |
| **Tier 4** | Rotinas exclusivas por usuario | `P_US_<login>` |

O script de saida e `output/<empresa>_organizacional.sql` e inclui `INSERT`s em `SYS_RULES`, `SYS_RULES_FEATURES`, `SYS_RULES_TRANSACT` e `SYS_RULES_USR_RULES`.

### Regras aplicadas na construcao dos Tiers

- **Exclusao de administradores**: usuarios cujo `user_id` esteja em `IGNORED_USER_IDS` (padrao `000000`), cujo login esteja em `IGNORED_USER_LOGINS` (padrao `ADMINISTRADOR`, `ADMIN`) ou que pertencam a um grupo em `IGNORED_USER_GROUP_IDS` sao removidos da analise (nao entram em nenhum Tier nem no prompt da LLM).
- **Tier 3 apenas para rotinas com > 5 usuarios**: rotina usada por 5 ou menos usuarios e rebaixada para o Tier 4 (individual) de cada usuario que a possui. O corte (`TIER3_MIN_ROUTINE_USERS = 6`) e fixo.
- **Promocao por departamento dominante**: se um conjunto do Tier 3 tiver uma proporcao de membros de um mesmo departamento >= `TIER3_MAJORITY_DEPT_RATIO` (padrao `0.90`, configuravel no menu), as rotinas do conjunto sobem para o privilegio do departamento (Tier 2); a minoria (de outros departamentos) recebe a rotina no Tier 4.
- **Consolidacao de conjuntos com membros identicos**: conjuntos do Tier 3 que compartilham exatamente os mesmos membros sao fundidos em um unico conjunto (nome `P_CJ_<departamento dominante>`), unindo as rotinas.
- **Reuso exato de regras existentes**: um conjunto so reaproveita o nome de uma regra ja existente em `SYS_RULES` quando o conjunto de rotinas e EXATAMENTE igual ao da regra (regras com rotinas extras — superset — nao sao reaproveitadas, evitando herdar nomes/camadas alheios). Permissoes sao reaproveitadas quando a regra cobre as necessarias.
- **Grupo pequeno do mesmo departamento**: rotinas residuais usadas por 2 a 5 usuarios que pertencem TODOS ao mesmo departamento sao promovidas a um conjunto compartilhado `P_CJ_<departamento>` (ex.: `P_CJ_QUALIDADE`) em vez de replicadas em N regras individuais `P_US_*`. Esses conjuntos nao sobem para o Tier 2 (evita conceder a rotina a usuarios do departamento que nao a usam).
- **Poda por cobertura vinculada**: antes de gerar um privilegio exclusivo (Tier 4) ou promover rotinas compartilhadas a conjuntos do Tier 3, rotinas que o usuario JA possui por uma regra a qual esta vinculado (direta via `SYS_RULES_USR_RULES` ou por grupo via `SYS_RULES_GRP_RULES` + `SYS_USR_GROUPS`) sao descartadas, evitando privilegios redundantes.
- **Grupo de negacao `*`**: quando `LINK_NEGATION_GROUP` esta habilitado (padrao `True`), o script vincula os usuarios mantidos ao grupo de negacao `*` em `SYS_USR_GROUPS` (negacao por padrao). O grupo `*` ja existe no padrao do Protheus; apenas os vinculos sao gerados, de forma idempotente (`IF NOT EXISTS`).

---

## Arquitetura

```
polprevTOTVS/
├── run.py                          # CLI principal (menu interativo, ASCII art, spinner)
├── polprevTOTVS.ps1                # Script PowerShell para setup (venv + execução)
├── requirements.txt                # pyodbc, requests (versões com limite superior)
├── requirements-dev.txt            # + pytest (para rodar os testes)
├── config_user.json                # (gerado) Configurações persistidas pelo menu
├── src/
│   ├── config.py                   # DB_CONFIG, SCHEMA_TABLES, OUTPUT_DIR e parâmetros
│   ├── sql_utils.py                # Escape SQL, transação (XACT_ABORT), trava de IDs, sequência de regras
│   ├── html_utils.py               # JSON seguro para embutir em <script>
│   ├── cli/ui.py                   # Cores, banner, spinner e mensagens do terminal
│   ├── database.py                 # Conexão MSSQL, fetch_dicts, fetch_all
│   ├── discovery.py                # Descoberta de colunas via INFORMATION_SCHEMA
│   ├── user_mapper.py              # Mapeamento principal (menus, rotinas, privilégios, ACBROWSE)
│   ├── privilege_generator.py      # Geração de script SQL para SYS_RULES (per_user + grupo de negação)
│   ├── report_privilege_generator.py # Geração de privilégios REL_<módulo> para relatórios
│   ├── organizational_privileges.py# Geração do SQL por camadas (Tiers 1-4)
│   ├── tier3.py                    # Lógica dos conjuntos funcionais / perfis / tier4
│   ├── consolidated_inventory.py   # Inventário consolidado de regras (delta / admin)
│   ├── llm_categorizer.py          # Sugestão de conjuntos funcionais e aliases de depto via LLM
│   ├── menu_generator.py           # Geração de menu canônico por módulo e vínculos
│   ├── dashboard.py                # Geração de dashboard HTML (Chart.js)
│   ├── html_report.py              # Dashboard interativo de clusters (Tiers)
│   ├── html_admin.py               # Admin Panel do inventário consolidado
│   ├── department_validation_report.py # Relatório HTML por departamento
│   ├── data_exporter.py            # Export das tabelas para JSON (modo offline)
│   ├── data_importer.py            # Import do JSON exportado (modo offline)
│   ├── telemetry_analyzer.py       # Análise de telemetria de rotinas
│   ├── telemetry_statistics.py     # Estatísticas e agregações por depto/usuário
│   ├── assets/                     # Chart.js vendored (HTML offline)
│   ├── api_validator.py            # Validação/saneamento via API do Protheus
│   ├── file_logger.py              # Logging em arquivo
│   └── diagnose_columns.py         # Diagnóstico de colunas vs candidatos
├── tests/                          # Testes unitários (unittest/pytest)
├── tools/                          # Utilitários manuais e scripts auxiliares
│   ├── analyze_acbrowse.py         # Inspeção ad hoc de overrides ACBROWSE
│   ├── check_disabled.py           # Checagem pontual de permissões em relatório JSON
│   └── gen_dab_config.py           # Geração manual de config do Data API Builder
└── output/                         # (gerado) Relatórios e dashboard
    ├── {login}_access.json
    ├── {login}_privileges.sql
    ├── {empresa}_organizacional.sql
    ├── dashboard.html
    └── departamentos/*.html
```

---

## Tabelas utilizadas

| # | Tabela | Descrição | Uso no projeto |
|---|--------|-----------|----------------|
| 1 | `SYS_USR` | Usuários do sistema | Buscar usuário por `USR_CODIGO`, obter `USR_ID` |
| 2 | `SYS_USR_MODULE` | Módulos/menus atribuídos ao usuário | Filtrar por `USR_ACESSO = 'T'` para obter módulos permitidos; `USR_MODULO` → `M_MODULE` |
| 3 | `SYS_USR_ACCESS` | Códigos de acesso por usuário | Diagnóstico dos códigos ativos (`USR_CODACESSO`) com `USR_ACESSO = 'T'`; não altera `effective_access` |
| 4 | `SYS_USR_GROUPS` | Associação usuário → grupo | Obter `USR_GRUPO` para buscar privilégios do grupo |
| 5 | `SYS_GRP_GROUP` | Grupos de usuários | Nome do grupo (`GR__NOME`) via `GR__ID` |
| 6 | `SYS_RULES` | Regras de privilégio | `RL__CODIGO` (nome), `RL__DESCRI` (descrição) |
| 7 | `SYS_RULES_FEATURES` | Funcionalidades por rotina | `RL__MENUOPER` (nº da operação), `RL__DESMDEF` (nome da feature), `RL__ACESSO` (1=permitido, 3=negado), `RL__MENUDEF` (função interna) |
| 8 | `SYS_RULES_BUTTONS` | Botões das regras | Não usado ativamente no mapeamento |
| 9 | `SYS_RULES_GRP_RULES` | Associação grupo → regra | `GROUP_ID` → `GR__RL_ID` |
| 10 | `SYS_RULES_USR_RULES` | Associação usuário → regra | `USER_ID` → `USR_RL_ID` |
| 11 | `MPMENU_MENU` | Menus do sistema | `M_ID`, `M_NAME`, `M_MODULE` — join com `USR_MODULO` |
| 12 | `MPMENU_ITEM` | Itens de menu | `I_TP_MENU` (1=pasta, 2=browse), `I_ACCESS` (10 posições de features), `I_STATUS` (1=ativo), `I_ID_FUNC` → `F_ID` |
| 13 | `MPMENU_FUNCTION` | Funções/rotinas | `F_ID` → `F_FUNCTION` (ex: MATA010) |
| 14 | `MPMENU_I18N` | Descrições internacionalizadas | `N_DESC` (descrição), `N_LANG` (idioma), `N_PAREN_ID` → `I_ID` |
| 15 | `MP_SYSTEM_PROFILE` | Perfil do sistema | `P_TYPE = 'ACBROWSE'` — overrides de funcionalidades por usuário em `P_DEFS` (binário) |

### Menu canônico por módulo

- O wizard pode gerar um **menu único por módulo** (`<MODULO>_CANONICO`) contendo todas as rotinas encontradas naquele módulo.
- A estrutura segue a dos menus personalizados do Protheus (`M_DEFAULT = '2'`):
  - `MPMENU_MENU` com o **número** do módulo em `M_MODULE` (lido de `SYS_USR_MODULE`/`MPMENU_MENU`; módulo sem número conhecido fica fora do script, com aviso);
  - uma pasta raiz (`I_TP_MENU = '1'`, `I_FATHER = M_ID`) e as rotinas dentro dela (`I_TP_MENU = '2'`);
  - traduções em `MPMENU_I18N` (`N_PAREN_TP` 1 = menu, 2 = item; idiomas 1/2/3);
  - atributos de cada rotina (`I_TYPE`, `I_ACCESS`, `I_OWNER`, `I_TABLES`, `I_RESNAME`) e as traduções em espanhol/inglês copiados do item padrão que já chama a mesma função; funções inexistentes são criadas em `MPMENU_FUNCTION`.
- Os vínculos em `SYS_USR_MODULE` (`USR_ARQMENU` aponta para o menu) podem ser gerados em dois modos:
  - `substituir`: quem já tem o módulo passa a usar o menu canônico; quem não tem ganha o módulo
  - `adicionar`: mantém o menu atual de quem já tem o módulo e só adiciona o módulo a quem não tem
- O rollback volta cada usuário ao menu que tinha na geração (lido do banco) e apaga o menu criado.
- **Valide numa base de teste**: abra o menu gerado no Configurador antes de usar em produção. Os scripts não recalculam os campos `*_CHKSUM` das tabelas do Protheus.
- A exibição final das rotinas continua sendo controlada por privilégios (`SYS_RULES*`) e pelo perfil `ACBROWSE`.

### Colunas principais por tabela

**SYS_USR:** `USR_ID`, `USR_CODIGO`, `USR_NOME`, `D_E_L_E_T_`, `R_E_C_N_O_`

**SYS_USR_MODULE:** `USR_ID`, `USR_ACESSO`, `USR_MODULO` (número), `USR_CODMOD` (ex.: SIGACOM), `USR_NIVEL`, `USR_ARQMENU` (menu usado), `D_E_L_E_T_`

**SYS_USR_GROUPS:** `USR_ID`, `USR_GRUPO`, `D_E_L_E_T_`

**SYS_GRP_GROUP:** `GR__ID`, `GR__NOME`, `GR__CODIGO`

**SYS_RULES:** `RL__ID`, `RL__CODIGO`, `RL__DESCRI`

**SYS_RULES_FEATURES:** `RL__ID`, `RL__ROTINA`, `RL__ITEM`, `RL__ACESSO`, `RL__MENUOPER`, `RL__DESMDEF`, `RL__MENUDEF`

**SYS_RULES_GRP_RULES:** `GROUP_ID`, `GR__RL_ID`

**SYS_RULES_USR_RULES:** `USER_ID`, `USR_RL_ID`

**MPMENU_MENU:** `M_ID`, `M_NAME`, `M_MODULE`

**MPMENU_ITEM:** `I_ID`, `I_ID_MENU`, `I_FATHER`, `I_ID_FUNC`, `I_TP_MENU`, `I_ACCESS`, `I_STATUS`

**MPMENU_FUNCTION:** `F_ID`, `F_FUNCTION`

**MPMENU_I18N:** `N_PAREN_TP`, `N_PAREN_ID`, `N_LANG`, `N_DESC`

**MP_SYSTEM_PROFILE:** `P_NAME`, `P_PROG`, `P_TASK`, `P_TYPE`, `P_DEFS` (varbinary)

---

## Fluxo de mapeamento

```
┌──────────────────────────────────────────────────┐
│ 1. find_user(login)                              │
│    └─ SELECT USR_ID, USR_CODIGO FROM SYS_USR     │
│       WHERE USR_CODIGO = ?                       │
├──────────────────────────────────────────────────┤
│ 2. map_menu_modules(user_id)                     │
│    └─ SELECT USR_MODULO FROM SYS_USR_MODULE      │
│       WHERE USR_ID = ? AND USR_ACESSO = 'T'      │
├──────────────────────────────────────────────────┤
│ 3. map_menu_tree(menu_ids)                       │
│    └─ SELECT M_ID, M_NAME FROM MPMENU_MENU       │
│       WHERE M_MODULE IN (?)                      │
│    └─ _map_menu_items (MPMENU_ITEM +             │
│       MPMENU_FUNCTION + MPMENU_I18N)             │
│       └─ I_ACCESS → browse_features              │
├──────────────────────────────────────────────────┤
│ 4. map_user_groups(user_id)                      │
│    └─ SYS_USR_GROUPS → SYS_GRP_GROUP             │
├──────────────────────────────────────────────────┤
│ 5. map_group_privileges +                        │
│    map_user_privileges_direct                    │
│    └─ SYS_RULES_GRP_RULES → SYS_RULES →          │
│       SYS_RULES_FEATURES (RL__MENUOPER)           │
├──────────────────────────────────────────────────┤
│ 6. map_system_profile(user_id)                   │
│    └─ MP_SYSTEM_PROFILE (P_TYPE='ACBROWSE')     │
│       └─ Parse P_DEFS binário                    │
│       └─ D/E → status de pastas                  │
│       └─ "xxx xxxxxx" → override de features    │
├──────────────────────────────────────────────────┤
│ 7. Consolidar → routines_summary                 │
│    └─ I_ACCESS ∩ ACBROWSE ∩ RL__MENUOPER        │
│    └─ browse_permissions[] por rotina            │
│    └─ disabled_by_acbrowse flag                  │
└──────────────────────────────────────────────────┘
```

---

## Funcionalidades de Browse

As 10 posições do `I_ACCESS` correspondem às operações do menu (ordem de exibição padrão Protheus):

| Pos | OP | Nome padrão |
|-----|-----|-------------|
| 0 | 1 | Pesquisar |
| 1 | 2 | Visualizar |
| 2 | 3 | Incluir |
| 3 | 4 | Alterar |
| 4 | 5 | Excluir |
| 5 | 6 | Cod.Barra |
| 6 | 7 | Copiar |
| 7 | 8 | Retornar |
| 8 | 9 | Prep.Doc.Saida |
| 9 | 10 | Extra |

- `x` = disponível, ` ` (espaço) = indisponível
- O `RL__MENUOPER` em `SYS_RULES_FEATURES` faz o link numérico: `RL__MENUOPER = pos + 1`
- Overrides do `MP_SYSTEM_PROFILE` (ACBROWSE) sobrescrevem o `I_ACCESS` por usuário

---

## Dashboard HTML

O dashboard (`output/dashboard.html`) é autocontido e inclui:

- **6 KPI cards**: Menus, Rotinas, Rotinas Permitidas, Grupos, Bloqueadas, Códigos ativos
- **Gráfico de barras**: Top 15 prefixos de função (MATA, COMS, etc.)
- **Gráfico doughnut**: Acessíveis vs Bloqueadas (Perfil)
- **Árvore de menu**: Hierarquia colapsável com `father_id`
- **Tabela pesquisável**: 146 rotinas com Status, Privilégio e Browse OPs
- **Tema escuro**: Estilo GitHub Dark

## Relatorio por Departamento

O fluxo organizacional tambem gera relatorios HTML prontos para impressao/PDF em:

- `output/departamentos/{DEPARTAMENTO}.html`

Cada arquivo contem:

- 1 departamento por arquivo
- 1 pagina por usuario
- rotinas explicitamente `PERMITIDO`
- para usuarios fora do `Grupo Default`, tambem inclui rotinas em `SEM_REGRA` quando estiverem no menu e sem bloqueio por `ACBROWSE`, refletindo o modelo tradicional de negacao por excecao
- grupos e codigos ativos de `SYS_USR_ACCESS`

Para exportar em PDF, abra o HTML do departamento desejado no navegador e use `Ctrl+P` > `Salvar como PDF`.

---

## Como executar

```powershell
# Via PowerShell (cria .venv, instala dependências)
.\polprevTOTVS.ps1

# Ou manualmente
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py

# Testes
pip install -r requirements-dev.txt
python -m pytest -q
```

### Testes de integração com SQL Server

`tests/test_sqlserver_integration.py` executa os scripts gerados (e os rollbacks) num SQL Server de verdade. O teste cria um banco descartável `polprev_it_<aleatório>` com a estrutura das tabelas do Protheus (tipos, defaults, `R_E_C_N_O_` identity, índices únicos) e o apaga no final. **Nunca usa o banco do `config_user.json`.** Ele só roda quando `POLPREV_IT_SERVER` está definida:

```powershell
$env:POLPREV_IT_SERVER = "localhost"      # autenticação do Windows
# ou: $env:POLPREV_IT_UID = "sa"; $env:POLPREV_IT_PWD = "..."
python -m pytest -q tests/test_sqlserver_integration.py
```

No GitHub Actions, o job `sqlserver` sobe um SQL Server 2022 em container e roda esses testes a cada push.

### Menu interativo

```
╔════════════════════════════════════════════════════╗
║  1 │ Mapear acessos de usuarios (Wizard)           ║
║  2 │ Ferramentas (exportar/importar/limpar)        ║
║  3 │ Camadas organizacionais (modo organizacional) ║
║  4 │ Parametrizacao                                ║
║  5 │ Validacao API (Protheus)                      ║
║  6 │ Relatorio por departamento (modo organizacional)║
║  0 │ Sair                                          ║
╚════════════════════════════════════════════════════╝

Opcao: 1

Usuario [usr001]: ← ENTER para padrão ou digite outro
```

No modo `organizational_layer`, a opção `6` gera apenas os arquivos em `output/departamentos/`, sem depender do dashboard interativo.

---

## Pré-requisitos

- **Python** 3.10+ (testado em 3.10 e 3.14 no CI)
- **pyodbc** 5.0+
- **ODBC Driver 17 for SQL Server** (ou superior)
- **Banco Protheus** com as tabelas de sistema acessíveis
- **Credenciais** configuradas pelo menu de Parametrização (ou por variáveis de ambiente, ver abaixo)

---

## Configuração

As configurações ficam centralizadas em `src/config.py` (valores padrão) e são persistidas em `config_user.json` quando você usa a opção **Salvar configurações** no menu de Parametrização. O menu (opção `4`) permite editar tudo sem tocar em código, com descrição e exemplo para cada parâmetro.

Principais parâmetros:

| Parâmetro | Padrão | Descrição |
|-----------|--------|-----------|
| `DB_CONFIG` | `localhost/TOTVS_2510` | Conexão MSSQL (server, database, username, password, driver) |
| `PRIVILEGE_MODE` | `per_user` | `per_user` (uma regra por usuário) ou `organizational_layer` (Tiers 1-4) |
| `EMPRESA_NAME` | vazio | Nome da empresa (prefixo da regra geral `P_<empresa>`) |
| `LLM_API_KEY` / `LLM_MODEL` / `LLM_BASE_URL` | vazio | API de IA para gerar os conjuntos funcionais do Tier 3 |
| `CLUSTER_SIMILARITY_THRESHOLD` | `0.4` | Similaridade mínima (Jaccard) para agrupar usuários em um conjunto manual |
| `MIN_CLUSTER_SIZE` | `2` | Número mínimo de usuários para validar um conjunto |
| `IGNORE_SINGLE_USER_DEPARTMENTS` | `True` | Ignora departamentos com 1 único usuário no cálculo de rotinas comuns (Tier 2) |
| `IGNORED_USER_GROUP_IDS` | `["000000"]` | IDs de grupos cujos usuários saem da análise |
| `IGNORED_USER_IDS` | `["000000"]` | `user_id` do administrador mestre (removido da análise) |
| `IGNORED_USER_LOGINS` | `["ADMINISTRADOR", "ADMIN"]` | Logins de administrador (removidos da análise) |
| `TIER3_MAJORITY_DEPT_RATIO` | `0.90` | Proporção mínima de um depto para promover um Tier 3 ao Tier 2 |
| `LINK_NEGATION_GROUP` | `True` | Vincula os usuários mantidos ao grupo de negação `*` |
| `API_CONFIG` | desativado | Integração com a API do Protheus (base URL, usuário/senha/token, tenant, módulo, SSL, timeout) |
| `FILE_LOGGING_ENABLED` / `LOG_DIR` | `True` / `output/logs` | Gravação de logs em arquivo |

> **Nota:** `MP_SYSTEM_PROFILE` não está em `SCHEMA_TABLES` pois é consultada dinamicamente via SQL direto.

### Segredos por variável de ambiente

Senhas e chaves podem ficar fora do `config_user.json`. Quando a variável está definida, ela tem prioridade e o valor **não** é gravado no arquivo ao salvar:

| Variável | Substitui |
|----------|-----------|
| `POLPREV_DB_PASSWORD` | `DB_CONFIG["password"]` |
| `POLPREV_LLM_API_KEY` | `LLM_API_KEY` |
| `POLPREV_API_PASSWORD` | `API_CONFIG["api_password"]` |
| `POLPREV_API_BEARER_TOKEN` | `API_CONFIG["bearer_token"]` |

Se o `config_user.json` existir mas não puder ser lido (JSON inválido), o programa avisa na abertura e usa os valores padrão. Ao salvar de novo, o arquivo antigo é preservado em `config_user.json.bak`.

---

## Segurança dos scripts SQL gerados

Todos os scripts (`*_privileges.sql`, `*_organizacional.sql`, `relatorios_privileges.sql`, `canonical_menus.sql`, `*_delta.sql` e a prévia do Admin Panel) seguem as mesmas regras:

- **Transação atômica**: começam com `SET XACT_ABORT ON; BEGIN TRANSACTION;`. Qualquer erro (chave duplicada, valor truncado) desfaz o script inteiro em vez de gravar uma regra pela metade.
- **Trava de IDs**: os IDs novos (`A99999` em `SYS_RULES`, IDs numéricos de `MPMENU_*`) são calculados na geração. O script começa com um `IF EXISTS ... THROW` que aborta a execução se algum desses IDs já existir, por exemplo quando o banco mudou desde a geração ou o script já foi executado.
- **IDs distintos na mesma execução**: scripts gerados na mesma sessão (um por usuário no lote, organizacional + relatórios) reservam a sequência e não repetem IDs entre si.
- **Escape de texto**: aspas simples são duplicadas, também no SQL gerado pelo navegador. Quebras de linha em nomes não escapam dos comentários `--`.
- **Soft delete restrito**: a remoção de vínculo sempre filtra pela regra (`USR_RL_ID`) e, se informado, pelo usuário. Nunca remove todos os vínculos de um usuário.

### Script de desfazer (`*_rollback.sql`)

Cada script é gravado junto de um `<nome>_rollback.sql` (ex.: `usr001_privileges_rollback.sql`, `EMPRESA_organizacional_rollback.sql`, `canonical_menus_rollback.sql`). O rollback:

- **Apaga o que o script criou com ID novo**: regras novas com suas features, transações e vínculos, além de menus, itens, funções e traduções novos do menu canônico.
- **Confere o nome de cada ID antes de apagar**: se o ID não tiver mais o nome que o script gravou (por exemplo, quando o script original abortou porque o ID já era de outra regra), o rollback aborta sem apagar nada.
- **Não reverte sozinho** o que alterou dados que podiam existir antes. Isso inclui vínculos ao grupo `*`, complementos em regras existentes, soft deletes e o modo *replace* dos vínculos de menu, que apaga os vínculos anteriores. Esses casos aparecem no fim do arquivo como comandos **comentados**, para revisão manual.

Execute o rollback apenas se o script original tiver sido executado com sucesso.

### SQL a partir do Admin Panel

O botão **SQL** do Admin Panel gera uma prévia no navegador. Para o script final, salve o JSON (`regras_ajustadas.json`) e use **Ferramentas → 5. SQL das regras ajustadas (JSON)**. Esse fluxo:
- usa as colunas reais do banco;
- pega IDs livres;
- torna os complementos idempotentes (`IF NOT EXISTS` em vínculos e transacts);
- continua a numeração de `RL__ITEM` das regras existentes.

O resultado é gravado em `output/<empresa>_delta.sql`.

---

## Output

```
output/
├── usr001_access.json       # Relatório completo (rotinas, features, browse permissions)
├── usr001_privileges.sql    # Script SQL para criar regra no SYS_RULES
├── dashboard.html           # Dashboard gráfico interativo
├── relatorios_privileges.sql # Regras REL_<módulo> para relatórios
└── departamentos/
    ├── COMERCIAL.html       # Relatório por usuário pronto para impressão/PDF
    └── CONTROLADORIA.html
```

### Estrutura do JSON

```json
{
  "user": "usr001",
  "user_id": "000002",
  "total_menus": 1,
  "total_routines": 146,
  "groups": [],
  "menus": [{ "menu_id": "...", "menu_name": "SIGACOM", "items": [...] }],
  "routines_summary": [
    {
      "routine": "MATA010",
      "description": "Produtos",
      "menu_name": "SIGACOM",
      "in_menu": true,
      "has_explicit_privilege": false,
      "effective_access": "NAO_PERMITIDO",
      "decision_source": "GROUP_DEFAULT",
      "denial_reason": "GROUP_DEFAULT",
      "disabled_by_acbrowse": true,
      "browse_permissions": [
        { "pos": 0, "menu_oper": 1, "available": false, "features": [] },
        ...
      ]
    }
  ],
  "privileges_raw": {}
}
```

---

## Diagnóstico de colunas

O script `src/diagnose_columns.py` compara os candidatos de colunas do projeto com as colunas reais do banco, gerando relatório de matches/mismatches:

```powershell
python src/diagnose_columns.py
```

Relatório salvo em `output/diagnose_columns.json`.

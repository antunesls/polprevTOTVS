import tempfile
import unittest
from pathlib import Path


class DepartmentValidationReportTest(unittest.TestCase):
    def _build_reports(self):
        return [
            {
                "user": "joao",
                "user_name": "Joao da Silva",
                "user_depto": "COMERCIAL",
                "groups": [{"group_name": "VENDEDORES"}],
                "access_codes": [
                    {
                        "code": "112",
                        "enabled": True,
                        "name": "Gerar rel. no servidor",
                        "description": "Permite gerar relatorios no AppServer.",
                        "functions": ["Acesso generico para relatorios"],
                    },
                    {"code": "121", "enabled": True, "description": "Usa impressora no server"},
                ],
                "routines_summary": [
                    {
                        "routine": "MATA410",
                        "description": "Pedido de Venda",
                        "menu_name": "SIGAFAT",
                        "module": "FAT",
                        "effective_access": "PERMITIDO",
                        "features": {
                            "Visualizar": {"access": "PERMITIDO"},
                            "Alterar": {"access": "PERMITIDO"},
                        },
                    },
                    {
                        "routine": "MATA411",
                        "description": "Liberacao de Pedido",
                        "menu_name": "SIGAFAT",
                        "module": "FAT",
                        "effective_access": "NEGADO",
                        "features": {"Visualizar": {"access": "NEGADO"}},
                    },
                ],
            },
            {
                "user": "maria",
                "user_name": "Maria Souza",
                "user_depto": "COMERCIAL",
                "groups": [{"group_name": "VENDEDORES"}],
                "access_codes": [],
                "routines_summary": [
                    {
                        "routine": "MATA420",
                        "description": "Consulta de Clientes",
                        "menu_name": "SIGAFAT",
                        "module": "FAT",
                        "effective_access": "SEM_REGRA",
                        "features": {},
                    }
                ],
            },
            {
                "user": "ana",
                "user_name": "Ana Lima",
                "user_depto": "CONTROLADORIA",
                "groups": [],
                "access_codes": [],
                "routines_summary": [
                    {
                        "routine": "FINA050",
                        "description": "Contas a Pagar",
                        "menu_name": "SIGAFIN",
                        "module": "FIN",
                        "effective_access": "PERMITIDO",
                        "features": {"Visualizar": {"access": "PERMITIDO"}},
                    }
                ],
            },
        ]

    def test_generates_one_html_per_department_with_one_page_per_user(self):
        from src.department_validation_report import generate_department_validation_reports

        with tempfile.TemporaryDirectory() as tmpdir:
            paths = generate_department_validation_reports(self._build_reports(), tmpdir, "TESTE")

            self.assertEqual(sorted(Path(p).name for p in paths), ["COMERCIAL.html", "CONTROLADORIA.html"])

            comercial_html = Path(tmpdir, "COMERCIAL.html").read_text(encoding="utf-8")
            self.assertIn("Joao da Silva", comercial_html)
            self.assertIn("Maria Souza", comercial_html)
            self.assertIn("page-break-after: always", comercial_html)

    def test_lists_only_effectively_allowed_routines(self):
        from src.department_validation_report import generate_department_validation_reports

        with tempfile.TemporaryDirectory() as tmpdir:
            generate_department_validation_reports(self._build_reports(), tmpdir, "TESTE")
            html = Path(tmpdir, "COMERCIAL.html").read_text(encoding="utf-8")

        self.assertIn("MATA410", html)
        self.assertNotIn("MATA411", html)
        self.assertNotIn("MATA420", html)
        self.assertIn("Visualizar, Alterar", html)

    def test_sem_regra_user_without_group_default_is_listed_as_allowed(self):
        from src.department_validation_report import generate_department_validation_reports

        reports = [
            {
                "user": "cristia",
                "user_name": "Andrea Cristina Rocha Vieira",
                "user_depto": "COMPRAS",
                "groups": [{"group_name": "Alteracao de pedido"}],
                "access_codes": [],
                "routines_summary": [
                    {
                        "routine": "COMR015",
                        "description": "Aval. Fornecedor",
                        "menu_name": "COMPRAS_COMPRAS",
                        "module": "",
                        "in_menu": True,
                        "effective_access": "SEM_REGRA",
                        "disabled_by_acbrowse": False,
                        "browse_features": {
                            "Pesquisar": True,
                            "Visualizar": True,
                            "Incluir": False,
                            "Alterar": False,
                            "Excluir": False,
                            "Extra": True,
                        },
                        "features": {},
                    },
                    {
                        "routine": "MATA103",
                        "description": "Documento Entrada",
                        "menu_name": "COMPRAS_COMPRAS",
                        "module": "",
                        "in_menu": True,
                        "effective_access": "SEM_REGRA",
                        "disabled_by_acbrowse": False,
                        "browse_permissions": [
                            {"menu_oper": 1, "available": True},
                            {"menu_oper": 2, "available": True},
                            {"menu_oper": 3, "available": False},
                            {"menu_oper": 4, "available": False},
                            {"menu_oper": 5, "available": False},
                            {"menu_oper": 6, "available": True},
                            {"menu_oper": 7, "available": True},
                            {"menu_oper": 8, "available": True},
                            {"menu_oper": 9, "available": True},
                            {"menu_oper": 10, "available": True},
                        ],
                        "features": {},
                    },
                    {
                        "routine": "COMR016",
                        "description": "Bloqueada Perfil",
                        "menu_name": "COMPRAS_COMPRAS",
                        "module": "",
                        "in_menu": True,
                        "effective_access": "SEM_REGRA",
                        "disabled_by_acbrowse": True,
                        "features": {},
                    },
                ],
            }
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            generate_department_validation_reports(reports, tmpdir, "TESTE")
            html = Path(tmpdir, "COMPRAS.html").read_text(encoding="utf-8")

        self.assertIn("COMR015", html)
        self.assertIn("MATA103", html)
        self.assertNotIn("COMR016", html)
        self.assertIn("Acesso a rotina", html)
        self.assertIn("Pesquisar, Visualizar, Cod.Barra, Copiar, Retornar, Prep.Doc.Saida, Extra", html)
        self.assertNotIn("Documento Entrada</td><td>Pesquisar, Visualizar, Incluir", html)

    def test_renders_empty_message_for_user_without_allowed_routines(self):
        from src.department_validation_report import generate_department_validation_reports

        with tempfile.TemporaryDirectory() as tmpdir:
            generate_department_validation_reports(self._build_reports(), tmpdir, "TESTE")
            html = Path(tmpdir, "COMERCIAL.html").read_text(encoding="utf-8")

        self.assertIn("Nenhuma permissao liberada encontrada", html)

    def test_renders_access_codes_and_groups_for_user(self):
        from src.department_validation_report import generate_department_validation_reports

        with tempfile.TemporaryDirectory() as tmpdir:
            generate_department_validation_reports(self._build_reports(), tmpdir, "TESTE")
            html = Path(tmpdir, "COMERCIAL.html").read_text(encoding="utf-8")

        self.assertIn("VENDEDORES", html)
        self.assertIn("Codigos de acesso (SYS_USR_ACCESS)", html)
        self.assertIn("Acesso generico para relatorios", html)
        self.assertIn('<span class="access-code">112</span>', html)
        self.assertIn("Gerar rel. no servidor", html)
        self.assertIn('title="Permite gerar relatorios no AppServer."', html)
        self.assertIn("Outros", html)
        self.assertIn("Usa impressora no server", html)

    def test_renders_global_routine_search_support(self):
        from src.department_validation_report import generate_department_validation_reports

        with tempfile.TemporaryDirectory() as tmpdir:
            generate_department_validation_reports(self._build_reports(), tmpdir, "TESTE")
            html = Path(tmpdir, "COMERCIAL.html").read_text(encoding="utf-8")

        self.assertIn('id="routineSearch"', html)
        self.assertIn('placeholder="Buscar rotina ou descricao..."', html)
        self.assertIn('data-routine="MATA410"', html)
        self.assertIn('data-description="Pedido de Venda"', html)
        self.assertIn("normalizeSearch", html)
        self.assertIn("Nenhuma rotina encontrada para a busca", html)

    def test_renders_organizational_context_when_available(self):
        from src.department_validation_report import generate_department_validation_reports

        reports = self._build_reports()
        reports[0]["organizational_context"] = {
            "global_created_sets": ["P_CJ_CICLO_COMPRAS"],
            "reused_existing_rules": ["P_COMPRAS"],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            generate_department_validation_reports(reports, tmpdir, "TESTE")
            html = Path(tmpdir, "COMERCIAL.html").read_text(encoding="utf-8")

        self.assertIn("Contexto organizacional", html)
        self.assertIn("P_CJ_CICLO_COMPRAS", html)
        self.assertIn("P_COMPRAS", html)

    def test_generation_removes_stale_html_and_normalizes_department_file_names(self):
        from src.department_validation_report import generate_department_validation_reports

        reports = [
            {
                "user": "joao",
                "user_name": "Joao",
                "user_depto": "Serviço",
                "groups": [],
                "access_codes": [],
                "routines_summary": [{"routine": "MATA010", "effective_access": "PERMITIDO", "features": {}}],
            }
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "SERVICO.html").write_text("stale", encoding="utf-8")
            Path(tmpdir, "SERVIÇO.html").write_text("stale", encoding="utf-8")
            paths = generate_department_validation_reports(reports, tmpdir, "TESTE")

            self.assertEqual([Path(p).name for p in paths], ["SERVICO.html"])
            self.assertFalse(Path(tmpdir, "SERVIÇO.html").exists())


if __name__ == "__main__":
    unittest.main()

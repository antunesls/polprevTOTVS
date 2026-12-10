import unittest

from src.menu_generator import REQUIRED_COLUMNS, CanonicalMenuGenerator

LENGTHS = {("MPMENU_MENU", "M_NAME"): 50, ("MPMENU_MENU", "M_ARQMENU"): 80, ("MPMENU_I18N", "N_DESC"): 250}

SCHEMA = {
    table: [{"COLUMN_NAME": col, "CHARACTER_MAXIMUM_LENGTH": LENGTHS.get((table, col))} for col in columns]
    for table, columns in REQUIRED_COLUMNS.items()
}


def build_reports():
    return [
        {
            "user": "usr001",
            "user_id": "000001",
            "routines_summary": [
                {"routine": "MATA010", "description": "Produtos", "module": "SIGACOM"},
                {"routine": "MATA020", "description": "Clientes", "module": "SIGACOM"},
                {"routine": "MATA010", "description": "Produtos", "module": "SIGACOM"},
                {"routine": "FINA010", "description": "Titulos", "module": "SIGAFIN"},
            ],
        },
        {
            "user": "usr002",
            "user_id": "000002",
            "routines_summary": [
                {"routine": "MATA020", "description": "Clientes", "module": "SIGACOM"},
                {"routine": "MATA030", "description": "Fornecedores", "module": "SIGACOM"},
                {"routine": "FINA010", "description": "Titulos", "module": "SIGAFIN"},
            ],
        },
    ]


class FakeCanonicalMenuGenerator(CanonicalMenuGenerator):
    """Simula o que seria lido do banco: numeros de modulo, funcoes e vinculos atuais."""

    module_numbers = {"SIGACOM": 2, "SIGAFIN": 6}
    current_links = {("000001", 2): "STDMENU"}

    def _load_module_numbers(self):
        return dict(self.module_numbers)

    def _load_existing_function_ids(self):
        return {"MATA010": "STDF010"}

    def _load_user_menu_links(self, user_ids):
        return dict(self.current_links)


class CanonicalMenuGeneratorTest(unittest.TestCase):
    def test_build_module_catalog_groups_routines_and_users(self):
        catalog = FakeCanonicalMenuGenerator(build_reports(), SCHEMA).build_module_catalog()

        self.assertEqual(["SIGACOM", "SIGAFIN"], sorted(catalog.keys()))
        self.assertEqual(["000001", "000002"], catalog["SIGACOM"]["user_ids"])
        self.assertEqual(["MATA010", "MATA020", "MATA030"], [r["routine"] for r in catalog["SIGACOM"]["routines"]])
        self.assertEqual(["FINA010"], [r["routine"] for r in catalog["SIGAFIN"]["routines"]])

    def test_menu_uses_numeric_module_and_folder(self):
        generator = FakeCanonicalMenuGenerator(build_reports(), SCHEMA)
        sql = generator.generate_sql(link_mode="add")
        menu_id = generator._hex_id("CANON_MENU_SIGACOM")
        folder_id = generator._hex_id("CANON_FOLDER_SIGACOM")

        self.assertIn(f"SELECT '{menu_id}', 'SIGACOM_CANONICO', ISNULL(MAX(M_VERSION), '10.1'), 2, '2', 'SIGACOM_CANONICO', ' '", sql)
        self.assertIn(f"VALUES ('{menu_id}', '{folder_id}', '{menu_id}', 1, '1', '1', '', 0, 0, '2', ' ');", sql)
        self.assertIn(f"VALUES ('1', '{menu_id}', '1', 'SIGACOM_CANONICO', '2', ' ');", sql)
        self.assertNotIn("NULL,", sql)
        self.assertIn("THROW 50001, 'Menu SIGACOM_CANONICO ja existe", sql)

    def test_items_hang_from_folder_and_copy_standard_attributes(self):
        generator = FakeCanonicalMenuGenerator(build_reports(), SCHEMA)
        sql = generator.generate_sql(link_mode="add")
        folder_id = generator._hex_id("CANON_FOLDER_SIGACOM")

        self.assertIn(f"'{folder_id}', 2, '2', '1', (SELECT TOP 1 F_ID FROM MPMENU_FUNCTION WHERE F_FUNCTION = 'MATA010'", sql)
        self.assertIn("ISNULL(s.I_ACCESS, 'xxxxxxxxxx')", sql)
        self.assertIn("I_DEFAULT = '1' AND D_E_L_E_T_ = ' '", sql)
        # pt usa a descricao do relatorio; es/en copiam a traducao do item padrao, com fallback.
        self.assertIn("'1', 'Produtos', '2', ' ');", sql)
        for lang in ("2", "3"):
            self.assertIn(f"n.N_LANG = '{lang}'", sql)

    def test_creates_only_missing_functions(self):
        generator = FakeCanonicalMenuGenerator(build_reports(), SCHEMA)
        sql = generator.generate_sql(link_mode="add")

        self.assertNotIn("VALUES ('STDF010'", sql)
        self.assertNotIn("INSERT INTO MPMENU_FUNCTION (F_ID, F_FUNCTION, F_DEFAULT, D_E_L_E_T_) VALUES ('" + generator._hex_id("CANON_FUNC_MATA010"), sql)
        for code in ("MATA020", "MATA030", "FINA010"):
            self.assertIn(f"VALUES ('{generator._hex_id('CANON_FUNC_' + code)}', '{code}', '1', ' ');", sql)
        self.assertEqual(sql.count("'MATA020', '1', ' ');"), 1, "funcao compartilhada criada uma vez")

    def test_replace_mode_points_existing_link_to_canonical_menu(self):
        generator = FakeCanonicalMenuGenerator(build_reports(), SCHEMA)
        sql = generator.generate_sql(link_mode="replace")
        menu_id = generator._hex_id("CANON_MENU_SIGACOM")

        self.assertNotIn("DELETE FROM SYS_USR_MODULE", sql)
        self.assertIn(f"UPDATE SYS_USR_MODULE SET USR_ARQMENU = '{menu_id}', USR_ACESSO = 'T' WHERE USR_ID = '000001' AND USR_MODULO = 2", sql)
        self.assertIn(f"VALUES ('000002', 'T', 2, 'SIGACOM', 5, '{menu_id}', ' ');", sql)

    def test_add_mode_only_inserts_missing_links(self):
        sql = FakeCanonicalMenuGenerator(build_reports(), SCHEMA).generate_sql(link_mode="add")

        self.assertNotIn("UPDATE SYS_USR_MODULE", sql)
        self.assertIn("IF NOT EXISTS (SELECT 1 FROM SYS_USR_MODULE WHERE USR_ID = '000001' AND USR_MODULO = 2 AND D_E_L_E_T_ = ' ')", sql)

    def test_unknown_module_is_skipped(self):
        class NoFin(FakeCanonicalMenuGenerator):
            module_numbers = {"SIGACOM": 2}

        generator = NoFin(build_reports(), SCHEMA)
        sql = generator.generate_sql()
        self.assertEqual(generator.skipped_modules, ["SIGAFIN"])
        self.assertIn("-- Modulo SIGAFIN ignorado", sql)
        self.assertNotIn("SIGAFIN_CANONICO", sql)

    def test_unexpected_schema_generates_no_commands(self):
        schema = dict(SCHEMA, MPMENU_ITEM=[{"COLUMN_NAME": "I_ID"}])
        sql = FakeCanonicalMenuGenerator(build_reports(), schema).generate_sql()
        self.assertIn("-- ERRO: a estrutura das tabelas de menu", sql)
        self.assertIn("MPMENU_ITEM.I_FATHER", sql)
        self.assertNotIn("INSERT", sql)


if __name__ == "__main__":
    unittest.main()

import io
import sqlite3
import unittest
from contextlib import redirect_stderr

from src.diagnostics import report_failure
from src.sql_utils import max_auto_rule_sequence
from src.user_mapper import UserMapper


class ReportFailureTest(unittest.TestCase):
    def test_reports_once_per_key(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            report_failure("Falha X", ValueError("boom"), "algo mudou")
            report_failure("Falha X", ValueError("boom"))
        output = stderr.getvalue()
        self.assertEqual(output.count("[AVISO] Falha X"), 1)
        self.assertIn("ValueError: boom", output)
        self.assertIn("Consequencia: algo mudou", output)

    def test_acbrowse_failure_is_reported(self):
        # Banco sem MP_SYSTEM_PROFILE (ex.: modo offline): os bloqueios nao sao aplicados e o usuario e avisado.
        mapper = UserMapper({}, sqlite3.connect(":memory:"))
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(mapper.map_system_profile("000001"), {})
        self.assertIn("bloqueios por perfil NAO foram aplicados", stderr.getvalue())

    def test_rule_id_read_failure_is_reported(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(max_auto_rule_sequence(sqlite3.connect(":memory:"), "SYS_RULES", "RL__ID"), 0)
        self.assertIn("Nao foi possivel ler os IDs de SYS_RULES", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()

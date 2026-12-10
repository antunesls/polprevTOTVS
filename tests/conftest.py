import pytest

from src.diagnostics import reset_reported_failures
from src.sql_utils import reset_rule_sequence_reservations


@pytest.fixture(autouse=True)
def _reset_rule_id_reservations():
    """Cada teste comeca sem IDs de regra reservados por testes anteriores."""
    reset_rule_sequence_reservations()
    reset_reported_failures()
    yield
    reset_rule_sequence_reservations()


@pytest.fixture(autouse=True)
def _isolated_output_dir(tmp_path, monkeypatch):
    """Os testes nao leem a pasta output/ real (telemetria, exports) nem escrevem nela.

    Testes que precisam de outro diretorio continuam podendo aplicar o proprio patch.
    """
    import run
    import src.organizational_privileges as org_priv
    import src.telemetry_analyzer as telemetry

    output_dir = str(tmp_path / "output")
    monkeypatch.setattr(run, "OUTPUT_DIR", output_dir)
    monkeypatch.setattr(run, "_cached_routine_user_metrics", None)
    monkeypatch.setattr(org_priv, "OUTPUT_DIR", output_dir)
    monkeypatch.setattr(telemetry, "OUTPUT_DIR", output_dir)

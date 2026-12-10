import pytest

from src.sql_utils import reset_rule_sequence_reservations


@pytest.fixture(autouse=True)
def _reset_rule_id_reservations():
    """Cada teste comeca sem IDs de regra reservados por testes anteriores."""
    reset_rule_sequence_reservations()
    yield
    reset_rule_sequence_reservations()

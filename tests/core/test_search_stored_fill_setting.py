import pytest
from pydantic import ValidationError

from app.core.config import Settings

ENV = "SEARCH_STORED_FILL_ENABLED"


def _settings() -> Settings:
    return Settings(_env_file=None)


def test_defaults_to_off(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert _settings().search_stored_fill_enabled is False


@pytest.mark.parametrize("value", ["true", "1"])
def test_truthy_values_turn_it_on(monkeypatch, value):
    monkeypatch.setenv(ENV, value)
    assert _settings().search_stored_fill_enabled is True


@pytest.mark.parametrize("value", ["false", "0"])
def test_falsy_values_leave_it_off(monkeypatch, value):
    monkeypatch.setenv(ENV, value)
    assert _settings().search_stored_fill_enabled is False


def test_invalid_value_is_rejected(monkeypatch):
    monkeypatch.setenv(ENV, "maybe")
    with pytest.raises(ValidationError):
        _settings()

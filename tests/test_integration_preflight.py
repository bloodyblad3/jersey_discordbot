from __future__ import annotations

import pytest

from scripts.integration_smoke import required


def test_credentials_preflight_reports_only_missing_variable_name(monkeypatch, capsys) -> None:
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    with pytest.raises(SystemExit) as error:
        required("DISCORD_TOKEN")
    assert error.value.code == 2
    output = capsys.readouterr().err
    assert "DISCORD_TOKEN" in output
    assert "token-value" not in output


def test_credentials_preflight_returns_present_value_without_logging(monkeypatch, capsys) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "private-test-token")
    assert required("DISCORD_TOKEN") == "private-test-token"
    assert capsys.readouterr().out == ""
    assert capsys.readouterr().err == ""

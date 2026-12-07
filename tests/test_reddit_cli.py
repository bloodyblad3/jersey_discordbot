from __future__ import annotations

from jersey.parsers.reddit.cli import _load_parser_environment


def test_standalone_cli_loads_only_parser_settings(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "DISCORD_TOKEN=must-not-be-loaded\n"
        "REDLISTEN_KEY=redlisten-test-key\n"
        "REDDIT_STATE_DB=./data/parser.sqlite3\n"
        "LOG_LEVEL=DEBUG\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    monkeypatch.delenv("REDLISTEN_KEY", raising=False)
    monkeypatch.delenv("REDDIT_STATE_DB", raising=False)
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    _load_parser_environment()

    import os

    assert os.environ["REDLISTEN_KEY"] == "redlisten-test-key"
    assert os.environ["REDDIT_STATE_DB"] == "./data/parser.sqlite3"
    assert os.environ["LOG_LEVEL"] == "DEBUG"
    assert "DISCORD_TOKEN" not in os.environ


def test_process_environment_overrides_dotenv_value(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("REDLISTEN_KEY=dotenv-token\n", encoding="utf-8")
    monkeypatch.setenv("REDLISTEN_KEY", "explicit-process-key")

    _load_parser_environment()

    import os

    assert os.environ["REDLISTEN_KEY"] == "explicit-process-key"


def test_json_output_uses_utf8_even_with_legacy_stdout_encoding(monkeypatch) -> None:
    import io
    import json

    from jersey.parsers.reddit import cli

    buffer = io.BytesIO()
    legacy_stdout = io.TextIOWrapper(buffer, encoding="cp1252")
    monkeypatch.setattr(cli.sys, "stdout", legacy_stdout)

    cli._write_output({"title": "Patch notes\u200bupdate"})

    payload = buffer.getvalue()
    assert json.loads(payload.decode("utf-8")) == {"title": "Patch notes\u200bupdate"}
    assert b"\xe2\x80\x8b" in payload


def test_cli_accepts_maintenance_operation(tmp_path, monkeypatch) -> None:
    import io
    import json

    from jersey.parsers.reddit import cli

    output = io.StringIO()
    monkeypatch.setenv("REDDIT_STATE_DB", str(tmp_path / "reddit.sqlite3"))
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("{}"))
    monkeypatch.setattr(cli.sys, "stdout", output)

    assert cli.main(["maintenance"]) == 0
    result = json.loads(output.getvalue())
    assert result == {
        "ok": True,
        "cleanup": {"sent_queue": 0, "failed_queue": 0, "monthly_usage": 0},
    }

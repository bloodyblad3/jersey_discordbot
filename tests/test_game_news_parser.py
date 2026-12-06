from __future__ import annotations

from jersey.game_news_parser.client import clean_steam_content


def test_clean_steam_content_converts_html_and_steam_bbcode() -> None:
    result = clean_steam_content(
        "[h1]Patch Notes[/h1]<p>[b]Gameplay[/b] balance changes</p><ul><li>Fixed a bug</li></ul>"
    )

    assert "Patch Notes" in result
    assert "Gameplay balance changes" in result
    assert "Fixed a bug" in result
    assert "<p>" not in result
    assert "[b]" not in result


def test_clean_steam_content_unescapes_entities_and_collapses_whitespace() -> None:
    assert clean_steam_content("<p>New&nbsp;hero &amp; item</p>") == "New hero & item"


def test_clean_steam_content_respects_discord_embed_limit() -> None:
    result = clean_steam_content("important " * 1000, limit=500)

    assert len(result) <= 500
    assert result.endswith("…")

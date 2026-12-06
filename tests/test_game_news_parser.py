from __future__ import annotations

from jersey.game_news_parser.client import clean_steam_content, extract_steam_image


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


def test_clean_steam_content_removes_image_markup_and_formats_links() -> None:
    result = clean_steam_content(
        '[img]{STEAM_CLAN_LOC_IMAGE}/123/image.png[/img]'
        '[b]Update[/b] details [url=https://example.com/news]Read more[/url]'
    )

    assert "[img]" not in result
    assert "STEAM_CLAN_LOC_IMAGE" not in result
    assert "**Update** details" in result
    assert "Read more (https://example.com/news)" in result


def test_extract_steam_image_resolves_clan_image_placeholder() -> None:
    image = extract_steam_image(
        "[img]{STEAM_CLAN_LOC_IMAGE}/3703047/22899be7a400f1b3da2bf9b0f267e93a4566c922.png[/img]",
        "103582791",
    )

    assert image == (
        "https://clan.akamai.steamstatic.com/images/103582791/"
        "3703047/22899be7a400f1b3da2bf9b0f267e93a4566c922.png"
    )


def test_extract_steam_image_rejects_unresolvable_placeholder() -> None:
    assert extract_steam_image("[img]{STEAM_CLAN_LOC_IMAGE}/image.png[/img]") is None


def test_extract_steam_image_accepts_https_image() -> None:
    assert (
        extract_steam_image("[img]https://cdn.example.com/news.png[/img]")
        == "https://cdn.example.com/news.png"
    )

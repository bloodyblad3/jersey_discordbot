from __future__ import annotations

from jersey.game_news_parser.client import (
    clean_steam_content,
    extract_page_image,
    extract_steam_image,
)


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
        "[img]{STEAM_CLAN_LOC_IMAGE}/123/image.png[/img]"
        "[b]Update[/b] details [url=https://example.com/news]Read more[/url]"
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


def test_extract_steam_image_accepts_html_and_escaped_steam_markup() -> None:
    image = extract_steam_image('&lt;img src="{STEAM_CLAN_IMAGE}/45549498/cover.png"&gt;')

    assert image == "https://clan.akamai.steamstatic.com/images/45549498/cover.png"


def test_extract_steam_image_accepts_markdown_image() -> None:
    assert (
        extract_steam_image("![Announcement artwork](https://cdn.example.com/hero.webp)")
        == "https://cdn.example.com/hero.webp"
    )


def test_clean_steam_content_removes_markdown_image() -> None:
    assert (
        clean_steam_content("![art](https://cdn.example.com/hero.png)Patch details")
        == "Patch details"
    )


def test_clean_steam_content_removes_p_tags_and_preserves_paragraphs() -> None:
    result = clean_steam_content("[p]First paragraph.[/p][p]Second paragraph.[/p]")

    assert result == "First paragraph.\nSecond paragraph."
    assert "[p]" not in result


def test_clean_steam_content_converts_steam_table_markup() -> None:
    result = clean_steam_content(
        '[table equalcells="1"][tr][th]Mode[/th][th]Details[/th][/tr]'
        "[tr][td]Default[/td][td]Launcher[/td][/tr][/table]"
    )

    assert "Mode" in result
    assert "Details" in result
    assert "Default" in result
    assert "Launcher" in result
    assert "[table" not in result
    assert "[td]" not in result


def test_extract_steam_image_supports_img_src_bbcode_attribute() -> None:
    image = extract_steam_image('[img src="{STEAM_CLAN_IMAGE}/45549498/abcdef123.png"][/img]')

    assert image == "https://clan.akamai.steamstatic.com/images/45549498/abcdef123.png"


def test_extract_steam_image_does_not_duplicate_clan_id() -> None:
    image = extract_steam_image(
        "[img]{STEAM_CLAN_LOC_IMAGE}/45549498/abcdef123.png[/img]",
        "103582791",
    )

    assert image == ("https://clan.akamai.steamstatic.com/images/45549498/abcdef123.png")



def test_extract_steam_image_resolves_clan_image_macro_with_clan_id() -> None:
    assert (
        extract_steam_image("[img]{STEAM_CLAN_IMAGE}/image.png[/img]", "45549498")
        == "https://clan.akamai.steamstatic.com/images/45549498/image.png"
    )


def test_extract_steam_image_does_not_duplicate_clan_id_for_either_macro() -> None:
    expected = "https://clan.akamai.steamstatic.com/images/45549498/abcdef123.png"
    assert (
        extract_steam_image("[img]{STEAM_CLAN_IMAGE}/45549498/abcdef123.png[/img]", "103582791")
        == expected
    )
    assert (
        extract_steam_image("[img]{STEAM_CLAN_LOC_IMAGE}/45549498/abcdef123.png[/img]", "103582791")
        == expected
    )



def test_extract_page_image_reads_open_graph_and_twitter_metadata() -> None:
    assert (
        extract_page_image(
            '<html><head><meta property="og:image" content="https://cdn.example.com/og.png">'
            '<meta name="twitter:image" content="https://cdn.example.com/twitter.png"></head></html>'
        )
        == "https://cdn.example.com/og.png"
    )


def test_extract_page_image_accepts_reversed_meta_attribute_order() -> None:
    assert (
        extract_page_image(
            '<meta content="https://cdn.example.com/preview.jpg" property="og:image">'
        )
        == "https://cdn.example.com/preview.jpg"
    )


def test_extract_page_image_ignores_invalid_metadata() -> None:
    assert extract_page_image('<meta property="og:image" content="javascript:alert(1)">') is None

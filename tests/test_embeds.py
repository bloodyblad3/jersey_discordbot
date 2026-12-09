from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from jersey.utils.embeds import (
    JERSEY_ERROR,
    JERSEY_INFO,
    JERSEY_RED,
    JERSEY_WARNING,
    SYSTEMS_FOOTER,
    create_embed,
    create_game_news_embed,
    create_reddit_embed,
    send_embed,
)


def _fake_bot() -> Any:
    return SimpleNamespace(
        user=SimpleNamespace(display_avatar=SimpleNamespace(url="https://cdn.example.com/bot.png"))
    )


def _icon_interaction(*, bot_user: Any = None, guild_icon: Any = None) -> Any:
    guild = SimpleNamespace(icon=guild_icon) if guild_icon is not ... else None
    return SimpleNamespace(client=SimpleNamespace(user=bot_user), guild=guild)


def test_embed_icon_source_resolves_bot_and_server_assets() -> None:
    from jersey.cogs.commands.roles import _resolve_embed_icon_url

    bot_user = SimpleNamespace(
        avatar=object(),
        display_avatar=SimpleNamespace(url="https://cdn.example.com/bot-avatar.png"),
    )
    guild_icon = SimpleNamespace(url="https://cdn.example.com/server-icon.png")
    interaction = _icon_interaction(bot_user=bot_user, guild_icon=guild_icon)

    assert _resolve_embed_icon_url(interaction, "bot", None) == bot_user.display_avatar.url
    assert _resolve_embed_icon_url(interaction, "server", None) == guild_icon.url


def test_embed_icon_source_reports_unavailable_assets() -> None:
    from jersey.cogs.commands.roles import _resolve_embed_icon_url

    interaction = _icon_interaction(bot_user=None, guild_icon=None)
    with pytest.raises(ValueError, match="собственный аватар"):
        _resolve_embed_icon_url(interaction, "bot", None)
    default_avatar_only = _icon_interaction(
        bot_user=SimpleNamespace(
            avatar=None,
            display_avatar=SimpleNamespace(url="https://cdn.example.com/default.png"),
        ),
        guild_icon=None,
    )
    with pytest.raises(ValueError, match="собственный аватар"):
        _resolve_embed_icon_url(default_avatar_only, "bot", None)
    with pytest.raises(ValueError, match="нет доступной иконки"):
        _resolve_embed_icon_url(interaction, "server", None)


def test_embed_icon_source_accepts_only_http_custom_urls() -> None:
    from jersey.cogs.commands.roles import _resolve_embed_icon_url

    interaction = _icon_interaction()
    url = "https://cdn.example.com/custom.png"
    assert _resolve_embed_icon_url(interaction, "custom", url) == url
    assert _resolve_embed_icon_url(interaction, None, url) == url
    with pytest.raises(ValueError, match="должен начинаться"):
        _resolve_embed_icon_url(interaction, "custom", "file:///tmp/icon.png")
    with pytest.raises(ValueError, match="укажи URL"):
        _resolve_embed_icon_url(interaction, "custom", None)


def test_embed_author_and_footer_receive_selected_icon_urls() -> None:
    import discord

    from jersey.cogs.commands.roles import _resolve_embed_icon_url

    bot_user = SimpleNamespace(
        avatar=object(),
        display_avatar=SimpleNamespace(url="https://cdn.example.com/bot-avatar.png"),
    )
    guild_icon = SimpleNamespace(url="https://cdn.example.com/server-icon.png")
    interaction = _icon_interaction(bot_user=bot_user, guild_icon=guild_icon)
    embed = discord.Embed(title="Роли", description="Выбери игру")
    embed.set_author(name="Jersey", icon_url=_resolve_embed_icon_url(interaction, "bot", None))
    embed.set_footer(
        text="Выбери нужную роль",
        icon_url=_resolve_embed_icon_url(interaction, "server", None),
    )

    assert embed.author.icon_url == bot_user.display_avatar.url
    assert embed.footer.icon_url == guild_icon.url


@pytest.mark.asyncio
async def test_icon_autocomplete_lists_only_available_assets() -> None:
    from jersey.cogs.commands.roles import _icon_source_autocomplete

    bot_user = SimpleNamespace(
        avatar=object(),
        display_avatar=SimpleNamespace(url="https://cdn.example.com/bot-avatar.png"),
    )
    guild_icon = SimpleNamespace(url="https://cdn.example.com/server-icon.png")
    interaction = _icon_interaction(bot_user=bot_user, guild_icon=guild_icon)
    choices = await _icon_source_autocomplete(interaction, "")
    assert {choice.value for choice in choices} == {
        "none", "custom", "bot", "server", "server_if_available"
    }

    unavailable = _icon_interaction(bot_user=None, guild_icon=None)
    choices = await _icon_source_autocomplete(unavailable, "")
    assert {choice.value for choice in choices} == {"none", "custom", "server_if_available"}

    default_avatar_only = _icon_interaction(
        bot_user=SimpleNamespace(
            avatar=None,
            display_avatar=SimpleNamespace(url="https://cdn.example.com/default.png"),
        ),
        guild_icon=None,
    )
    choices = await _icon_source_autocomplete(default_avatar_only, "")
    assert {choice.value for choice in choices} == {"none", "custom"}


def test_custom_icon_urls_are_written_to_author_and_footer_fields() -> None:
    import discord

    from jersey.cogs.commands.roles import _resolve_embed_icon_url

    interaction = _icon_interaction()
    custom_url = "https://cdn.example.com/custom.png"
    icon_url = _resolve_embed_icon_url(interaction, "custom", custom_url)
    embed = discord.Embed(title="Роли")
    embed.set_author(name="Jersey", icon_url=icon_url)
    embed.set_footer(text="Выбери роль", icon_url=icon_url)

    assert embed.author.icon_url == custom_url
    assert embed.footer.icon_url == custom_url


def test_embed_icon_none_selection_clears_icon() -> None:
    from jersey.cogs.commands.roles import _resolve_embed_icon_url

    assert _resolve_embed_icon_url(_icon_interaction(), "none", None) is None


def test_default_embed_uses_systems_branding_without_bot_thumbnail() -> None:
    embed = create_embed("Title", "Description", bot=_fake_bot())
    assert embed.title == "Title"
    assert embed.description == "Description"
    assert embed.color is not None
    assert embed.color.value == JERSEY_RED
    assert embed.footer.text == SYSTEMS_FOOTER
    assert embed.thumbnail.url is None


def test_reddit_embed_uses_news_footer_and_normalised_post_data() -> None:
    embed = create_reddit_embed(
        {
            "title": "Patch notes",
            "summary": "A short summary",
            "url": "https://reddit.com/r/example/1",
            "author": "poster",
            "image_url": "https://example.com/image.png",
            "subreddit": "DotA2",
            "post_id": "post-1",
            "flair": "News",
            "published": "2026-12-06T07:52:42+00:00",
        },
        None,
        _fake_bot(),
    )
    assert embed.title == "Patch notes"
    assert embed.url == "https://reddit.com/r/example/1"
    assert embed.author.name == "u/poster"
    assert embed.image.url == (
        "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/570/header.jpg"
    )
    assert embed.footer.text == "Jersey • News /rDotA2"
    assert any(field.name == "Сообщество" and field.value == "r/DotA2" for field in embed.fields)
    assert any(field.name == "Тег (flair)" and field.value == "News" for field in embed.fields)
    assert any(
        field.name == "Опубликовано" and field.value == "06.12.2026 • 07:52 UTC"
        for field in embed.fields
    )
    assert embed.thumbnail.url is None


def test_reddit_embed_truncates_long_summaries_with_ellipsis() -> None:
    embed = create_reddit_embed(
        {
            "title": "Patch notes",
            "summary": "x" * 500,
            "subreddit": "WutheringWaves",
            "url": "https://reddit.com/r/example/1",
            "author": "poster",
        },
        None,
    )
    assert embed.description is not None
    assert embed.description == ("x" * 397) + "..."
    assert len(embed.description) == 400
    assert embed.footer.text == "Jersey • News /rWutheringWaves"
    assert any(
        field.name == "Сообщество" and field.value == "r/WutheringWaves" for field in embed.fields
    )
    assert embed.thumbnail.url is None
    assert (
        embed.image.url
        == "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/3513350/e8eba9795ee09675873ba60232a7ddcc4f222ad9/header.jpg?t=1794439536"
    )


@pytest.mark.asyncio
async def test_send_embed_uses_initial_ephemeral_response() -> None:
    response = SimpleNamespace(is_done=lambda: False, send_message=AsyncMock())
    interaction: Any = SimpleNamespace(
        response=response, followup=SimpleNamespace(send=AsyncMock()), guild=None
    )

    await send_embed(interaction, _fake_bot(), "✅ Готово")

    response.send_message.assert_awaited_once()
    kwargs = response.send_message.await_args.kwargs
    assert kwargs["ephemeral"] is True
    assert kwargs["embed"].title == "Готово"
    assert kwargs["embed"].thumbnail.url is None
    assert kwargs["embed"].footer.text == SYSTEMS_FOOTER


@pytest.mark.asyncio
async def test_send_embed_uses_followup_after_defer() -> None:
    followup = SimpleNamespace(send=AsyncMock())
    interaction: Any = SimpleNamespace(
        response=SimpleNamespace(is_done=lambda: True, send_message=AsyncMock()),
        followup=followup,
        guild=None,
    )

    await send_embed(interaction, _fake_bot(), "Ошибка", title="Не удалось")

    interaction.response.send_message.assert_not_awaited()
    followup.send.assert_awaited_once()
    kwargs = followup.send.await_args.kwargs
    assert kwargs["ephemeral"] is True
    assert kwargs["embed"].title == "Не удалось"


@pytest.mark.parametrize(
    "url",
    [
        "https://",
        "https://example.com/has space",
        "https://example.com:bad/path",
        "not-a-url",
        "",
    ],
)
def test_game_news_embed_omits_malformed_article_url(url: str) -> None:
    embed = create_game_news_embed(
        {
            "id": "news-1",
            "title": "Patch notes",
            "content": "A short summary",
            "url": url,
            "published_at": 1796550000,
        },
        "Dota 2",
        None,
    )

    assert embed.title == "Patch notes"
    assert embed.url is None


def test_game_news_embed_keeps_valid_steam_url() -> None:
    embed = create_game_news_embed(
        {
            "id": "news-2",
            "title": "Patch notes",
            "content": "A short summary",
            "url": "https://store.steampowered.com/news/app/570/view/123",
            "published_at": 1796550000,
        },
        "Dota 2",
        None,
    )

    assert embed.url == "https://store.steampowered.com/news/app/570/view/123"


def test_game_news_embed_uses_announcement_art_as_hero_without_game_thumbnail() -> None:
    embed = create_game_news_embed(
        {
            "id": "news-3",
            "app_id": 570,
            "title": "The Dark Carnival Returns",
            "content": "A clean announcement summary.",
            "url": "https://www.dota2.com/news",
            "image_url": "https://cdn.example.com/news-image.png",
            "published_at": 1796550000,
            "feed_label": "Community Announcements",
        },
        "Dota 2",
        None,
        _fake_bot(),
    )

    assert embed.thumbnail.url is None
    assert embed.image.url == "https://cdn.example.com/news-image.png"
    assert embed.description == "A clean announcement summary."
    assert embed.footer.text == "Jersey • News Dota 2"
    assert [field.name for field in embed.fields] == ["Дата публикации", "Раздел"]


def test_wuthering_waves_news_uses_article_specific_artwork() -> None:
    embed = create_game_news_embed(
        {
            "id": "wuwa-news-1",
            "app_id": 3513350,
            "title": "Wuthering Waves update",
            "content": "Update details",
            "url": "https://store.steampowered.com/news/app/3513350/view/123",
            "image_url": "https://cdn.example.com/article-specific-art.png",
            "published_at": 1796550000,
        },
        "Wuthering Waves",
        None,
    )

    assert embed.image.url == "https://cdn.example.com/article-specific-art.png"


@pytest.mark.parametrize("subreddit", ["WutheringWaves", "r/WutheringWaves", "wutheringwaves"])
def test_reddit_wuthering_waves_uses_full_size_game_header(subreddit: str) -> None:
    embed = create_reddit_embed(
        {
            "title": "Important update",
            "summary": "Details",
            "url": "https://reddit.com/r/WutheringWaves/comments/123",
            "author": "poster",
            "subreddit": subreddit,
        },
        None,
    )

    assert embed.thumbnail.url is None
    assert embed.image.url == (
        "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/3513350/"
        "e8eba9795ee09675873ba60232a7ddcc4f222ad9/header.jpg?t=1794439536"
    )


def test_reddit_wuthering_waves_leaks_uses_full_size_game_header() -> None:
    embed = create_reddit_embed(
        {
            "title": "Leak",
            "url": "https://reddit.com/r/WutheringWavesLeaks/comments/123",
            "author": "poster",
            "subreddit": "WutheringWavesLeaks",
        },
        None,
    )

    assert embed.image.url == (
        "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/3513350/"
        "e8eba9795ee09675873ba60232a7ddcc4f222ad9/header.jpg?t=1794439536"
    )


def test_phoenix_signal_uses_status_colors() -> None:
    expected = (
        ("Обычный ответ", JERSEY_RED),
        ("Требуется внимание", JERSEY_WARNING),
        ("Статус сервера", JERSEY_INFO),
        ("❌ Операция не выполнена", JERSEY_ERROR),
    )
    for title, color_value in expected:
        color = create_embed(title).color
        assert color is not None
        assert color.value == color_value


def test_explicit_embed_color_is_preserved() -> None:
    embed = create_embed("Обычный ответ", color=0x123456)
    assert embed.color is not None
    assert embed.color.value == 0x123456


def test_custom_footer_is_normalized_to_systems_branding() -> None:
    embed = create_embed("Title", footer_text="Custom footer")
    assert embed.footer.text == SYSTEMS_FOOTER


@pytest.mark.asyncio
async def test_embed_color_autocomplete_offers_jersey_presets_and_keeps_custom_input_available(
) -> None:
    from jersey.cogs.commands.roles import _embed_color_autocomplete

    choices = await _embed_color_autocomplete(_icon_interaction(), "")
    values = {choice.value for choice in choices}
    assert {"#C41E3A", "#D97706", "#DC2626", "#1F2937", "#5865F2"} <= values
    filtered = await _embed_color_autocomplete(_icon_interaction(), "warning")
    assert [choice.value for choice in filtered] == ["#D97706"]


def test_server_icon_default_falls_back_cleanly_when_guild_has_no_icon() -> None:
    from jersey.cogs.commands.roles import _resolve_embed_icon_url

    assert _resolve_embed_icon_url(_icon_interaction(), "server_if_available", None) is None
    guild_icon = SimpleNamespace(url="https://cdn.example.com/server-icon.png")
    interaction = _icon_interaction(guild_icon=guild_icon)
    assert _resolve_embed_icon_url(interaction, "server_if_available", None) == guild_icon.url

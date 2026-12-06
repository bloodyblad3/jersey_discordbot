from __future__ import annotations

from collections import Counter
from typing import cast

from discord.ext import commands

from jersey.cogs.commands.reddit import (
    CATEGORY_LABELS,
    RECOMMENDED_CATEGORIES,
    FilterEditorView,
    FilterSourceSelectView,
    FlairEditorView,
    FlairSourceSelectView,
    RedditDashboardView,
    _localize_classification_reason,
)
from jersey.models import RedditFeed


def _assert_discord_view_limits(view) -> None:
    assert len(view.children) <= 25
    counts = Counter(item.row for item in view.children)
    assert all(count <= 5 for count in counts.values())


def test_reddit_dashboard_respects_discord_component_limits() -> None:
    view = RedditDashboardView(bot=cast(commands.Bot, None), guild_id=1, owner_id=2)

    _assert_discord_view_limits(view)
    assert any(
        getattr(item, "label", None) == "Force • следующий источник" for item in view.children
    )


def test_filter_source_selector_exposes_each_subreddit() -> None:
    feeds = [
        RedditFeed(
            id=index,
            guild_id=1,
            subreddit=subreddit,
            channel_id=10,
            filter_categories_json="null",
        )
        for index, subreddit in enumerate(
            ("WutheringWaves", "WutheringWavesLeaks", "DeadlockTheGame", "DotA2"),
            start=1,
        )
    ]
    view = FilterSourceSelectView(bot=cast(commands.Bot, None), guild_id=1, owner_id=2, feeds=feeds)

    assert [option.label for option in view.selector.options] == [
        f"r/{feed.subreddit}" for feed in feeds
    ]
    assert len(view.children) <= 25
    assert any(getattr(item, "label", None) == "Назад" for item in view.children)


def test_filter_editor_has_bounded_multiselect_and_recommended_defaults() -> None:
    feed = RedditFeed(
        id=1,
        guild_id=1,
        subreddit="WutheringWaves",
        channel_id=10,
        filter_categories_json="null",
    )
    view = FilterEditorView(bot=cast(commands.Bot, None), guild_id=1, owner_id=2, feed=feed)

    _assert_discord_view_limits(view)
    assert view.pending == RECOMMENDED_CATEGORIES
    assert len(CATEGORY_LABELS) <= 25
    category_select = view.category_select
    assert category_select.min_values == 0
    assert category_select.max_values == len(CATEGORY_LABELS)
    assert any(getattr(item, "label", None) == "Назад" for item in view.children)


def test_filter_editor_preserves_custom_saved_policy() -> None:
    feed = RedditFeed(
        id=1,
        guild_id=1,
        subreddit="DeadlockTheGame",
        channel_id=10,
        filter_categories_json='["LEAK", "DATAMINE"]',
    )
    view = FilterEditorView(bot=cast(commands.Bot, None), guild_id=1, owner_id=2, feed=feed)

    assert view.pending == {"LEAK", "DATAMINE"}
    assert {option.value for option in view.category_select.options if option.default} == {
        "LEAK",
        "DATAMINE",
    }


def test_flair_source_selector_has_back_navigation() -> None:
    feeds = [
        RedditFeed(
            id=1,
            guild_id=1,
            subreddit="WutheringWaves",
            channel_id=10,
        )
    ]
    view = FlairSourceSelectView(bot=cast(commands.Bot, None), guild_id=1, owner_id=2, feeds=feeds)

    assert [option.label for option in view.selector.options] == ["r/WutheringWaves"]
    assert any(getattr(item, "label", None) == "Назад" for item in view.children)


def test_flair_editor_paginates_and_preserves_disabled_state() -> None:
    feed = RedditFeed(
        id=1,
        guild_id=1,
        subreddit="DeadlockTheGame",
        channel_id=10,
        allowed_flairs_json='{"disabled":["Meme"]}',
    )
    tags = ["Meme", *(f"Tag {index}" for index in range(29))]
    view = FlairEditorView(
        bot=cast(commands.Bot, None),
        guild_id=1,
        owner_id=2,
        feed=feed,
        tags=tags,
    )

    assert len(view.tag_select.options) == 25
    assert view.tag_select.max_values == 25
    assert view.tag_select.min_values == 0
    assert not next(option for option in view.tag_select.options if option.value == "Meme").default
    assert next(option for option in view.tag_select.options if option.value == "Tag 1").default
    assert any(getattr(item, "label", None) == "Вперёд →" for item in view.children)
    assert any(getattr(item, "label", None) == "Сохранить" for item in view.children)
    assert any(getattr(item, "label", None) == "По умолчанию" for item in view.children)
    assert len(view.children) <= 25


def test_flair_editor_preloads_recommended_deadlock_states() -> None:
    feed = RedditFeed(
        id=1,
        guild_id=1,
        subreddit="DeadlockTheGame",
        channel_id=10,
        allowed_flairs_json="[]",
    )
    tags = ["Announcement", "Meme", "Question", "Screenshot", "Bug"]
    view = FlairEditorView(
        bot=cast(commands.Bot, None),
        guild_id=1,
        owner_id=2,
        feed=feed,
        tags=tags,
    )
    defaults = {option.value: option.default for option in view.tag_select.options}

    assert defaults == {
        "Announcement": True,
        "Meme": False,
        "Question": False,
        "Screenshot": False,
        "Bug": True,
    }


def test_flair_editor_empty_catalog_remains_usable_and_safe() -> None:
    feed = RedditFeed(
        id=1,
        guild_id=1,
        subreddit="DotA2",
        channel_id=10,
    )
    view = FlairEditorView(
        bot=cast(commands.Bot, None),
        guild_id=1,
        owner_id=2,
        feed=feed,
        tags=[],
    )

    assert not hasattr(view, "tag_select")
    assert view.make_embed().title == "REDDIT • FLAIR • r/DotA2"
    assert any(getattr(item, "label", None) == "Сохранить" for item in view.children)
    assert any(getattr(item, "label", None) == "По умолчанию" for item in view.children)


def test_classifier_diagnostics_are_localized() -> None:
    assert (
        _localize_classification_reason("no concrete game-news signals")
        == "нет конкретных признаков игровой новости"
    )
    assert (
        _localize_classification_reason("flair disabled by this subreddit policy: Meme")
        == "flair отключён настройками сообщества: Meme"
    )
    assert _localize_classification_reason("content type: meme, fan_art") == (
        "Тип публикации: мем, фан-арт"
    )
    assert _localize_classification_reason("title:ANNOUNCEMENT").startswith("Заголовок:")

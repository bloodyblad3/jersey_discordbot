from __future__ import annotations

from jersey.parsers.rss import FeedEntry
from jersey.reddit_parser.client import select_new_entries
from jersey.reddit_parser.flair import (
    disabled_flairs_for_editor,
    disabled_flairs_from_json,
    extract_flair_tags,
    normalize_flair,
    passes_flair_policy,
)


def _entry(title: str, *tags: str) -> FeedEntry:
    return FeedEntry(
        id="post-1",
        title=title,
        url="https://www.reddit.com/r/example/comments/post-1/title/",
        summary="",
        author="player",
        published=None,
        image_url=None,
        categories=tuple(tags),
    )


def test_disabled_flair_is_normalized_and_rejected() -> None:
    disabled = disabled_flairs_from_json('{"disabled":["Meme","Off-topic"]}')

    assert not passes_flair_policy(("mEmE",), disabled)
    assert not passes_flair_policy(("Off_topic",), disabled)
    assert passes_flair_policy(("News",), disabled)


def test_unknown_flair_is_allowed_until_explicitly_disabled() -> None:
    disabled = disabled_flairs_from_json('{"disabled":["Meme"]}')

    assert passes_flair_policy(("New community tag",), disabled)


def test_missing_flair_is_never_rejected_by_flair_policy() -> None:
    disabled = disabled_flairs_from_json('{"disabled":["News","Meme"]}')

    assert passes_flair_policy((), disabled)


def test_subreddit_route_category_is_not_treated_as_flair() -> None:
    assert extract_flair_tags(("r/DotA2", "News", "https://www.reddit.com/r/DotA2/")) == (
        "News",
    )


def test_legacy_allowlist_is_fail_open_until_user_saves_new_policy() -> None:
    # Older versions stored a JSON array. Do not reinterpret it as a deny-list.
    assert disabled_flairs_from_json('["News"]') == frozenset()


def test_rss_selection_applies_flair_policy_after_content_classification() -> None:
    post = _entry(
        "Developers announce a new character",
        "r/WutheringWaves",
        "Meme",
    )

    assert select_new_entries(
        [post], None, flair_policy_json='{"disabled":["Meme"]}'
    ) == []


def test_important_post_with_unknown_flair_is_not_lost() -> None:
    post = _entry(
        "Developers announce a new character",
        "r/WutheringWaves",
        "Unrecognized new flair",
    )

    selected = select_new_entries(
        [post], None, flair_policy_json='{"disabled":["Meme"]}'
    )

    assert selected == [post]


def test_important_post_without_flair_is_not_lost() -> None:
    post = _entry("Developers announce a new character", "r/WutheringWaves")

    selected = select_new_entries(
        [post], None, flair_policy_json='{"disabled":["Meme"]}'
    )

    assert selected == [post]


def test_flair_normalization_collapses_separators_and_whitespace() -> None:
    assert normalize_flair("  OFF_TOPIC-tag  ") == "off topic tag"



def test_legacy_allowlist_is_migrated_for_observed_tags() -> None:
    disabled = disabled_flairs_for_editor('["News"]', ["News", "Meme", "New tag"])

    assert disabled == frozenset({"meme", "new tag"})

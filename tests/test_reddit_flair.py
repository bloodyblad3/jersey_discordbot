from __future__ import annotations

from jersey.parsers.reddit.client import select_new_entries
from jersey.parsers.reddit.flair import (
    DEFAULT_FLAIR_CATALOG,
    default_disabled_flairs,
    default_flair_catalog,
    disabled_flairs_for_editor,
    disabled_flairs_from_json,
    extract_flair_tags,
    normalize_flair,
    passes_flair_policy,
)
from jersey.parsers.reddit.relevance import classify_entry
from jersey.parsers.rss import FeedEntry


def _entry(title: str, *tags: str, subreddit: str = "example") -> FeedEntry:
    return FeedEntry(
        id="post-1",
        title=title,
        url=f"https://www.reddit.com/r/{subreddit}/comments/post-1/title/",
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
    assert extract_flair_tags(("r/DotA2", "News", "https://www.reddit.com/r/DotA2/")) == ("News",)


def test_legacy_allowlist_is_fail_open_until_user_saves_new_policy() -> None:
    # Older versions stored a JSON array. Do not reinterpret it as a deny-list.
    assert disabled_flairs_from_json('["News"]') == frozenset()


def test_rss_selection_applies_flair_policy_after_content_classification() -> None:
    post = _entry(
        "When the enemy team sees me",
        "r/WutheringWaves",
        "Meme",
    )

    assert select_new_entries([post], None, flair_policy_json='{"disabled":["Meme"]}') == []


def test_enabled_flair_can_approve_post_rejected_by_semantic_filter() -> None:
    post = _entry("What should I pull for?", "News", subreddit="DotA2")

    assert not classify_entry(post).relevant
    assert select_new_entries([post], None, subreddit="DotA2") == [post]


def test_semantic_filter_can_approve_post_with_disabled_flair() -> None:
    post = _entry(
        "Developers announce a new character",
        "Meme",
        subreddit="DeadlockTheGame",
    )

    assert classify_entry(post).relevant
    assert select_new_entries([post], None, subreddit="DeadlockTheGame") == [post]


def test_flair_filter_is_independent_of_semantic_category_settings() -> None:
    post = _entry("What should I pull for?", "News", subreddit="DotA2")

    assert not classify_entry(post).relevant
    assert select_new_entries([post], None, enabled_categories=set(), subreddit="DotA2") == [post]


def test_missing_flair_does_not_approve_semantically_rejected_post() -> None:
    post = _entry("What should I pull for?", subreddit="DotA2")

    assert not classify_entry(post).relevant
    assert select_new_entries([post], None, subreddit="DotA2") == []


def test_both_filters_approving_same_post_still_enqueue_one_candidate() -> None:
    post = _entry(
        "Developers announce a new character",
        "News",
        subreddit="DotA2",
    )

    assert classify_entry(post).relevant
    selected = select_new_entries([post], None, subreddit="DotA2")

    assert selected == [post]


def test_unknown_nonempty_flair_is_neutral_not_an_independent_approval() -> None:
    post = _entry(
        "What should I pull for?",
        "A newly introduced community tag",
        subreddit="DotA2",
    )

    assert not classify_entry(post).relevant
    assert select_new_entries([post], None, subreddit="DotA2") == []


def test_observed_flair_can_approve_after_user_saves_it_in_editor() -> None:
    post = _entry(
        "What should I pull for?",
        "A newly introduced community tag",
        subreddit="DotA2",
    )
    policy = '{"disabled":[],"known":["A newly introduced community tag"]}'

    assert select_new_entries([post], None, flair_policy_json=policy, subreddit="DotA2") == [post]


def test_union_of_filters_deduplicates_same_post_id() -> None:
    post = _entry("What should I pull for?", "News", subreddit="DotA2")

    selected = select_new_entries([post, post], None, subreddit="DotA2")

    assert selected == [post]


def test_important_post_with_unknown_flair_is_not_lost() -> None:
    post = _entry(
        "Developers announce a new character",
        "r/WutheringWaves",
        "Unrecognized new flair",
    )

    selected = select_new_entries([post], None, flair_policy_json='{"disabled":["Meme"]}')

    assert selected == [post]


def test_important_post_without_flair_is_not_lost() -> None:
    post = _entry("Developers announce a new character", "r/WutheringWaves")

    selected = select_new_entries([post], None, flair_policy_json='{"disabled":["Meme"]}')

    assert selected == [post]


def test_flair_normalization_collapses_separators_and_whitespace() -> None:
    assert normalize_flair("  OFF_TOPIC-tag  ") == "off topic tag"


def test_extract_flair_tags_excludes_plain_subreddit_category() -> None:
    assert extract_flair_tags(
        ("WutheringWavesLeaks", "Reliable"),
        "WutheringWavesLeaks",
    ) == ("Reliable",)


def test_legacy_allowlist_is_migrated_for_observed_tags() -> None:
    disabled = disabled_flairs_for_editor('["News"]', ["News", "Meme", "New tag"])

    assert disabled == frozenset({"meme", "new tag"})


def test_recommended_flair_catalog_covers_all_four_communities() -> None:
    assert set(DEFAULT_FLAIR_CATALOG) == {
        "dota2",
        "deadlockthegame",
        "wutheringwaves",
        "wutheringwavesleaks",
    }
    assert "Fluff" in default_flair_catalog("DotA2")
    assert "Reliable" in default_flair_catalog("WutheringWavesLeaks")
    assert "Performance & Tech-Support" in default_flair_catalog("DeadlockTheGame")
    assert "Official News" in default_flair_catalog("WutheringWaves")


def test_empty_saved_policy_uses_subreddit_recommended_defaults() -> None:
    assert "meme" in disabled_flairs_from_json("[]", "DeadlockTheGame")
    assert "question" in disabled_flairs_from_json("[]", "DeadlockTheGame")
    assert "screenshot" in disabled_flairs_from_json("[]", "DeadlockTheGame")
    assert "megathread" in disabled_flairs_from_json("[]", "WutheringWavesLeaks")
    assert "meme (oc)" in disabled_flairs_from_json("[]", "DeadlockTheGame")
    assert "fluff / meme" in disabled_flairs_from_json("[]", "WutheringWaves")
    dota2_disabled = disabled_flairs_from_json("[]", "DotA2")
    assert "fluff" in dota2_disabled
    assert "question" in dota2_disabled
    assert "news" not in dota2_disabled
    assert "article | esports" not in dota2_disabled
    assert "fluff" in default_disabled_flairs("DotA2")


def test_deadlock_bug_meme_overrides_disabled_meme_flair() -> None:
    post = _entry(
        "New bug discovered: Trooper collision exploit",
        "Meme",
        subreddit="DeadlockTheGame",
    )

    assert select_new_entries([post], None, subreddit="DeadlockTheGame") == [post]


def test_ordinary_deadlock_meme_remains_disabled() -> None:
    post = _entry(
        "When the enemy team sees me",
        "Meme",
        subreddit="DeadlockTheGame",
    )

    assert select_new_entries([post], None, subreddit="DeadlockTheGame") == []


def test_important_leak_inside_megathread_is_not_lost() -> None:
    post = _entry(
        "Datamine reveals new Resonator kit",
        "Megathread",
        subreddit="WutheringWavesLeaks",
    )

    assert select_new_entries([post], None, subreddit="WutheringWavesLeaks") == [post]


def test_ordinary_megathread_question_is_not_automatically_accepted() -> None:
    post = _entry(
        "What should I pull for?",
        "Megathread",
        subreddit="WutheringWavesLeaks",
    )

    assert select_new_entries([post], None, subreddit="WutheringWavesLeaks") == []


def test_legacy_allowlist_is_respected_by_parser_until_migrated() -> None:
    disabled = disabled_flairs_from_json('["News"]', "DotA2")

    assert "news" not in disabled
    assert "fluff" in disabled
    assert "discussion" in disabled


def test_explicit_empty_denylist_overrides_recommended_defaults() -> None:
    assert disabled_flairs_from_json('{"disabled":[]}', "DeadlockTheGame") == frozenset()

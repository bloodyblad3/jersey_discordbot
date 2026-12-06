from __future__ import annotations

import pytest

from jersey.parsers.reddit.relevance import classify_entry, is_relevant
from jersey.parsers.rss import FeedEntry


def entry(
    title: str,
    summary: str = "",
    *,
    author: str = "player123",
    categories: tuple[str, ...] = (),
    subreddit: str = "example",
) -> FeedEntry:
    return FeedEntry(
        id="post-1",
        title=title,
        url=f"https://www.reddit.com/r/{subreddit}/comments/post-1/title/",
        summary=summary,
        author=author,
        published=None,
        image_url=None,
        categories=categories,
    )


@pytest.mark.parametrize(
    ("title", "summary", "category"),
    [
        ("Official news: new hero revealed", "", "ANNOUNCEMENT"),
        ("The next major update is coming soon", "", "UPDATE"),
        ("New information about Version 3.1", "", "UPDATE"),
        ("Upcoming changes to the game", "", "UPDATE"),
        ("Found some interesting files in the latest build", "", "GAME_DISCOVERY"),
        ("New files found in the latest datamine", "", "DATAMINE"),
        ("Developers just confirmed it", "", "OFFICIAL_NEWS"),
        ("New characters revealed", "", "ANNOUNCEMENT"),
        ("Patch 4.2", "Weapon recoil and character balance changes.", "PATCH_NOTES"),
        ("Build notes", "The developers confirmed a new map for next season.", "OFFICIAL_NEWS"),
        ("Extracted strings", "Datamined voice lines for an unannounced character.", "DATAMINE"),
        ("Leaked content", "A new weapon and map appear in the next season.", "LEAK"),
        (
            "Developer confirmation",
            "The studio confirmed that the new raid launches next month.",
            "OFFICIAL_NEWS",
        ),
        ("Something big is happening next week", "", "UPCOMING_CONTENT"),
    ],
)
def test_classifies_game_news_with_formal_and_informal_headlines(
    title: str, summary: str, category: str
) -> None:
    result = classify_entry(entry(title, summary))
    assert result.relevant
    assert category in result.categories


def test_summary_only_news_is_accepted() -> None:
    result = classify_entry(
        entry(
            "Interesting development",
            "The developers confirmed that balance changes and a new map arrive in update 3.1.",
        )
    )
    assert result.relevant
    assert "OFFICIAL_NEWS" in result.categories
    assert "UPDATE" in result.categories
    assert "PATCH_NOTES" in result.categories


def test_informal_headline_uses_game_context_from_summary() -> None:
    result = classify_entry(
        entry(
            "Something big is happening next week",
            "The studio is preparing a new character and gameplay mechanic for the game.",
        )
    )
    assert result.relevant
    assert "UPCOMING_CONTENT" in result.categories


def test_developer_author_is_supporting_official_source_evidence() -> None:
    result = classify_entry(
        entry(
            "A new map is coming",
            "The next game update includes a new arena.",
            author="Official Developer Team",
        )
    )
    assert result.relevant
    assert "OFFICIAL_NEWS" in result.categories


def test_discussion_flair_does_not_hide_real_patch_information() -> None:
    result = classify_entry(
        entry(
            "Discussion: patch 4.2 changes weapon recoil",
            "The patch notes list recoil adjustments for three weapons.",
            categories=("Discussion",),
        )
    )
    assert result.relevant
    assert "PATCH_NOTES" in result.categories


def test_speculation_with_real_datamined_files_is_retained() -> None:
    result = classify_entry(
        entry(
            "Speculation: what do these extracted files mean?",
            "Found new character strings and unused ability assets in the latest game build.",
            categories=("Speculation",),
        )
    )
    assert result.relevant
    assert {"DATAMINE", "GAME_DISCOVERY"} & result.categories


def test_multiple_categories_can_be_assigned_to_one_post() -> None:
    result = classify_entry(
        entry(
            "Developers confirmed update 3.1: new map and weapon balance changes",
            "Patch details are now available.",
        )
    )
    assert result.relevant
    assert {"OFFICIAL_NEWS", "UPDATE", "PATCH_NOTES"} <= result.categories


@pytest.mark.parametrize(
    "title",
    [
        "Meme: patch notes are my sleep paralysis demon",
        "Funny meme about patch notes",
        "Fan art of my favorite character",
        "Cosplay from this weekend",
        "Gameplay clip from ranked",
        "Screenshot from photo mode",
        "Guide: how to beat the final boss",
        "My review after 100 hours",
        "Community poll about the next update",
        "What do you think about this character?",
        "Why is matchmaking so bad?",
        "Theory: maybe the next update has a new map",
        "Patch notes discussion",
        "Official announcement discussion",
        "Leaked content speculation",
        "Official update gameplay clip",
        "Official reveal: my opinion",
    ],
)
def test_rejects_ordinary_user_content_and_keyword_collisions(title: str) -> None:
    result = classify_entry(entry(title))
    assert not result.relevant
    assert "OTHER" in result.categories


def test_question_without_actual_news_is_excluded_with_reason() -> None:
    result = classify_entry(entry("Did anyone hear about a possible new update?"))
    assert not result.relevant
    assert result.reason in {
        "question without concrete news evidence",
        "no concrete game-news signals",
    }


def test_rss_category_alone_does_not_make_a_post_relevant() -> None:
    assert not is_relevant(entry("Something changed", categories=("News",)))


def test_generic_announcement_without_game_information_is_rejected() -> None:
    assert not is_relevant(entry("Official announcement: my new coffee machine"))


def test_semantic_classifier_is_independent_of_flair_metadata() -> None:
    title = "A new weapon appears in the latest build files"
    summary = "The model was added in the current client build."
    without_flair = classify_entry(entry(title, summary))
    with_flair = classify_entry(entry(title, summary, categories=("Datamine",)))

    assert with_flair == without_flair


def test_discussion_flair_does_not_change_semantic_classification() -> None:
    title = "What do you think about this weapon?"
    without_flair = classify_entry(entry(title))
    with_flair = classify_entry(entry(title, categories=("Discussion",)))

    assert with_flair == without_flair


def test_non_english_game_update_context_is_supported() -> None:
    result = classify_entry(
        entry(
            "Разработчики подтвердили: новое оружие появится в следующем обновлении",
        )
    )
    assert result.relevant
    assert "OFFICIAL_NEWS" in result.categories


@pytest.mark.parametrize(
    ("title", "summary", "category"),
    [
        (
            "Hotfix deployed to fix login crashes",
            "The emergency patch resolves repeated disconnects.",
            "HOTFIX",
        ),
        (
            "Patch 3.2 fixes major matchmaking bugs",
            "The update resolves a reproducible queue error.",
            "BUG_FIXES",
        ),
        (
            "Bug fixes included in update 3.2",
            "The release also improves stability.",
            "BUG_FIXES",
        ),
        (
            "Developers acknowledge known server issues",
            "The studio is investigating login failures and connection drops.",
            "KNOWN_ISSUES",
        ),
        (
            "Critical exploit discovered in the latest build",
            "The bug allows players to duplicate ranked rewards.",
            "BUG_FIXES",
        ),
        (
            "Emergency maintenance and hotfix are now live",
            "The developers patched server crashes after the latest update.",
            "HOTFIX",
        ),
        (
            "Исправление ошибок и вылетов в новом патче",
            "Разработчики устранили проблему с подключением.",
            "BUG_FIXES",
        ),
    ],
)
def test_classifies_bug_fixes_known_issues_and_hotfixes(
    title: str, summary: str, category: str
) -> None:
    result = classify_entry(entry(title, summary))
    assert result.relevant
    assert category in result.categories


def test_summary_only_official_known_issue_is_retained() -> None:
    result = classify_entry(
        entry(
            "Status update",
            "The developers are aware of a known issue causing crashes and are investigating a fix.",
        )
    )
    assert result.relevant
    assert "KNOWN_ISSUES" in result.categories


@pytest.mark.parametrize(
    "title",
    [
        "Has anyone else found this weird bug?",
        "Bug report: my game crashed once",
        "I think matchmaking is broken",
        "This glitch is annoying",
    ],
)
def test_ordinary_player_bug_reports_are_not_automatically_news(title: str) -> None:
    result = classify_entry(entry(title))
    assert not result.relevant


@pytest.mark.parametrize(
    ("subreddit", "title", "category"),
    [
        ("DotA2", "New facet revealed for Invoker", "ANNOUNCEMENT"),
        ("DotA2", "Aghanim's Shard changes announced", "PATCH_NOTES"),
        ("DotA2", "Roshan pit changes announced", "PATCH_NOTES"),
        ("DotA2", "Neutral item balance changes announced", "PATCH_NOTES"),
        ("DotA2", "New talent tree options revealed", "ANNOUNCEMENT"),
        ("DeadlockTheGame", "New Patron phase revealed", "ANNOUNCEMENT"),
        ("DeadlockTheGame", "Soul Urn spawn changes announced", "PATCH_NOTES"),
        ("DeadlockTheGame", "Zipline mechanics reworked", "PATCH_NOTES"),
        ("DeadlockTheGame", "New Guardian abilities announced", "ANNOUNCEMENT"),
        ("DeadlockTheGame", "Trooper behavior changes announced", "PATCH_NOTES"),
        ("WutheringWaves", "New Resonator revealed for version 3.0", "ANNOUNCEMENT"),
        ("WutheringWaves", "Echo set balance changes announced", "PATCH_NOTES"),
        ("WutheringWaves", "Tacet Field rewards adjusted", "PATCH_NOTES"),
        ("WutheringWaves", "New Convene banner announced", "ANNOUNCEMENT"),
        ("WutheringWaves", "Forte Circuit mechanics revealed", "ANNOUNCEMENT"),
        ("WutheringWavesLeaks", "Datamine reveals new Resonator kit", "DATAMINE"),
        ("WutheringWavesLeaks", "Beta build leaks a new Echo set", "LEAK"),
        ("WutheringWavesLeaks", "Game files reveal upcoming weapon kit", "GAME_DISCOVERY"),
        ("WutheringWavesLeaks", "Leaked Tacet Field map assets", "LEAK"),
        ("WutheringWavesLeaks", "Beta files reveal upcoming region", "LEAK"),
    ],
)
def test_subreddit_specific_game_terms_are_classified(
    subreddit: str,
    title: str,
    category: str,
) -> None:
    result = classify_entry(entry(title, subreddit=subreddit))

    assert result.relevant
    assert category in result.categories

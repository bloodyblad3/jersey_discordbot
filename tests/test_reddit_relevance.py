from __future__ import annotations

import pytest

from jersey.parsers.rss import FeedEntry
from jersey.reddit_parser.relevance import classify_entry, is_relevant


def entry(
    title: str,
    summary: str = "",
    *,
    author: str = "player123",
    categories: tuple[str, ...] = (),
) -> FeedEntry:
    return FeedEntry(
        id="post-1",
        title=title,
        url="https://www.reddit.com/r/example/comments/post-1/title/",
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
        ("New characters revealed", "", "ANNOUNCEMENT"),
        ("Patch 4.2", "Weapon recoil and character balance changes.", "PATCH_NOTES"),
        ("Build notes", "The developers confirmed a new map for next season.", "OFFICIAL_NEWS"),
        ("Extracted strings", "Datamined voice lines for an unannounced character.", "DATAMINE"),
        ("Leaked content", "A new weapon and map appear in the next season.", "LEAK"),
        ("Developer confirmation", "The studio confirmed that the new raid launches next month.", "OFFICIAL_NEWS"),
    ],
)
def test_classifies_concrete_game_news(title: str, summary: str, category: str) -> None:
    result = classify_entry(entry(title, summary))
    assert result.relevant
    assert category in result.categories


def test_informal_headline_uses_game_context_from_summary() -> None:
    result = classify_entry(
        entry(
            "Something big is happening next week",
            "The studio is preparing a new character and gameplay mechanic for the game.",
        )
    )
    assert result.relevant
    assert "UPCOMING_CONTENT" in result.categories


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


@pytest.mark.parametrize(
    "title",
    [
        "Meme: patch notes are my sleep paralysis demon",
        "Fan art of my favorite character",
        "Cosplay from this weekend",
        "Gameplay clip from ranked",
        "Screenshot from photo mode",
        "Guide: how to beat the final boss",
        "My review after 100 hours",
        "What do you think about this character?",
        "Why is matchmaking so bad?",
        "Theory: maybe the next update has a new map",
    ],
)
def test_rejects_ordinary_user_content(title: str) -> None:
    assert not is_relevant(entry(title))


def test_question_with_no_concrete_information_is_rejected() -> None:
    result = classify_entry(entry("Did anyone hear about a possible new update?"))
    assert not result.relevant
    assert result.reason == "question without concrete news evidence"


def test_false_keyword_match_without_game_context_is_rejected() -> None:
    assert not is_relevant(entry("Official announcement: my new coffee machine"))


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


def test_author_is_used_as_official_source_context() -> None:
    result = classify_entry(
        entry(
            "A new map is coming",
            "The next game update includes a new arena.",
            author="Official Developer Team",
        )
    )
    assert result.relevant
    assert "OFFICIAL_NEWS" in result.categories

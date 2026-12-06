from __future__ import annotations

from jersey.parsers.reddit.relevance import classify_entry, priority_for_categories
from jersey.parsers.rss import FeedEntry


def _entry(title: str, summary: str = "") -> FeedEntry:
    return FeedEntry(
        id="sample",
        title=title,
        url="https://www.reddit.com/r/DotA2/comments/sample/post/",
        summary=summary,
        author="player",
        published=None,
        image_url=None,
        categories=(),
    )


def test_accepts_esports_tournament_results() -> None:
    result = classify_entry(
        _entry(
            "Team Alpha wins the championship finals",
            "The team defeated Team Beta in the tournament final.",
        )
    )

    assert result.relevant
    assert "ESPORTS_NEWS" in result.categories


def test_accepts_professional_roster_changes() -> None:
    result = classify_entry(
        _entry(
            "Team Alpha announces roster changes",
            "A new player joins the organization ahead of the next season.",
        )
    )

    assert result.relevant
    assert "ROSTER_CHANGE" in result.categories


def test_accepts_new_hidden_gameplay_mechanics() -> None:
    result = classify_entry(
        _entry(
            "Hidden mechanic discovered in the latest build",
            "Players found an undocumented interaction affecting gameplay.",
        )
    )

    assert result.relevant
    assert "GAMEPLAY_FINDING" in result.categories


def test_meme_demonstrating_a_concrete_exploit_is_not_rejected_as_noise() -> None:
    result = classify_entry(
        _entry(
            "Meme: exploit discovered in the latest build",
            "A reproducible interaction lets players bypass the normal game limit.",
        )
    )

    assert result.relevant
    assert "GAMEPLAY_FINDING" in result.categories or "BUG_FIXES" in result.categories


def test_useful_guide_with_new_mechanic_is_accepted_as_p4() -> None:
    result = classify_entry(
        _entry(
            "Advanced guide: new hidden mechanic and combo discovered",
            "This tutorial explains an undocumented interaction and how to reproduce it.",
        )
    )

    assert result.relevant
    assert "GUIDE" in result.categories
    assert priority_for_categories(result.categories) == "P4"


def test_ordinary_meme_remains_rejected() -> None:
    result = classify_entry(_entry("Funny meme about patch notes"))

    assert not result.relevant


def test_priority_mapping_uses_the_requested_p0_to_p7_scale() -> None:
    assert priority_for_categories({"OFFICIAL_NEWS"}) == "P0"
    assert priority_for_categories({"LEAK"}) == "P1"
    assert priority_for_categories({"GAMEPLAY_FINDING"}) == "P2"
    assert priority_for_categories({"ESPORTS_NEWS"}) == "P3"
    assert priority_for_categories({"GUIDE"}) == "P4"
    assert priority_for_categories({"MEME"}) == "P5"
    assert priority_for_categories({"DISCUSSION"}) == "P6"
    assert priority_for_categories({"OTHER"}) == "P7"

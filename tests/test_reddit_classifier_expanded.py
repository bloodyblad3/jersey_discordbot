from __future__ import annotations

from jersey.parsers.rss import FeedEntry
from jersey.reddit_parser.relevance import classify_entry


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


def test_ordinary_meme_remains_rejected() -> None:
    result = classify_entry(_entry("Funny meme about patch notes"))

    assert not result.relevant

from __future__ import annotations

import pytest

from jersey.utils.subreddit import normalize_subreddit


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Dota2", "dota2"),
        ("dOtA2", "dota2"),
        ("r/Dota2", "dota2"),
        ("R/Dota2/", "dota2"),
        ("https://www.reddit.com/r/Dota2/", "dota2"),
        ("https://reddit.com/r/Dota2", "dota2"),
        ("  Dota2  ", "dota2"),
        ("", ""),
    ],
)
def test_normalize_subreddit(value: str, expected: str) -> None:
    assert normalize_subreddit(value) == expected

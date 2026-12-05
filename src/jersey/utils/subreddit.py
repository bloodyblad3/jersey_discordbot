from __future__ import annotations


def normalize_subreddit(value: str) -> str:
    """Return the canonical subreddit key used by feeds and delivery records."""
    normalized = value.strip()
    folded = normalized.casefold()
    for prefix in (
        "https://www.reddit.com/r/",
        "https://reddit.com/r/",
        "http://www.reddit.com/r/",
        "http://reddit.com/r/",
        "r/",
    ):
        if folded.startswith(prefix):
            normalized = normalized[len(prefix) :]
            break
    return normalized.strip().strip("/").casefold()

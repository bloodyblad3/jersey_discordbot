from jersey.parsers.rss import FeedEntry
from jersey.reddit_parser.client import is_relevant


def make_entry(title: str, categories: tuple[str, ...] = ()) -> FeedEntry:
    return FeedEntry(
        id="post-1",
        title=title,
        url="https://reddit.com/r/example/1",
        summary="summary",
        author="author",
        published=None,
        image_url=None,
        categories=categories,
    )


def test_keyword_filter_matches_existing_jersey_terms() -> None:
    assert is_relevant(make_entry("Official patch notes are live"))


def test_keyword_filter_ignores_unrelated_posts() -> None:
    assert not is_relevant(make_entry("Funny cat compilation"))


def test_configured_flair_allow_list_is_applied() -> None:
    assert is_relevant(make_entry("Update: balance changes", ("Patch",)), ["Patch"])
    assert not is_relevant(make_entry("Update: balance changes", ("Discussion",)), ["Patch"])

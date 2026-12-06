from jersey.parsers.rss import FeedEntry
from jersey.parsers.reddit.client import is_relevant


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


def test_accepts_official_news_and_patch_notes() -> None:
    assert is_relevant(make_entry("Official patch notes are live"))
    assert is_relevant(make_entry("Developer update: balance changes"))
    assert is_relevant(make_entry("Version 2.4.1 is now available"))
    assert is_relevant(make_entry("Official release date announced"))


def test_accepts_datamines_leaks_and_announcements() -> None:
    assert is_relevant(make_entry("New files found in the latest datamine"))
    assert is_relevant(make_entry("Leaked content reveals the next expansion"))
    assert is_relevant(make_entry("Official announcement: new season"))


def test_rejects_memes_discussion_and_unrelated_content() -> None:
    assert not is_relevant(make_entry("Funny meme about patch notes"))
    assert not is_relevant(make_entry("Patch notes discussion"))
    assert not is_relevant(make_entry("Look at this gameplay clip"))
    assert not is_relevant(make_entry("My fan art of the new hero"))
    assert not is_relevant(make_entry("Community poll about the next update"))


def test_rejects_discussion_and_speculation_markers_in_titles() -> None:
    assert not is_relevant(make_entry("Official announcement discussion"))
    assert not is_relevant(make_entry("Leaked content speculation"))
    assert not is_relevant(make_entry("Official update gameplay clip"))
    assert not is_relevant(make_entry("Official reveal: my opinion"))


def test_rss_categories_are_not_mistaken_for_post_flairs() -> None:
    # The Atom category can identify the subreddit, not a post's flair.
    assert not is_relevant(make_entry("Something changed", ("News",)))
    assert is_relevant(make_entry("Official patch notes", ("Meme",)))

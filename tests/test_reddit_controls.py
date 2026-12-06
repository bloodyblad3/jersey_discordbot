from __future__ import annotations

from jersey.parsers.reddit.client import select_new_entries
from jersey.parsers.reddit.state import RedditStateStore
from jersey.parsers.rss import FeedEntry


def _entry(post_id: str, title: str, summary: str = "") -> FeedEntry:
    return FeedEntry(
        id=post_id,
        title=title,
        url=f"https://www.reddit.com/r/example/comments/{post_id}/post/",
        summary=summary,
        author="player",
        published=None,
        image_url=None,
        categories=(),
    )


def _queued(post_id: str, feed_key: str) -> dict[str, str]:
    return {
        "post_id": post_id,
        "title": "Patch notes",
        "url": f"https://reddit.com/r/example/{post_id}",
        "summary": "Balance changes",
        "feed_key": feed_key,
    }


def test_per_feed_category_policy_accepts_only_selected_topics() -> None:
    patch = _entry(
        "patch",
        "Official patch notes are live",
        "The weapon balance changes are now available.",
    )
    leak = _entry(
        "leak",
        "Leaked new character abilities",
        "Datamined ability files were found in the current game build.",
    )

    assert [item.id for item in select_new_entries([patch, leak], None, {"PATCH_NOTES"})] == [
        "patch"
    ]
    assert [item.id for item in select_new_entries([patch, leak], None, {"LEAK", "DATAMINE"})] == [
        "leak"
    ]


def test_empty_category_policy_keeps_critical_hotfixes() -> None:
    ordinary = _entry("ordinary", "Official patch notes are live", "Weapon balance changes.")
    hotfix = _entry(
        "hotfix",
        "Hotfix deployed to fix login crashes",
        "The developers deployed an emergency fix for server crashes.",
    )

    selected = select_new_entries([ordinary, hotfix], None, set())

    assert [item.id for item in selected] == ["hotfix"]


def test_default_category_policy_keeps_all_classified_topics() -> None:
    patch = _entry(
        "patch",
        "Official patch notes are live",
        "The weapon balance changes are now available.",
    )
    leak = _entry(
        "leak",
        "Leaked new character abilities",
        "Datamined ability files were found in the current game build.",
    )

    assert [item.id for item in select_new_entries([patch, leak], None)] == ["patch", "leak"]


def test_category_policy_still_respects_cursor_boundary() -> None:
    newer = _entry("newer", "Official patch notes are live", "Weapon balance changes.")
    cursor = _entry("cursor", "Official patch notes are live", "Weapon balance changes.")
    older = _entry("older", "Official patch notes are live", "Weapon balance changes.")

    selected = select_new_entries([newer, cursor, older], "cursor", {"PATCH_NOTES"})

    assert [item.id for item in selected] == ["newer"]


def test_queue_claim_can_be_scoped_to_enabled_feed_keys(tmp_path) -> None:
    store = RedditStateStore(tmp_path / "state.sqlite3")
    assert store.enqueue("1:enabled", _queued("post-enabled", "1:enabled"))
    assert store.enqueue("1:disabled", _queued("post-disabled", "1:disabled"))

    claimed = store.claim_pending(feed_keys=["1:enabled"])

    assert [item["post_id"] for item in claimed] == ["post-enabled"]
    assert store.claim_pending(feed_keys=["1:disabled"])[0]["post_id"] == "post-disabled"


def test_empty_feed_scope_never_claims_disabled_queue_items(tmp_path) -> None:
    store = RedditStateStore(tmp_path / "state.sqlite3")
    assert store.enqueue("1:disabled", _queued("post-disabled", "1:disabled"))

    assert store.claim_pending(feed_keys=[]) == []
    assert store.claim_pending()[0]["post_id"] == "post-disabled"


def test_classification_history_upserts_and_reports_recent_decisions(tmp_path) -> None:
    store = RedditStateStore(tmp_path / "state.sqlite3")
    args = {
        "feed_key": "1:example",
        "post_id": "post-1",
        "subreddit": "example",
        "title": "Patch notes",
        "url": "https://reddit.com/r/example/post-1",
        "rss_tags": ["News"],
        "categories": ["PATCH_NOTES"],
        "decision": "ACCEPT",
        "reason": "title:PATCH_NOTES",
    }
    store.record_classification(**args)
    store.record_classification(**{**args, "decision": "REJECT", "reason": "category policy"})

    recent = store.get_recent_classifications(limit=10)
    stats = store.get_classification_stats(days=7)

    assert len(recent) == 1
    assert recent[0]["decision"] == "REJECT"
    assert recent[0]["rss_tags"] == ["News"]
    assert recent[0]["categories"] == ["PATCH_NOTES"]
    assert stats == {"accepted": 0, "rejected": 1}

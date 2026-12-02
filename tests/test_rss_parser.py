from __future__ import annotations

import pytest

from jersey.parsers.rss import RSSParseError, parse_feed


FEED = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>Test feed</title>
<item>
  <title>Patch 1.2 released</title>
  <link>https://example.com/posts/1</link>
  <guid>entry-1</guid>
  <description><![CDATA[<p>Balance changes &amp; fixes</p><img src="https://example.com/image.png">]]></description>
  <category>Update</category>
</item>
</channel></rss>"""


def test_parse_feed_normalises_rss_entry() -> None:
    entries = parse_feed(FEED, "https://example.com/feed.xml")
    assert len(entries) == 1
    entry = entries[0]
    assert entry.id == "entry-1"
    assert entry.title == "Patch 1.2 released"
    assert entry.summary == "Balance changes & fixes"
    assert entry.categories == ("Update",)
    assert entry.image_url == "https://example.com/image.png"


def test_parse_feed_supports_missing_optional_fields() -> None:
    entries = parse_feed(
        "<rss version='2.0'><channel><item><guid>id-only</guid></item></channel></rss>"
    )
    assert entries[0].id == "id-only"
    assert entries[0].title == "Без заголовка"
    assert entries[0].summary == ""
    assert entries[0].image_url is None


def test_malformed_feed_without_entries_is_reported() -> None:
    with pytest.raises(RSSParseError):
        parse_feed("not an XML or RSS document")

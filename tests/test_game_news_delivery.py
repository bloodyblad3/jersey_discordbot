from __future__ import annotations

from jersey.cogs.game_news import _select_articles_for_delivery


def _article(article_id: str, published_at: int) -> dict[str, object]:
    return {"id": article_id, "published_at": published_at}


def test_first_delivery_includes_only_new_articles_and_one_latest_historical_article() -> None:
    articles = [
        _article("oldest", 100),
        _article("newest-old", 250),
        _article("newer", 450),
        _article("newest", 600),
    ]

    selected = _select_articles_for_delivery(articles, 400, has_previous_delivery=False)

    assert [item["id"] for item in selected] == ["newest", "newer", "newest-old"]


def test_subsequent_deliveries_never_backfill_historical_articles() -> None:
    articles = [
        _article("old", 250),
        _article("new", 450),
    ]

    selected = _select_articles_for_delivery(articles, 400, has_previous_delivery=True)

    assert [item["id"] for item in selected] == ["new"]


def test_first_delivery_does_not_duplicate_historical_article_when_none_exist() -> None:
    articles = [_article("new", 450)]

    selected = _select_articles_for_delivery(articles, 400, has_previous_delivery=False)

    assert [item["id"] for item in selected] == ["new"]

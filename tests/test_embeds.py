from jersey.utils.embeds import FOOTER_TEXT, JERSEY_RED, create_embed, create_reddit_embed


def test_default_embed_preserves_jersey_style() -> None:
    embed = create_embed("Title", "Description")
    assert embed.title == "Title"
    assert embed.description == "Description"
    assert embed.color is not None
    assert embed.color.value == JERSEY_RED
    assert embed.footer.text == FOOTER_TEXT


def test_reddit_embed_uses_normalised_post_data() -> None:
    embed = create_reddit_embed(
        {
            "title": "Patch notes",
            "summary": "A short summary",
            "url": "https://reddit.com/r/example/1",
            "author": "poster",
            "image_url": "https://example.com/image.png",
            "subreddit": "example",
            "post_id": "post-1",
        },
        None,
    )
    assert embed.title == "Patch notes"
    assert embed.url == "https://reddit.com/r/example/1"
    assert embed.author.name == "u/poster"
    assert embed.image.url == "https://example.com/image.png"
    assert embed.footer.text is not None
    assert "r/example" in embed.footer.text


def test_reddit_embed_truncates_long_summaries_with_ellipsis() -> None:
    embed = create_reddit_embed(
        {
            "title": "Patch notes",
            "summary": "x" * 500,
            "url": "https://reddit.com/r/example/1",
            "author": "poster",
        },
        None,
    )
    assert embed.description is not None
    assert embed.description == ("x" * 397) + "..."
    assert len(embed.description) == 400

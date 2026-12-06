from __future__ import annotations

import pytest

from jersey.cogs.game_news import validate_game_news_source_input


def test_steam_source_requires_name_and_valid_app_id() -> None:
    assert validate_game_news_source_input("Dota 2", "steam", "570") == ("Dota 2", "steam", 570)
    with pytest.raises(ValueError, match="название игры"):
        validate_game_news_source_input("", "steam", "570")
    with pytest.raises(ValueError, match="AppID"):
        validate_game_news_source_input("Dota 2", "steam", "not-an-id")


def test_epic_source_is_canonical_fortnite_without_app_id() -> None:
    assert validate_game_news_source_input("", "epic", "") == ("Fortnite", "epic", 0)
    assert validate_game_news_source_input("fortnite", "EPIC", "") == ("Fortnite", "epic", 0)
    assert validate_game_news_source_input("Fortnite", "", "") == ("Fortnite", "epic", 0)
    assert validate_game_news_source_input("Fortnite", "steam", "") == ("Fortnite", "epic", 0)


def test_epic_source_rejects_wrong_game_or_steam_app_id() -> None:
    with pytest.raises(ValueError, match="только.*Fortnite"):
        validate_game_news_source_input("Rocket League", "epic", "")
    with pytest.raises(ValueError, match="Steam AppID"):
        validate_game_news_source_input("Fortnite", "steam", "123")


def test_unknown_provider_is_rejected() -> None:
    with pytest.raises(ValueError, match="steam.*epic"):
        validate_game_news_source_input("Fortnite", "origin", "")

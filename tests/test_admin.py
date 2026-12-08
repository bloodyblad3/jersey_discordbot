from __future__ import annotations

import pytest

from jersey.cogs.admin import AdminCog, _selected_component_id, _selected_component_ids


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (None, None),
        ({}, None),
        ({"values": []}, None),
        ({"values": ["123456789"]}, 123456789),
        ({"values": ["not-a-snowflake"]}, None),
        ({"values": [None]}, None),
    ],
)
def test_selected_component_id_handles_missing_and_invalid_values(data, expected) -> None:
    assert _selected_component_id(data) == expected


def test_selected_component_ids_preserve_multiple_unique_role_ids() -> None:
    assert _selected_component_ids({"values": ["12", "34", "12", "bad", "-1"]}) == [12, 34]


def test_admin_is_a_group_with_panel_and_clear_subcommands() -> None:
    import discord

    group = next(command for command in AdminCog.__cog_app_commands__ if command.name == "admin")
    assert isinstance(group, discord.app_commands.Group)
    assert {command.name for command in group.commands} == {"panel", "clear"}
    clear = next(command for command in group.commands if command.name == "clear")
    assert isinstance(clear, discord.app_commands.Command)
    assert clear.guild_only


def test_clear_checks_permissions_and_uses_discord_purge_limits() -> None:
    import inspect

    from jersey.cogs.admin import AdminCog

    group = next(command for command in AdminCog.__cog_app_commands__ if command.name == "admin")
    assert isinstance(group, discord.app_commands.Group)
    clear = next(command for command in group.commands if command.name == "clear")
    assert isinstance(clear, discord.app_commands.Command)
    source = inspect.getsource(clear.callback)
    assert "app_commands.Range[int, 1, 100]" in source
    assert "manage_messages" in source
    assert "read_message_history" in source
    assert "purge(" in source
    assert "bulk=True" in source

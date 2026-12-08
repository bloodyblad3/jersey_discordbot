from __future__ import annotations

import discord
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


def test_admin_is_a_single_guild_slash_command() -> None:
    command = next(command for command in AdminCog.__cog_app_commands__ if command.name == "admin")
    assert isinstance(command, discord.app_commands.Command)
    assert command.guild_only


def test_message_cleanup_is_part_of_the_admin_panel() -> None:
    import inspect

    from jersey.cogs.admin import AdminPanelView, ClearMessagesModal

    assert "clear" in AdminPanelView.SECTIONS
    source = inspect.getsource(ClearMessagesModal.on_submit)
    assert "manage_messages" in source
    assert "read_message_history" in source
    assert "purge(" in source
    assert "bulk=True" in source
    assert "1 <= amount <= 100" in source

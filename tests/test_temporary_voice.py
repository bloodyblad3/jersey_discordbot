from __future__ import annotations

from discord import app_commands

import jersey.cogs.temporary_voice


def test_voice_group_exposes_setup_and_owner_controls() -> None:
    group = next(
        command
        for command in jersey.cogs.temporary_voice.TemporaryVoiceCog.__cog_app_commands__
        if command.name == "voice"
    )
    assert isinstance(group, app_commands.Group)
    assert {command.name for command in group.commands} == {
        "setup",
        "disable",
        "limit",
        "rename",
        "lock",
        "unlock",
        "allow",
        "deny",
    }

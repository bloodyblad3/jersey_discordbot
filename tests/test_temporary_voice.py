from __future__ import annotations

from discord import app_commands

import jersey.cogs.temporary_voice
from jersey.models import TemporaryVoiceRoom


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



def test_temporary_voice_model_defaults_to_timezone_aware_created_at() -> None:
    room = TemporaryVoiceRoom(
        channel_id=1,
        guild_id=2,
        owner_id=3,
    )
    assert room.created_at.tzinfo is not None
    assert room.created_at.utcoffset() is not None

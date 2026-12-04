from __future__ import annotations

import jersey.cogs.temporary_voice


def test_voice_group_exposes_setup_and_owner_controls() -> None:
    groups = {
        command.name: command
        for command in jersey.cogs.temporary_voice.TemporaryVoiceCog.__cog_app_commands__
    }
    assert "voice" in groups
    assert {command.name for command in groups["voice"].commands} == {
        "setup",
        "disable",
        "limit",
        "rename",
        "lock",
        "unlock",
        "allow",
        "deny",
    }

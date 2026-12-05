from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import discord
import pytest

from jersey.permissions import (
    can_manage_bot,
    can_manage_reddit,
    can_manage_roles,
    can_manage_voice,
    is_guild_admin,
    is_guild_owner,
)


def actor(
    user_id: int, *, administrator: bool = False, guild_owner_id: int = 100
) -> discord.Interaction:
    member = SimpleNamespace(
        id=user_id, guild_permissions=SimpleNamespace(administrator=administrator)
    )
    guild = SimpleNamespace(owner_id=guild_owner_id)
    return cast(discord.Interaction, SimpleNamespace(user=member, guild=guild))


@pytest.mark.parametrize(
    "check", [is_guild_admin, can_manage_roles, can_manage_reddit, can_manage_voice]
)
def test_guild_owner_can_manage_own_guild(check) -> None:
    assert check(actor(100))


def test_application_owner_is_not_implicitly_guild_owner() -> None:
    # Application owner ID 200 is intentionally not an input to guild policy.
    interaction = actor(200, guild_owner_id=100)
    assert not is_guild_owner(interaction)
    assert not is_guild_admin(interaction)


def test_guild_administrator_can_manage_guild_but_is_not_owner() -> None:
    interaction = actor(300, administrator=True)
    assert not is_guild_owner(interaction)
    assert is_guild_admin(interaction)


def test_ordinary_member_cannot_manage_guild() -> None:
    interaction = actor(400)
    assert not is_guild_owner(interaction)
    assert not is_guild_admin(interaction)


@pytest.mark.parametrize(
    "check", [is_guild_owner, is_guild_admin, can_manage_roles, can_manage_reddit, can_manage_voice]
)
def test_guild_checks_reject_missing_guild_context(check) -> None:
    interaction = cast(
        discord.Interaction, SimpleNamespace(user=SimpleNamespace(id=100), guild=None)
    )
    assert not check(interaction)


def test_only_guild_owner_can_manage_guild_scoped_bot_settings() -> None:
    assert can_manage_bot(actor(100))
    assert not can_manage_bot(actor(200))
    assert not can_manage_bot(actor(300, administrator=True))


@pytest.mark.parametrize(
    "check", [is_guild_admin, can_manage_roles, can_manage_reddit, can_manage_voice]
)
def test_guild_administrator_can_manage_allowed_server_features(check) -> None:
    assert check(actor(300, administrator=True))


@pytest.mark.parametrize(
    "check", [can_manage_roles, can_manage_reddit, can_manage_voice, can_manage_bot]
)
def test_application_owner_without_guild_privileges_gets_no_server_access(check) -> None:
    assert not check(actor(200, guild_owner_id=100))

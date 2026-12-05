from __future__ import annotations

import inspect

import discord

import jersey.cogs.commands.roles as roles


def test_role_panel_create_is_generic_embed_without_reaction_mode() -> None:
    assert not hasattr(roles.RolesCommandsCog, "reaction")
    source = inspect.getsource(roles.RolesCommandsCog.create_role_panel.callback)
    assert "panel_type" not in source
    assert "GameRolePanel" in source
    assert "ReactionRoleMessage" not in source


def test_role_commands_keep_game_role_and_join_role_management() -> None:
    names = {command.name for command in roles.RolesCommandsCog.__cog_app_commands__}
    assert "roles" in names
    assert "create" in names
    create_group = next(
        command
        for command in roles.RolesCommandsCog.__cog_app_commands__
        if command.name == "create"
    )
    assert isinstance(create_group, discord.app_commands.Group)
    assert {command.name for command in create_group.commands} == {"embed"}
    group = next(
        command
        for command in roles.RolesCommandsCog.__cog_app_commands__
        if command.name == "roles"
    )
    assert isinstance(group, discord.app_commands.Group)
    assert {command.name for command in group.commands} == {"game", "join", "give"}

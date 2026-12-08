from __future__ import annotations

import inspect

import discord

import jersey.cogs.commands.roles as roles


def test_role_panel_create_is_generic_embed_without_reaction_mode() -> None:
    assert not hasattr(roles.RolesCommandsCog, "reaction")
    source = inspect.getsource(roles.RolesCommandsCog.create_embed_message.callback)
    assert "panel_type" not in source
    assert "GameRolePanel" not in source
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
    assert {command.name for command in create_group.commands} == {"embed", "image", "edit"}
    group = next(
        command
        for command in roles.RolesCommandsCog.__cog_app_commands__
        if command.name == "roles"
    )
    assert isinstance(group, discord.app_commands.Group)
    assert {command.name for command in group.commands} == {"game"}


def test_game_role_panel_is_attached_to_an_existing_create_embed_message() -> None:
    source = inspect.getsource(roles.RolesCommandsCog.add_game_role.callback)
    assert "channel.fetch_message(int(message_id))" in source
    assert "message.author.id != self.bot.user.id" in source
    assert "GameRolePanel(" in source
    group = next(
        command
        for command in roles.RolesCommandsCog.__cog_app_commands__
        if command.name == "roles"
    )
    assert isinstance(group, discord.app_commands.Group)
    game = next(command for command in group.commands if command.name == "game")
    assert isinstance(game, discord.app_commands.Group)
    assert {command.name for command in game.commands} == {"add", "remove"}


def test_regular_embed_publication_does_not_use_database_or_message_id() -> None:
    create = next(
        command
        for command in roles.RolesCommandsCog.__cog_app_commands__
        if command.name == "create"
    )
    assert isinstance(create, discord.app_commands.Group)
    embed = next(command for command in create.commands if command.name == "embed")
    assert isinstance(embed, discord.app_commands.Command)
    source = inspect.getsource(embed.callback)
    assert "get_session" not in source
    assert "GameRolePanel" not in source
    assert "message.id" not in source


def test_multiple_role_assignment_checks_hierarchy_and_reports_partial_results() -> None:
    source = inspect.getsource(roles.RolesCommandsCog.give_roles)
    assert "role >= bot_member.top_role" in source
    assert "role >= actor.top_role" in source
    assert "discord.Forbidden" in source
    assert "discord.HTTPException" in source
    assert "**Не удалось выдать:**" in source


def test_image_publication_is_attachment_based_and_database_independent() -> None:
    source = inspect.getsource(roles.RolesCommandsCog.create_image.callback)
    assert "discord.Attachment" in source
    assert "attach_files" in source
    assert "get_session" not in source


def test_embed_edit_copies_existing_embed_and_does_not_use_database() -> None:
    source = inspect.getsource(roles.RolesCommandsCog.edit_embed.callback)
    assert "message.embeds[0].copy()" in source
    assert "message.edit(embed=embed)" in source
    assert "get_session" not in source
    assert "message.author.id" in source


def test_embed_edit_command_is_registered_in_create_group() -> None:
    create = next(
        command
        for command in roles.RolesCommandsCog.__cog_app_commands__
        if command.name == "create"
    )
    assert isinstance(create, discord.app_commands.Group)
    edit = next(command for command in create.commands if command.name == "edit")
    assert isinstance(edit, discord.app_commands.Command)
    assert edit.guild_only

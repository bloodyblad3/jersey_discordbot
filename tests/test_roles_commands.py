from __future__ import annotations

import inspect

import discord

import jersey.cogs.commands.roles as roles_module


def test_role_panel_create_is_generic_embed_without_reaction_mode() -> None:
    assert not hasattr(roles_module.RolesCommandsCog, "reaction")
    source = inspect.getsource(roles_module.RolesCommandsCog.create_embed_message.callback)
    assert "panel_type" not in source
    assert "GameRolePanel" not in source
    assert "ReactionRoleMessage" not in source


def test_roles_is_a_single_admin_panel_command() -> None:
    roles = next(
        command
        for command in roles_module.RolesCommandsCog.__cog_app_commands__
        if command.name == "roles"
    )
    assert isinstance(roles, discord.app_commands.Command)
    assert roles.guild_only
    assert roles.default_permissions is not None
    assert roles.default_permissions.administrator
    assert roles_module.can_manage_roles in roles.checks
    embeds = next(
        command
        for command in roles_module.RolesCommandsCog.__cog_app_commands__
        if command.name == "embeds"
    )
    assert isinstance(embeds, discord.app_commands.Group)
    assert {command.name for command in embeds.commands} == {"create", "image", "edit"}


def test_roles_panel_supports_multiple_roles_and_existing_embed_messages() -> None:
    source = inspect.getsource(roles_module.RolesPanelView)
    assert "discord.ui.RoleSelect" in source
    assert "max_values=25" in source
    assert "_safe_self_assignable" in source
    assert "_find_message_channel(guild, self.message_id)" in source
    assert "GameRolePanel" in source
    assert "message.edit(view=GameRoleView" in source
    assert "self.bot.add_view" in source


def test_roles_panel_keeps_add_and_remove_as_panel_actions() -> None:
    source = inspect.getsource(roles_module.RolesPanelView)
    assert "_add_selected" in source
    assert "_remove_selected" in source
    assert "self.selected_role_ids" in source
    assert "self.registered_roles" in source
    assert "default_values=selected_defaults" in source
    assert "RoleLabelsModal" in source
    assert "_refresh_admin_panel" in source
    assert "edit_original_response" in source
    assert "interaction.message.edit" not in source
    assert "discord.NotFound" in source
    assert "Переименовать выбранные" in source
    assert "self.custom_labels.update(pending)" in source
    assert "self.rename_offset" in source
    assert "selected_roles[self.rename_offset : self.rename_offset + 5]" in source
    assert "Убрать выбранные" in source
    assert "RoleLabelsModal" in source
    assert "self.selected_role_ids.clear()" not in source


def test_regular_embed_publication_does_not_use_database_or_message_id() -> None:
    embeds = next(
        command
        for command in roles_module.RolesCommandsCog.__cog_app_commands__
        if command.name == "embeds"
    )
    assert isinstance(embeds, discord.app_commands.Group)
    embed = next(command for command in embeds.commands if command.name == "create")
    assert isinstance(embed, discord.app_commands.Command)
    source = inspect.getsource(embed.callback)
    assert "get_session" not in source
    assert "GameRolePanel" not in source
    assert "message.id" not in source


def test_multiple_role_assignment_checks_hierarchy_and_reports_partial_results() -> None:
    source = inspect.getsource(roles_module.RolesCommandsCog.give_roles)
    assert "role >= bot_member.top_role" in source
    assert "role >= actor.top_role" in source
    assert "discord.Forbidden" in source
    assert "discord.HTTPException" in source
    assert "**Не удалось выдать:**" in source


def test_image_publication_is_attachment_based_and_database_independent() -> None:
    source = inspect.getsource(roles_module.RolesCommandsCog.create_image.callback)
    assert "discord.Attachment" in source
    assert "attach_files" in source
    assert "get_session" not in source


def test_embed_edit_copies_existing_embed_and_does_not_use_database() -> None:
    source = inspect.getsource(roles_module.RolesCommandsCog.edit_embed.callback)
    assert "message.embeds[0].copy()" in source
    assert "message.edit(embed=embed)" in source
    assert "get_session" not in source
    assert "message.author.id" in source


def test_embed_edit_command_is_registered_in_embeds_group() -> None:
    embeds = next(
        command
        for command in roles_module.RolesCommandsCog.__cog_app_commands__
        if command.name == "embeds"
    )
    assert isinstance(embeds, discord.app_commands.Group)
    edit = next(command for command in embeds.commands if command.name == "edit")
    assert isinstance(edit, discord.app_commands.Command)
    assert edit.guild_only


def test_message_lookup_supports_message_id_without_channel_picker() -> None:
    source = inspect.getsource(roles_module.RolesPanelView)
    lookup = inspect.getsource(roles_module._find_message_channel)
    assert "discord.ui.ChannelSelect" not in source
    assert "guild.text_channels" in lookup
    assert "channel.fetch_message(message_id)" in lookup


def test_role_labels_modal_supports_individual_names_in_batches_of_five() -> None:
    source = inspect.getsource(roles_module.RoleLabelsModal)
    assert "discord.ui.TextInput" in source
    assert "self.add_item(field)" in source
    assert "max_length=100" in source
    assert "required=False" in source
    assert "view._save_role_labels(interaction, labels)" in source

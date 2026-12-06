from __future__ import annotations

import pytest
from discord import app_commands

from jersey.bot import EXTENSIONS, JerseyBot
from jersey.cogs.commands.owner import OwnerCommandsCog
from jersey.cogs.commands.reddit import RedditCommandsCog
from jersey.cogs.commands.roles import RolesCommandsCog
from jersey.cogs.polls import PollsCog
from jersey.cogs.reddit import RedditCog
from jersey.cogs.reminders import RemindersCog


def _group(
    commands: list[app_commands.Command | app_commands.Group], name: str
) -> app_commands.Group:
    command = next(item for item in commands if item.name == name)
    assert isinstance(command, app_commands.Group)
    return command


def _command(group: app_commands.Group, name: str) -> app_commands.Command:
    command = next(item for item in group.commands if item.name == name)
    assert isinstance(command, app_commands.Command)
    return command


def test_bot_requests_only_required_gateway_intents() -> None:
    bot = JerseyBot()
    assert bot.intents.guilds
    assert not bot.intents.message_content
    assert bot.intents.members
    assert bot.tree.on_error == bot.on_app_command_error


def test_bot_restart_flag_defaults_to_false() -> None:
    bot = JerseyBot()
    assert bot.restart_requested is False


def test_expected_extensions_are_registered() -> None:
    assert set(EXTENSIONS) == {
        "jersey.cogs.reddit",
        "jersey.cogs.game_news",
        "jersey.cogs.community",
        "jersey.cogs.commands.reddit",
        "jersey.cogs.commands.roles",
        "jersey.cogs.commands.owner",
        "jersey.cogs.polls",
        "jersey.cogs.reminders",
        "jersey.cogs.temporary_voice",
    }


def test_slash_commands_are_grouped_by_purpose() -> None:
    reddit = next(
        command for command in RedditCommandsCog.__cog_app_commands__ if command.name == "reddit"
    )
    assert isinstance(reddit, app_commands.Command)
    assert reddit.default_permissions is not None
    assert reddit.default_permissions.administrator
    assert reddit.guild_only
    roles = _group(RolesCommandsCog.__cog_app_commands__, "roles")
    owner = _group(OwnerCommandsCog.__cog_app_commands__, "bot")

    assert reddit.name == "reddit"
    assert reddit.description == "Открыть панель управления Reddit Jersey"
    role_groups = {
        command.name: command
        for command in roles.commands
        if isinstance(command, app_commands.Group)
    }
    assert set(role_groups) == {"game", "join"}
    create = _group(RolesCommandsCog.__cog_app_commands__, "create")
    assert {command.name for command in create.commands} == {"embed"}
    assert {command.name for command in role_groups["game"].commands} == {"add", "remove"}
    assert {command.name for command in role_groups["join"].commands} == {"set", "clear"}
    assert {command.name for command in owner.commands} == {
        "ping",
        "status",
        "restart",
        "shutdown",
    }
    assert any(command.name == "help" for command in OwnerCommandsCog.__cog_app_commands__)


def test_reddit_poll_interval_uses_configured_default() -> None:
    assert RedditCog.check_feeds.minutes == 48


def test_bot_controls_are_server_owner_only() -> None:
    import inspect

    owner = _group(OwnerCommandsCog.__cog_app_commands__, "bot")
    commands = {name: _command(owner, name) for name in ("ping", "status", "restart", "shutdown")}
    for name in ("ping", "status"):
        permissions = commands[name].default_permissions
        assert permissions is not None
        assert permissions.administrator
        assert commands[name].guild_only
    for name in ("restart", "shutdown"):
        assert commands[name].default_permissions is None
        assert not commands[name].guild_only
    assert "can_manage_bot(interaction)" in inspect.getsource(commands["ping"].callback)
    assert "can_manage_bot(interaction)" in inspect.getsource(commands["status"].callback)
    for name in ("restart", "shutdown"):
        assert "await self.bot.is_owner(interaction.user)" in inspect.getsource(
            commands[name].callback
        )
    status_source = inspect.getsource(commands["status"].callback)
    assert "guilds = 1" in status_source
    assert "sum(guild.member_count or 0 for guild in self.bot.guilds)" not in status_source


def test_reddit_and_role_management_use_centralized_guild_admin_check() -> None:
    from jersey.permissions import can_manage_reddit, can_manage_roles

    reddit = next(
        command for command in RedditCommandsCog.__cog_app_commands__ if command.name == "reddit"
    )
    assert isinstance(reddit, app_commands.Command)
    assert reddit.default_permissions is not None
    assert reddit.default_permissions.administrator
    assert can_manage_reddit in reddit.checks
    roles = _group(RolesCommandsCog.__cog_app_commands__, "roles")
    give = _command(roles, "give")
    assert can_manage_roles in give.checks
    create = _group(RolesCommandsCog.__cog_app_commands__, "create")
    create_embed = _command(create, "embed")
    assert can_manage_roles in create_embed.checks
    for group in roles.commands:
        if isinstance(group, app_commands.Group):
            assert all(
                isinstance(command, app_commands.Command)
                and command.default_permissions is not None
                and command.default_permissions.administrator
                and can_manage_roles in command.checks
                for command in group.commands
            )


def test_reminder_and_poll_parameters_have_plain_language_hints() -> None:
    from jersey.cogs.polls import PollsCog

    remind = _group(RemindersCog.__cog_app_commands__, "remind")
    reminder_create = next(command for command in remind.commands if command.name == "create")
    assert isinstance(reminder_create, app_commands.Command)
    reminder_parameters = {
        parameter.name: parameter.description for parameter in reminder_create.parameters
    }
    assert "DD.MM.YYYY HH:MM" in reminder_parameters["when"]
    assert "Что нужно напомнить" in reminder_parameters["title"]

    poll = _group(PollsCog.__cog_app_commands__, "poll")
    poll_create = next(command for command in poll.commands if command.name == "create")
    assert isinstance(poll_create, app_commands.Command)
    poll_parameters = {
        parameter.name: parameter.description for parameter in poll_create.parameters
    }
    assert "через |" in poll_parameters["options"]


def test_poll_and_voice_administration_use_explicit_guild_policy() -> None:
    import inspect

    from jersey.cogs.polls import PollsCog
    from jersey.cogs.temporary_voice import TemporaryVoiceCog
    from jersey.permissions import can_manage_voice, is_guild_admin

    poll = _group(PollsCog.__cog_app_commands__, "poll")
    poll_list = _command(poll, "list")
    assert is_guild_admin in poll_list.checks

    voice = _group(TemporaryVoiceCog.__cog_app_commands__, "voice")
    setup = _command(voice, "setup")
    assert can_manage_voice in setup.checks
    assert "can_manage_voice(interaction)" in inspect.getsource(setup.callback)


def test_poll_close_and_reminder_cancel_use_centralized_admin_policy() -> None:
    import inspect

    poll = _group(PollsCog.__cog_app_commands__, "poll")
    close_poll = _command(poll, "close")
    assert "is_guild_admin(interaction)" in inspect.getsource(close_poll.callback)

    reminders = _group(RemindersCog.__cog_app_commands__, "remind")
    cancel_reminder = _command(reminders, "cancel")
    assert "is_guild_admin(interaction)" in inspect.getsource(cancel_reminder.callback)


@pytest.mark.asyncio
async def test_custom_permission_failure_returns_safe_user_message(monkeypatch) -> None:
    from types import SimpleNamespace
    from typing import cast
    from unittest.mock import AsyncMock

    import discord

    from jersey import bot as bot_module

    send = AsyncMock()
    monkeypatch.setattr(bot_module, "send_embed", send)
    instance = JerseyBot()
    interaction = cast(
        discord.Interaction,
        SimpleNamespace(
            command=None,
            response=SimpleNamespace(is_done=lambda: False),
        ),
    )
    await instance.on_app_command_error(interaction, app_commands.CheckFailure())
    sent_args = send.await_args
    assert sent_args is not None
    assert "нет доступа" in sent_args.args[2]

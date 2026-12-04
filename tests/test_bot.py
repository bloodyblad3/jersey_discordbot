from __future__ import annotations

from discord import app_commands

from jersey.bot import EXTENSIONS, JerseyBot
from jersey.cogs.commands.channels import ChannelsCommandsCog
from jersey.cogs.commands.owner import OwnerCommandsCog
from jersey.cogs.commands.reddit import RedditCommandsCog
from jersey.cogs.commands.roles import RolesCommandsCog
from jersey.cogs.reddit import RedditCog


def _group(
    commands: list[app_commands.Command | app_commands.Group], name: str
) -> app_commands.Group:
    command = next(item for item in commands if item.name == name)
    assert isinstance(command, app_commands.Group)
    return command


def test_bot_requests_only_required_gateway_intents() -> None:
    bot = JerseyBot()
    assert bot.intents.guilds
    assert bot.intents.guild_reactions
    assert not bot.intents.message_content
    assert bot.intents.members
    assert bot.tree.on_error == bot.on_app_command_error


def test_bot_restart_flag_defaults_to_false() -> None:
    bot = JerseyBot()
    assert bot.restart_requested is False


def test_expected_extensions_are_registered() -> None:
    assert set(EXTENSIONS) == {
        "jersey.cogs.reddit",
        "jersey.cogs.reaction_roles",
        "jersey.cogs.community",
        "jersey.cogs.commands.reddit",
        "jersey.cogs.commands.roles",
        "jersey.cogs.commands.channels",
        "jersey.cogs.commands.owner",
        "jersey.cogs.polls",
        "jersey.cogs.reminders",
        "jersey.cogs.temporary_voice",
    }


def test_slash_commands_are_grouped_by_purpose() -> None:
    reddit = _group(RedditCommandsCog.__cog_app_commands__, "reddit")
    roles = _group(RolesCommandsCog.__cog_app_commands__, "roles")
    channels = _group(ChannelsCommandsCog.__cog_app_commands__, "channels")
    owner = _group(OwnerCommandsCog.__cog_app_commands__, "bot")

    assert {command.name for command in reddit.commands} == {
        "add",
        "list",
        "remove",
        "status",
    }
    role_groups = {
        command.name: command
        for command in roles.commands
        if isinstance(command, app_commands.Group)
    }
    assert set(role_groups) == {"panel", "game", "join", "reaction"}
    assert {command.name for command in role_groups["panel"].commands} == {"create"}
    assert {command.name for command in role_groups["game"].commands} == {"add", "remove"}
    assert {command.name for command in role_groups["join"].commands} == {"set", "clear"}
    assert {command.name for command in role_groups["reaction"].commands} == {
        "add",
        "list",
        "remove",
        "edit",
        "panels",
        "clear",
    }
    channel_groups = {
        command.name: command
        for command in channels.commands
        if isinstance(command, app_commands.Group)
    }
    assert set(channel_groups) == {"private"}
    assert {command.name for command in channel_groups["private"].commands} == {"create"}
    assert {command.name for command in owner.commands} == {
        "ping",
        "status",
        "restart",
        "shutdown",
    }
    assert any(command.name == "help" for command in OwnerCommandsCog.__cog_app_commands__)


def test_reddit_poll_interval_uses_configured_default() -> None:
    assert RedditCog.check_feeds.minutes == 48

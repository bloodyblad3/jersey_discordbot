from __future__ import annotations

from jersey.bot import EXTENSIONS, JerseyBot
from jersey.cogs.reddit import RedditCog
from jersey.cogs.slash_commands import SlashCommandsCog


def test_bot_requests_only_required_gateway_intents() -> None:
    bot = JerseyBot()
    assert bot.intents.guilds
    assert bot.intents.guild_reactions
    assert not bot.intents.message_content
    assert not bot.intents.members
    assert bot.tree.on_error == bot.on_app_command_error


def test_bot_restart_flag_defaults_to_false() -> None:
    bot = JerseyBot()
    assert bot.restart_requested is False


def test_expected_extensions_are_registered() -> None:
    assert set(EXTENSIONS) == {
        "jersey.cogs.reddit",
        "jersey.cogs.reaction_roles",
        "jersey.cogs.slash_commands",
        "jersey.cogs.admin",
    }


def test_existing_slash_command_names_are_preserved() -> None:
    names = {command.name for command in SlashCommandsCog.__cog_app_commands__}
    assert names == {
        "setup_reddit",
        "list_reddit_feeds",
        "remove_reddit",
        "create_reaction_roles",
        "add_reaction_role",
        "list_reaction_roles",
        "remove_reaction_role",
        "create_private_channel",
        "give_role",
        "ping",
        "help",
        "reddit_status",
        "reaction_roles",
        "remove_reaction_role_message",\n        "edit_reaction_role",
    }


def test_reddit_poll_interval_uses_configured_default() -> None:
    assert RedditCog.check_feeds.minutes == 47


def test_reaction_role_logo_asset_is_present() -> None:
    from jersey.cogs.slash_commands import PHOENIX_LOGO_PATH

    assert PHOENIX_LOGO_PATH.is_file()
    assert PHOENIX_LOGO_PATH.stat().st_size > 0

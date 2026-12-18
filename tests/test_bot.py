from __future__ import annotations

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
    assert bot.intents.guild_messages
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
        "jersey.cogs.admin",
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
    roles = next(
        command for command in RolesCommandsCog.__cog_app_commands__ if command.name == "roles"
    )
    owner = _group(OwnerCommandsCog.__cog_app_commands__, "bot")

    assert reddit.name == "reddit"
    assert reddit.description == "Открыть панель управления Reddit Jersey"
    assert roles.guild_only
    assert roles.default_permissions is not None
    assert roles.default_permissions.administrator
    embeds = _group(RolesCommandsCog.__cog_app_commands__, "embeds")
    assert {command.name for command in embeds.commands} == {"create", "image", "edit"}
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
    assert "shutil.disk_usage" in status_source
    assert "PlannerItem" in status_source
    assert "GameNewsDelivery" in status_source
    assert "backup_sets" in status_source


def test_reddit_and_role_management_use_centralized_guild_admin_check() -> None:
    from jersey.permissions import can_manage_reddit, can_manage_roles

    reddit = next(
        command for command in RedditCommandsCog.__cog_app_commands__ if command.name == "reddit"
    )
    assert isinstance(reddit, app_commands.Command)
    assert reddit.default_permissions is not None
    assert reddit.default_permissions.administrator
    assert can_manage_reddit in reddit.checks
    roles = next(
        command for command in RolesCommandsCog.__cog_app_commands__ if command.name == "roles"
    )
    assert isinstance(roles, app_commands.Command)
    embeds = _group(RolesCommandsCog.__cog_app_commands__, "embeds")
    create_embed = _command(embeds, "create")
    assert can_manage_roles in roles.checks
    assert roles.default_permissions is not None
    assert roles.default_permissions.administrator
    assert can_manage_roles in create_embed.checks


def test_poll_and_remind_expose_only_root_commands() -> None:
    poll = next(command for command in PollsCog.__cog_app_commands__ if command.name == "poll")
    remind = next(
        command for command in RemindersCog.__cog_app_commands__ if command.name == "remind"
    )
    assert isinstance(poll, app_commands.Command)
    assert isinstance(remind, app_commands.Command)
    assert poll.guild_only
    assert remind.guild_only


def test_poll_panel_admin_controls_use_explicit_guild_policy() -> None:
    import discord

    from jersey.cogs.polls import PollPanelView

    member_view = PollPanelView(None, 100, False)  # type: ignore[arg-type]
    admin_view = PollPanelView(None, 100, True)  # type: ignore[arg-type]
    member_control = next(
        child
        for child in member_view.children
        if isinstance(child, discord.ui.Button) and child.label == "🛠️ Управление сервером"
    )
    admin_control = next(
        child
        for child in admin_view.children
        if isinstance(child, discord.ui.Button) and child.label == "🛠️ Управление сервером"
    )
    assert member_control.disabled
    assert not admin_control.disabled


def test_poll_close_and_reminder_cancel_use_centralized_admin_policy() -> None:
    import inspect

    assert "is_guild_admin(interaction)" in inspect.getsource(PollsCog.close_poll)
    assert "is_guild_admin(interaction)" in inspect.getsource(RemindersCog.planner_cancel)


def test_admin_only_role_and_voice_setup_actions_are_not_slash_commands() -> None:
    from jersey.cogs.temporary_voice import TemporaryVoiceCog
    from jersey.permissions import can_manage_roles

    roles = next(
        command for command in RolesCommandsCog.__cog_app_commands__ if command.name == "roles"
    )
    assert isinstance(roles, app_commands.Command)
    assert can_manage_roles in roles.checks
    voice = _group(TemporaryVoiceCog.__cog_app_commands__, "voice")
    assert {command.name for command in voice.commands} == {"panel"}


def test_admin_panel_home_shows_configured_sections_and_voice_autosave() -> None:
    import discord

    from jersey.cogs.admin import AdminCog, AdminPanelView

    admin_command = next(
        command for command in AdminCog.__cog_app_commands__ if command.name == "admin"
    )
    assert isinstance(admin_command, app_commands.Command)
    assert admin_command.guild_only

    view = AdminPanelView(None, 100, 200)  # type: ignore[arg-type]
    embed = view.build_embed()
    assert embed.title == "Админ панель сервера"
    assert embed.description == (
        "Выбери раздел, который хочешь настроить. Все административные действия собраны здесь."
    )
    assert [field.name for field in embed.fields] == [
        "⏰ Reminders",
        "📊 Polls",
        "🧾 Аудит-логи",
        "🎧 Voice",
        "🎭 Roles",
    ]

    view.section = "voice"
    view._build_items()
    assert not any(
        isinstance(item, discord.ui.Button) and "Сохранить" in (item.label or "")
        for item in view.children
    )


def test_admin_voice_category_selection_edits_its_component_message() -> None:
    import inspect

    from jersey.cogs.admin import AdminPanelView
    from jersey.cogs.temporary_voice import TemporaryVoiceCog

    callback_source = inspect.getsource(AdminPanelView._voice_category_selected)
    setup_source = inspect.getsource(TemporaryVoiceCog.setup_voice)
    assert "interaction.response.edit_message(" in callback_source
    assert "interaction.message.edit(" not in callback_source
    assert "respond: bool = True" in setup_source
    assert "if respond:" in setup_source


def test_message_delete_listeners_clean_only_their_owned_message_references() -> None:
    import inspect

    from jersey.cogs.community import CommunityCog
    from jersey.cogs.polls import PollsCog

    community = inspect.getsource(CommunityCog._remove_deleted_role_panels)
    polls = inspect.getsource(PollsCog._detach_deleted_poll_messages)
    assert "GameRolePanel" in community
    assert "col(GameRolePanel.message_id).in_(message_ids)" in community
    assert "Poll" in polls
    assert "poll.message_id = None" in polls
    assert "poll.is_closed = True" in polls


def test_audit_command_name_includes_subcommands_without_reading_values() -> None:
    from jersey.bot import _interaction_command_name

    payload = {
        "name": "embeds",
        "options": [
            {
                "name": "create",
                "type": 1,
                "options": [{"name": "title", "type": 3, "value": "private value"}],
            }
        ],
    }
    assert _interaction_command_name(payload) == "embeds create"
    assert _interaction_command_name({"name": "poll"}) == "poll"


def test_help_uses_current_slash_command_entry_points() -> None:
    import inspect

    source = inspect.getsource(OwnerCommandsCog.help.callback)
    assert "`/roles` · панель настройки игровых ролей" in source
    assert "`/roles game add/remove`" not in source
    assert "`/admin` · настройки Reminders, Polls, Audit Logs, Voice и Roles" in source


def test_permissions_documentation_matches_registered_admin_panels() -> None:
    from pathlib import Path

    documentation = (Path(__file__).parents[1] / "docs" / "permissions.md").read_text(
        encoding="utf-8"
    )
    assert "| `/reddit` |" in documentation
    assert "| `/news` |" in documentation
    assert "| `/roles` |" in documentation
    assert "`/reddit add/list/remove/status`" not in documentation
    assert "`/roles game add/remove`" not in documentation


def test_release_version_matches_changelog_heading() -> None:
    import tomllib
    from pathlib import Path

    root = Path(__file__).parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    version = project["project"]["version"]
    assert f"## [{version}]" in changelog

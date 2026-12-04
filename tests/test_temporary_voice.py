from __future__ import annotations

from discord import app_commands

import jersey.cogs.temporary_voice as temporary_voice
from jersey.models import TemporaryVoiceRoom


def test_voice_exposes_member_panel_and_separate_admin_setup() -> None:
    commands = temporary_voice.TemporaryVoiceCog.__cog_app_commands__
    names = {command.name for command in commands}
    assert names == {"voice", "voice_setup"}
    voice = next(command for command in commands if command.name == "voice")
    setup = next(command for command in commands if command.name == "voice_setup")
    assert isinstance(voice, app_commands.Command)
    assert isinstance(setup, app_commands.Command)
    assert setup.default_permissions is not None
    assert setup.default_permissions.administrator


def test_voice_home_and_settings_views_are_button_driven() -> None:
    home = temporary_voice.VoiceHomeView(None, 100)  # type: ignore[arg-type]
    settings = temporary_voice.VoiceSettingsView(None, 100)  # type: ignore[arg-type]
    import discord

    home_labels = {item.label for item in home.children if isinstance(item, discord.ui.Button)}
    settings_labels = {
        item.label for item in settings.children if isinstance(item, discord.ui.Button)
    }
    assert home_labels == {"Создать временный войс", "Настроить войс"}
    assert "Назад" in settings_labels
    assert "Подключиться" in settings_labels
    assert "Переименовать" in settings_labels
    assert "Лимит" in settings_labels
    member_picker = temporary_voice.VoiceMemberSelectView(settings, allow=True)
    picker_labels = {
        item.label for item in member_picker.children if isinstance(item, discord.ui.Button)
    }
    assert "Назад" in picker_labels


def test_temporary_voice_model_defaults_to_timezone_aware_created_at() -> None:
    room = TemporaryVoiceRoom(channel_id=1, guild_id=2, owner_id=3)
    assert room.created_at.tzinfo is not None
    assert room.created_at.utcoffset() is not None


def test_voice_settings_do_not_fetch_original_response_for_modal() -> None:
    import inspect

    source = inspect.getsource(temporary_voice.VoiceSettingsView)
    assert "interaction.original_response()" not in source
    assert "interaction.message" in source


def test_voice_cleanup_grants_new_empty_rooms_a_join_grace_period() -> None:
    import inspect

    source = inspect.getsource(temporary_voice.TemporaryVoiceCog.cleanup_rooms.coro)
    assert "timedelta(minutes=1)" in source


def test_voice_room_creation_does_not_require_or_force_voice_connection() -> None:
    import inspect

    source = inspect.getsource(temporary_voice.VoiceHomeView)
    assert "Room creation is independent" in source
    assert "Member created a temporary voice room" not in source


def test_voice_panel_uses_bot_message_fetch_for_modal_updates() -> None:
    import inspect

    source = inspect.getsource(temporary_voice.VoiceSettingsView)
    assert "channel.fetch_message(self.panel_message_id)" in source
    assert "interaction.followup.send" in source


def test_voice_controls_reflect_room_and_voice_state_availability() -> None:
    import discord

    home_without_room = temporary_voice.VoiceHomeView(None, 100)  # type: ignore[arg-type]
    settings_button = next(
        item
        for item in home_without_room.children
        if isinstance(item, discord.ui.Button) and item.label == "Настроить войс"
    )
    assert not settings_button.disabled

    home_with_room = temporary_voice.VoiceHomeView(None, 100, has_room=True)  # type: ignore[arg-type]
    settings_button = next(
        item
        for item in home_with_room.children
        if isinstance(item, discord.ui.Button) and item.label == "Настроить войс"
    )
    assert not settings_button.disabled

    disconnected = temporary_voice.VoiceSettingsView(None, 100, 200)  # type: ignore[arg-type]
    join_button = next(
        item
        for item in disconnected.children
        if isinstance(item, discord.ui.Button) and item.label == "Подключиться"
    )
    assert join_button.disabled

    connected = temporary_voice.VoiceSettingsView(None, 100, 200, join_enabled=True)  # type: ignore[arg-type]
    join_button = next(
        item
        for item in connected.children
        if isinstance(item, discord.ui.Button) and item.label == "Подключиться"
    )
    assert not join_button.disabled

    assert "Список разрешённых" in {
        item.label for item in connected.children if isinstance(item, discord.ui.Button)
    }


def test_voice_preferences_persist_room_defaults() -> None:
    from jersey.models import VoicePreferences

    preferences = VoicePreferences(
        guild_id=10,
        owner_id=20,
        room_name="My room",
        user_limit=5,
        is_locked=True,
        access_json='{"30": true, "40": false}',
    )
    assert preferences.room_name == "My room"
    assert preferences.user_limit == 5
    assert preferences.is_locked
    assert preferences.access_json == '{"30": true, "40": false}'


def test_voice_settings_buttons_follow_figma_grouping() -> None:
    import discord

    view = temporary_voice.VoiceSettingsView(None, 100, 200)  # type: ignore[arg-type]
    buttons = {item.label: item for item in view.children if isinstance(item, discord.ui.Button)}
    assert buttons["Назад"].row == 0
    assert buttons["Подключиться"].row == 0
    assert buttons["Переименовать"].row == 1
    assert buttons["Лимит"].row == 1
    assert buttons["Закрыть / открыть"].row == 2
    assert buttons["Разрешить"].row == 3
    assert buttons["Запретить"].row == 3
    assert buttons["Список разрешённых"].row == 4
    assert buttons["Список разрешённых"].disabled
    assert buttons["Разрешить"].disabled
    assert buttons["Запретить"].disabled
    view.is_locked = True
    view.sync_access_buttons()
    assert not buttons["Разрешить"].disabled
    assert not buttons["Запретить"].disabled


def test_voice_preconfiguration_is_available_without_an_active_room() -> None:
    import discord

    home = temporary_voice.VoiceHomeView(None, 100)  # type: ignore[arg-type]
    settings_button = next(
        item
        for item in home.children
        if isinstance(item, discord.ui.Button) and item.label == "Настроить войс"
    )
    assert not settings_button.disabled
    source = __import__("inspect").getsource(temporary_voice.VoiceHomeView)
    assert "VoiceSettingsView(self.bot, self.owner_id, room.channel_id if room else None)" in source


def test_voice_lock_toggle_inverts_discord_permission_state() -> None:
    import inspect

    source = inspect.getsource(temporary_voice.VoiceSettingsView)
    assert "overwrite.connect = locked" in source
    assert "self.is_locked = not locked" in source



def test_voice_modals_prefill_current_values() -> None:
    view = temporary_voice.VoiceSettingsView(None, 100)  # type: ignore[arg-type]
    rename = temporary_voice.VoiceRenameModal(view, "123")
    limit = temporary_voice.VoiceLimitModal(view, 8)
    assert rename.name.default == "123"
    assert limit.limit.default == "8"


def test_voice_embed_restores_jersey_systems_footer() -> None:
    embed = temporary_voice._voice_embed("Voice", "Description")
    assert embed.footer.text == "Jersey • Systems"

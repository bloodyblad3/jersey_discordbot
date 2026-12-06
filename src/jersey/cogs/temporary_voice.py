from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import discord
from discord import app_commands
from discord.ext import commands, tasks
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlmodel import select

from jersey.database import get_session
from jersey.models import GuildVoiceConfig, TemporaryVoiceRoom, VoicePreferences
from jersey.permissions import can_manage_voice
from jersey.utils.embeds import create_embed, send_embed
from jersey.utils.json_data import load_json_bool_map

log = logging.getLogger(__name__)


class _CreateLockEntry:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.users = 0


_CREATE_LOCKS: dict[tuple[int, int], _CreateLockEntry] = {}


@asynccontextmanager
async def _create_lock(guild_id: int, member_id: int) -> AsyncIterator[None]:
    """Serialize room creation and discard idle keyed locks without racing waiters."""
    key = (guild_id, member_id)
    entry = _CREATE_LOCKS.get(key)
    if entry is None:
        entry = _CreateLockEntry()
        _CREATE_LOCKS[key] = entry
    entry.users += 1
    acquired = False
    try:
        await entry.lock.acquire()
        acquired = True
        yield
    finally:
        if acquired:
            entry.lock.release()
        entry.users -= 1
        if entry.users == 0 and _CREATE_LOCKS.get(key) is entry:
            _CREATE_LOCKS.pop(key, None)


def _voice_embed(title: str, description: str) -> discord.Embed:
    return create_embed(title=title, description=description)


async def _require_view_owner(interaction: discord.Interaction, owner_id: int) -> bool:
    if interaction.user.id != owner_id:
        await interaction.response.send_message(
            embed=_voice_embed("⛔ Доступ запрещён", "Эта панель принадлежит другому участнику."),
            ephemeral=True,
        )
        return False
    return True


class VoiceRenameModal(discord.ui.Modal, title="Название комнаты"):
    name = discord.ui.TextInput(label="Новое название", max_length=100, min_length=1)

    def __init__(self, view: VoiceSettingsView, current_name: str) -> None:
        super().__init__()
        self.voice_view = view
        self.name.default = current_name[:100]

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await _require_view_owner(interaction, self.voice_view.owner_id):
            return
        channel = await self.voice_view.owned_channel(interaction)
        room_name = str(self.name).strip()
        if channel is not None:
            await interaction.response.defer()
            await channel.edit(name=room_name, reason="Room owner renamed temporary voice")
        elif self.voice_view.channel_id is None:
            await interaction.response.defer()
        else:
            return
        await self.voice_view.save_preferences(interaction, room_name=room_name)
        await self.voice_view.update_panel(
            interaction,
            "Название комнаты сохранено для следующего создания."
            if channel is None
            else "Название комнаты обновлено.",
        )


class VoiceLimitModal(discord.ui.Modal, title="Лимит участников"):
    limit = discord.ui.TextInput(
        label="Количество (0 — без лимита)", max_length=2, min_length=1, default="0"
    )

    def __init__(self, view: VoiceSettingsView, current_limit: int) -> None:
        super().__init__()
        self.voice_view = view
        self.limit.default = str(current_limit)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await _require_view_owner(interaction, self.voice_view.owner_id):
            return
        channel = await self.voice_view.owned_channel(interaction)
        try:
            limit = int(str(self.limit))
        except ValueError:
            await interaction.response.send_message(
                embed=_voice_embed("⚠️ Некорректный лимит", "Укажи целое число от 0 до 99."),
                ephemeral=True,
            )
            return
        if not 0 <= limit <= 99:
            await interaction.response.send_message(
                embed=_voice_embed("⚠️ Некорректный лимит", "Укажи целое число от 0 до 99."),
                ephemeral=True,
            )
            return
        if channel is not None:
            await interaction.response.defer()
            await channel.edit(user_limit=limit, reason="Room owner changed user limit")
        elif self.voice_view.channel_id is None:
            await interaction.response.defer()
        else:
            return
        await self.voice_view.save_preferences(interaction, user_limit=limit)
        await self.voice_view.update_panel(
            interaction,
            "Лимит сохранён для следующего создания." if channel is None else "Лимит обновлён.",
        )


class VoiceMemberSelect(discord.ui.UserSelect):
    def __init__(self, view: VoiceSettingsView, *, allow: bool) -> None:
        self.voice_view = view
        self.allow = allow
        super().__init__(placeholder="Выбери участника", min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _require_view_owner(interaction, self.voice_view.owner_id):
            return
        channel = await self.voice_view.owned_channel(interaction)
        if channel is None and self.voice_view.channel_id is not None:
            return
        target = self.values[0]
        if not isinstance(target, discord.Member):
            await interaction.response.send_message(
                embed=_voice_embed("⚠️ Неверный участник", "Выбери участника этого сервера."),
                ephemeral=True,
            )
            return
        if target.id == self.voice_view.owner_id:
            await interaction.response.send_message(
                embed=_voice_embed("ℹ️ Доступ не требуется", "Ты уже владелец этой комнаты."),
                ephemeral=True,
            )
            return
        is_locked = (
            channel.overwrites_for(channel.guild.default_role).connect is False
            if channel is not None
            else self.voice_view.is_locked
        )
        if not is_locked:
            await interaction.response.send_message(
                embed=_voice_embed(
                    "⚠️ Комната открыта",
                    "Сначала закрой комнату, чтобы менять индивидуальные разрешения.",
                ),
                ephemeral=True,
            )
            return
        access_map = await self.voice_view.get_access_preferences(interaction)
        access_map[str(target.id)] = self.allow
        await interaction.response.defer()
        if channel is not None:
            overwrite = channel.overwrites_for(target)
            overwrite.view_channel = self.allow
            overwrite.connect = self.allow
            await channel.set_permissions(
                target, overwrite=overwrite, reason="Temporary room owner access settings"
            )
        elif self.voice_view.channel_id is not None:
            return
        await self.voice_view.save_preferences(interaction, access_json=json.dumps(access_map))
        if self.allow:
            self.voice_view.allowed_user_ids.add(target.id)
        else:
            self.voice_view.allowed_user_ids.discard(target.id)
        self.voice_view.list_allowed.disabled = not self.voice_view.allowed_user_ids
        voice_state = target.voice
        if (
            channel is not None
            and not self.allow
            and voice_state is not None
            and voice_state.channel is not None
            and voice_state.channel.id == channel.id
        ):
            await target.move_to(None, reason="Room owner revoked access")
        message = f"Доступ для {target.mention}: " + ("разрешён." if self.allow else "запрещён.")
        await interaction.edit_original_response(
            embed=self.voice_view.embed(message), view=self.voice_view
        )


class VoiceMemberSelectView(discord.ui.View):
    def __init__(self, settings_view: VoiceSettingsView, *, allow: bool) -> None:
        super().__init__(timeout=120)
        self.settings_view = settings_view
        self.add_item(VoiceMemberSelect(settings_view, allow=allow))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _require_view_owner(interaction, self.settings_view.owner_id)

    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary, emoji="↩️")
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(
            embed=self.settings_view.embed("Выбери, что хочешь изменить."),
            view=self.settings_view,
        )


class VoiceHomeView(discord.ui.View):
    def __init__(self, bot: commands.Bot, owner_id: int, *, has_room: bool = False) -> None:
        super().__init__(timeout=600)
        self.bot = bot
        self.owner_id = owner_id
        self.settings.disabled = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _require_view_owner(interaction, self.owner_id)

    @discord.ui.button(
        label="Создать временный войс", style=discord.ButtonStyle.success, emoji="🎧"
    )
    async def create_room(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        guild, member = interaction.guild, interaction.user
        if guild is None or not isinstance(member, discord.Member):
            await interaction.response.send_message(
                embed=_voice_embed(
                    "⚠️ Недоступно в личных сообщениях", "Команда доступна только на сервере."
                ),
                ephemeral=True,
            )
            return
        await interaction.response.defer()
        async with _create_lock(guild.id, member.id):
            async with get_session() as session:
                preferences = (
                    await session.exec(
                        select(VoicePreferences).where(
                            VoicePreferences.guild_id == guild.id,
                            VoicePreferences.owner_id == member.id,
                        )
                    )
                ).first()
                existing_room = (
                    await session.exec(
                        select(TemporaryVoiceRoom).where(
                            TemporaryVoiceRoom.guild_id == guild.id,
                            TemporaryVoiceRoom.owner_id == member.id,
                        )
                    )
                ).first()
                config = (
                    await session.exec(
                        select(GuildVoiceConfig).where(GuildVoiceConfig.guild_id == guild.id)
                    )
                ).first()
            if existing_room is not None:
                existing_channel = guild.get_channel(existing_room.channel_id)
                if isinstance(existing_channel, discord.VoiceChannel):
                    existing_view = VoiceSettingsView(self.bot, member.id, existing_channel.id)
                    existing_view.is_locked = (
                        existing_channel.overwrites_for(guild.default_role).connect is False
                    )
                    existing_view.sync_access_buttons()
                    existing_view.allowed_user_ids = {
                        target.id
                        for target, overwrite in existing_channel.overwrites.items()
                        if isinstance(target, discord.Member)
                        and overwrite.connect is True
                        and target.id != member.id
                    }
                    existing_view.list_allowed.disabled = not existing_view.allowed_user_ids
                    if interaction.message is not None:
                        existing_view.set_panel_message(interaction.message)
                    await interaction.edit_original_response(
                        embed=existing_view.embed(
                            f"У тебя уже есть комната: {existing_channel.mention}. "
                            "Новая комната не создавалась."
                        ),
                        view=existing_view,
                    )
                    return
                async with get_session() as session:
                    stale_room = (
                        await session.exec(
                            select(TemporaryVoiceRoom).where(
                                TemporaryVoiceRoom.channel_id == existing_room.channel_id
                            )
                        )
                    ).first()
                    if stale_room is not None:
                        await session.delete(stale_room)
                        await session.commit()
            category = guild.get_channel(config.category_id) if config else None
            bot_member = guild.me
            if config is None or not isinstance(category, discord.CategoryChannel):
                await interaction.edit_original_response(
                    embed=_voice_embed(
                        "⚠️ Голосовые комнаты не настроены", "Обратись к администратору сервера."
                    ),
                    view=self,
                )
                return
            if (
                bot_member is None
                or not bot_member.guild_permissions.manage_channels
                or not bot_member.guild_permissions.move_members
            ):
                await interaction.edit_original_response(
                    embed=_voice_embed(
                        "⚠️ Недостаточно прав бота",
                        "Нужны разрешения **Manage Channels** и **Move Members**.",
                    ),
                    view=self,
                )
                return
            channel = None
            try:
                overwrites = {
                    guild.default_role: discord.PermissionOverwrite(
                        view_channel=True,
                        connect=not (preferences.is_locked if preferences else False),
                    ),
                    member: discord.PermissionOverwrite(
                        view_channel=True, connect=True, manage_channels=True, move_members=True
                    ),
                }
                if preferences is not None:
                    saved_access = load_json_bool_map(preferences.access_json)
                    for saved_user_id, can_connect in saved_access.items():
                        saved_member = guild.get_member(int(saved_user_id))
                        if saved_member is not None and saved_member.id != member.id:
                            overwrites[saved_member] = discord.PermissionOverwrite(
                                view_channel=True, connect=bool(can_connect)
                            )
                channel = await guild.create_voice_channel(
                    name=(
                        preferences.room_name
                        if preferences is not None and preferences.room_name
                        else f"{member.display_name[:85]} · комната"
                    ),
                    category=category,
                    overwrites=overwrites,
                    user_limit=(
                        preferences.user_limit
                        if preferences is not None
                        else config.default_user_limit
                    ),
                    reason=f"Temporary voice room for {member.id}",
                )
                async with get_session() as session:
                    session.add(
                        TemporaryVoiceRoom(
                            channel_id=channel.id, guild_id=guild.id, owner_id=member.id
                        )
                    )
                    await session.commit()
                # Room creation is independent of the member's current voice state.
                # Discord cannot connect a disconnected member through move_to; joining
                # is exposed as a separate action in the room controls.
            except IntegrityError:
                log.info(
                    "Temporary voice room already exists for guild %s and owner %s",
                    guild.id,
                    member.id,
                )
                if channel is not None:
                    try:
                        await channel.delete(reason="Concurrent temporary room creation")
                    except discord.HTTPException:
                        log.exception("Could not remove duplicate temporary room %s", channel.id)
                await interaction.edit_original_response(
                    embed=_voice_embed(
                        "ℹ️ Комната уже создана",
                        "Открой панель ещё раз, чтобы перейти к существующей комнате.",
                    ),
                    view=self,
                )
                return
            except SQLAlchemyError:
                log.exception("Could not persist temporary voice room for member %s", member.id)
                if channel is not None:
                    try:
                        await channel.delete(reason="Temporary voice room persistence failed")
                    except discord.HTTPException:
                        log.exception("Could not remove unpersisted temporary room %s", channel.id)
                    async with get_session() as session:
                        stored = (
                            await session.exec(
                                select(TemporaryVoiceRoom).where(
                                    TemporaryVoiceRoom.channel_id == channel.id
                                )
                            )
                        ).first()
                        if stored is not None:
                            await session.delete(stored)
                            await session.commit()
                await interaction.edit_original_response(
                    embed=_voice_embed("⚠️ Не удалось сохранить комнату", "Попробуй ещё раз позже."),
                    view=self,
                )
                return
            except discord.HTTPException:
                log.exception("Could not create temporary voice room for member %s", member.id)
                if channel is not None:
                    try:
                        await channel.delete(reason="Temporary voice room creation failed")
                    except discord.HTTPException:
                        log.exception("Could not remove failed temporary room %s", channel.id)
                    async with get_session() as session:
                        stored = (
                            await session.exec(
                                select(TemporaryVoiceRoom).where(
                                    TemporaryVoiceRoom.channel_id == channel.id
                                )
                            )
                        ).first()
                        if stored is not None:
                            await session.delete(stored)
                            await session.commit()
                await interaction.edit_original_response(
                    embed=_voice_embed(
                        "⚠️ Не удалось создать комнату", "Проверь права бота и настройки категории."
                    ),
                    view=self,
                )
                return
        settings_view = VoiceSettingsView(
            self.bot,
            member.id,
            channel.id,
            join_enabled=member.voice is not None and member.voice.channel is not None,
        )
        if preferences is not None:
            settings_view.is_locked = preferences.is_locked
            settings_view.sync_access_buttons()
            settings_view.allowed_user_ids = {
                int(user_id)
                for user_id, allowed in load_json_bool_map(preferences.access_json).items()
                if allowed
            }
            settings_view.list_allowed.disabled = not settings_view.allowed_user_ids
        if interaction.message is not None:
            settings_view.set_panel_message(interaction.message)
        await interaction.edit_original_response(
            embed=settings_view.embed(
                f"Комната создана: {channel.mention}. "
                "Нажми «Подключиться», если ты уже находишься в другом голосовом канале. "
                "Если ты не подключён к голосу, открой канал по ссылке выше."
            ),
            view=settings_view,
        )

    @discord.ui.button(label="Настроить войс", style=discord.ButtonStyle.primary, emoji="⚙️")
    async def settings(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        async with get_session() as session:
            room = (
                await session.exec(
                    select(TemporaryVoiceRoom).where(
                        TemporaryVoiceRoom.owner_id == self.owner_id,
                        TemporaryVoiceRoom.guild_id == interaction.guild_id,
                    )
                )
            ).first()
        view = VoiceSettingsView(self.bot, self.owner_id, room.channel_id if room else None)
        channel = (
            interaction.guild.get_channel(room.channel_id)
            if room is not None and interaction.guild is not None
            else None
        )
        if isinstance(channel, discord.VoiceChannel):
            view.is_locked = channel.overwrites_for(channel.guild.default_role).connect is False
            view.allowed_user_ids = {
                target.id
                for target, overwrite in channel.overwrites.items()
                if isinstance(target, discord.Member)
                and overwrite.connect is True
                and target.id != self.owner_id
            }
        else:
            preferences = await view.load_preferences(interaction)
            view.is_locked = preferences.is_locked if preferences is not None else False
            saved_access = (
                load_json_bool_map(preferences.access_json) if preferences is not None else {}
            )
            view.allowed_user_ids = {
                int(user_id) for user_id, allowed in saved_access.items() if allowed
            }
        view.sync_access_buttons()
        view.list_allowed.disabled = not view.allowed_user_ids
        if interaction.message is not None:
            view.set_panel_message(interaction.message)
        await interaction.edit_original_response(
            embed=view.embed("Выбери, что хочешь изменить."), view=view
        )


class VoiceSettingsView(discord.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        owner_id: int,
        channel_id: int | None = None,
        *,
        join_enabled: bool = False,
    ) -> None:
        super().__init__(timeout=600)
        self.bot, self.owner_id, self.channel_id = bot, owner_id, channel_id
        self.join_room.disabled = not join_enabled
        self.is_locked = False
        self.allowed_user_ids: set[int] = set()
        self.list_allowed.disabled = True
        self.sync_access_buttons()
        self.panel_channel_id: int | None = None
        self.panel_message_id: int | None = None

    def sync_access_buttons(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button) and item.label in {"Разрешить", "Запретить"}:
                item.disabled = not self.is_locked

    async def load_preferences(self, interaction: discord.Interaction) -> VoicePreferences | None:
        if interaction.guild_id is None:
            return None
        async with get_session() as session:
            return (
                await session.exec(
                    select(VoicePreferences).where(
                        VoicePreferences.guild_id == interaction.guild_id,
                        VoicePreferences.owner_id == self.owner_id,
                    )
                )
            ).first()

    async def check_state(self, interaction: discord.Interaction) -> bool:
        """Refresh lock state from Discord, or saved preferences before room creation."""
        guild = interaction.guild
        channel = guild.get_channel(self.channel_id) if guild and self.channel_id else None
        if guild is not None and isinstance(channel, discord.VoiceChannel):
            self.is_locked = channel.overwrites_for(guild.default_role).connect is False
            self.allowed_user_ids = {
                target.id
                for target, overwrite in channel.overwrites.items()
                if isinstance(target, discord.Member)
                and overwrite.connect is True
                and target.id != self.owner_id
            }
        elif self.channel_id is None:
            preferences = await self.load_preferences(interaction)
            self.is_locked = preferences.is_locked if preferences is not None else False
            access_map = (
                load_json_bool_map(preferences.access_json) if preferences is not None else {}
            )
            self.allowed_user_ids = {
                int(user_id) for user_id, allowed in access_map.items() if allowed
            }
        else:
            return False
        self.sync_access_buttons()
        self.list_allowed.disabled = not self.allowed_user_ids
        return self.is_locked

    def set_panel_message(self, message: discord.Message) -> None:
        self.panel_channel_id = message.channel.id
        self.panel_message_id = message.id

    async def get_access_preferences(self, interaction: discord.Interaction) -> dict[str, bool]:
        if interaction.guild_id is None:
            return {}
        async with get_session() as session:
            prefs = (
                await session.exec(
                    select(VoicePreferences).where(
                        VoicePreferences.guild_id == interaction.guild_id,
                        VoicePreferences.owner_id == self.owner_id,
                    )
                )
            ).first()
        if prefs is None:
            return {}
        return load_json_bool_map(prefs.access_json)

    async def save_preferences(self, interaction: discord.Interaction, **changes: object) -> None:
        if interaction.guild_id is None:
            return
        async with get_session() as session:
            prefs = (
                await session.exec(
                    select(VoicePreferences).where(
                        VoicePreferences.guild_id == interaction.guild_id,
                        VoicePreferences.owner_id == self.owner_id,
                    )
                )
            ).first()
            if prefs is None:
                prefs = VoicePreferences(guild_id=interaction.guild_id, owner_id=self.owner_id)
            for key, value in changes.items():
                setattr(prefs, key, value)
            session.add(prefs)
            await session.commit()

    async def update_panel(self, interaction: discord.Interaction, status: str) -> None:
        guild = interaction.guild
        if guild is None or self.panel_channel_id is None or self.panel_message_id is None:
            await interaction.followup.send(
                embed=_voice_embed("⚠️ Не удалось обновить панель", "Повтори команду `/voice`."),
                ephemeral=True,
            )
            return
        channel = guild.get_channel(self.panel_channel_id)
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            await interaction.followup.send(
                embed=_voice_embed(
                    "⚠️ Канал недоступен",
                    "Канал панели больше недоступен. Повтори команду `/voice`.",
                ),
                ephemeral=True,
            )
            return
        try:
            message = await channel.fetch_message(self.panel_message_id)
            await message.edit(embed=self.embed(status), view=self)
        except discord.HTTPException:
            log.exception("Could not update temporary voice panel %s", self.panel_message_id)
            await interaction.followup.send(
                embed=_voice_embed("⚠️ Не удалось обновить панель", "Повтори команду `/voice`."),
                ephemeral=True,
            )

    def embed(self, message: str) -> discord.Embed:
        return _voice_embed(
            "Настройки временной комнаты", message + "\n\nИзменения применяются сразу."
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _require_view_owner(interaction, self.owner_id)

    async def owned_channel(self, interaction: discord.Interaction) -> discord.VoiceChannel | None:
        if not await _require_view_owner(interaction, self.owner_id):
            return None
        if interaction.guild is None:
            return None
        if self.channel_id is None:
            return None
        channel = interaction.guild.get_channel(self.channel_id)
        if not isinstance(channel, discord.VoiceChannel):
            await interaction.response.send_message(
                embed=_voice_embed(
                    "ℹ️ Комната уже удалена",
                    "Создай новую комнату через `/voice`, если она тебе нужна.",
                ),
                ephemeral=True,
            )
            return None
        self.channel_id = channel.id
        return channel

    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary, emoji="↩️", row=0)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        view = VoiceHomeView(self.bot, self.owner_id, has_room=True)
        await interaction.response.edit_message(
            embed=_voice_embed(
                "Твоя голосовая комната",
                "Создай новую комнату или открой настройки существующей.",
            ),
            view=view,
        )

    @discord.ui.button(
        label="Подключиться",
        style=discord.ButtonStyle.success,
        emoji="🎧",
        row=0,
    )
    async def join_room(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        channel = await self.owned_channel(interaction)
        if channel is None:
            return
        member = interaction.user
        if not isinstance(member, discord.Member):
            await interaction.response.send_message(
                embed=_voice_embed(
                    "⚠️ Недоступно", "Эта функция доступна только участникам сервера."
                ),
                ephemeral=True,
            )
            return
        if member.voice is None or member.voice.channel is None:
            await interaction.response.send_message(
                embed=_voice_embed(
                    "ℹ️ Подключение вручную",
                    f"Discord не позволяет боту подключить отключённого пользователя. Открой комнату вручную: {channel.mention}",
                ),
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await member.move_to(
                channel, reason="Room owner requested to join their temporary room"
            )
        except discord.HTTPException:
            log.exception(
                "Could not move member %s to temporary room %s",
                member.id,
                channel.id,
            )
            await interaction.followup.send(
                embed=_voice_embed(
                    "⚠️ Не удалось подключиться",
                    "Проверь, что ты всё ещё подключён к голосовому каналу.",
                ),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            embed=_voice_embed("✅ Подключение выполнено", f"Переместил тебя в {channel.mention}."),
            ephemeral=True,
        )

    @discord.ui.button(label="Переименовать", style=discord.ButtonStyle.primary, emoji="✏️", row=1)
    async def rename(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        channel = await self.owned_channel(interaction)
        if channel is not None or self.channel_id is None:
            preferences = await self.load_preferences(interaction)
            current_name = (
                channel.name
                if channel is not None
                else preferences.room_name
                if preferences is not None and preferences.room_name
                else f"{interaction.user.display_name[:85]} · комната"
            )
            if interaction.message is not None:
                self.set_panel_message(interaction.message)
            await interaction.response.send_modal(VoiceRenameModal(self, current_name))

    @discord.ui.button(label="Лимит", style=discord.ButtonStyle.primary, emoji="👥", row=1)
    async def limit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        channel = await self.owned_channel(interaction)
        if channel is not None or self.channel_id is None:
            preferences = await self.load_preferences(interaction)
            current_limit = (
                channel.user_limit
                if channel is not None
                else (preferences.user_limit if preferences is not None else 0)
            )
            if interaction.message is not None:
                self.set_panel_message(interaction.message)
            await interaction.response.send_modal(VoiceLimitModal(self, current_limit))

    @discord.ui.button(
        label="Закрыть / открыть", style=discord.ButtonStyle.secondary, emoji="🔒", row=2
    )
    async def toggle_lock(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        channel = await self.owned_channel(interaction)
        if channel is None and self.channel_id is not None:
            return
        await self.check_state(interaction)
        if channel is None and self.channel_id is None:
            locked = self.is_locked
            self.is_locked = not locked
            self.sync_access_buttons()
            await interaction.response.defer()
            await self.save_preferences(interaction, is_locked=self.is_locked)
        elif channel is not None:
            overwrite = channel.overwrites_for(channel.guild.default_role)
            locked = overwrite.connect is False
            overwrite.view_channel = True
            overwrite.connect = locked
            await interaction.response.defer()
            try:
                await channel.set_permissions(
                    channel.guild.default_role,
                    overwrite=overwrite,
                    reason="Room owner toggled access",
                )
            except discord.HTTPException:
                log.exception("Could not toggle access for temporary room %s", channel.id)
                await interaction.followup.send(
                    embed=_voice_embed("⚠️ Не удалось изменить доступ", "Проверь права бота."),
                    ephemeral=True,
                )
                return
            self.is_locked = not locked
            self.sync_access_buttons()
            await self.save_preferences(interaction, is_locked=self.is_locked)
        else:
            return
        await interaction.edit_original_response(
            embed=self.embed(
                "Комната открыта для всех."
                if locked
                else "Комната закрыта для всех, кроме владельца и пользователей из списка разрешённых."
            ),
            view=self,
        )

    @discord.ui.button(label="Разрешить", style=discord.ButtonStyle.success, emoji="✅", row=3)
    async def allow_member(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        channel = await self.owned_channel(interaction)
        if channel is None and self.channel_id is not None:
            return
        if not await self.check_state(interaction):
            await interaction.response.send_message(
                embed=_voice_embed(
                    "⚠️ Комната открыта",
                    "Сначала закрой комнату, чтобы управлять индивидуальным доступом.",
                ),
                ephemeral=True,
            )
            return
        view = VoiceMemberSelectView(self, allow=True)
        await interaction.response.edit_message(
            embed=self.embed("Выбери участника, которому разрешить вход."), view=view
        )

    @discord.ui.button(
        label="Список разрешённых", style=discord.ButtonStyle.secondary, emoji="📋", row=4
    )
    async def list_allowed(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        channel = await self.owned_channel(interaction)
        if channel is None and self.channel_id is not None:
            return
        if channel is not None:
            allowed = [
                target.mention
                for target, overwrite in channel.overwrites.items()
                if isinstance(target, discord.Member)
                and overwrite.connect is True
                and target.id != self.owner_id
            ]
        else:
            access_map = await self.get_access_preferences(interaction)
            allowed = []
            for user_id, can_connect in access_map.items():
                if can_connect:
                    member = (
                        interaction.guild.get_member(int(user_id))
                        if interaction.guild is not None
                        else None
                    )
                    if member is not None:
                        allowed.append(member.mention)
        description = "\n".join(f"• {mention}" for mention in allowed)
        if not description:
            description = "Пока никому не выдан индивидуальный доступ."
        await interaction.response.send_message(
            embed=self.embed("Разрешённые пользователи:\n" + description),
            ephemeral=True,
        )

    @discord.ui.button(label="Запретить", style=discord.ButtonStyle.danger, emoji="⛔", row=3)
    async def deny_member(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        channel = await self.owned_channel(interaction)
        if channel is None and self.channel_id is not None:
            return
        if not await self.check_state(interaction):
            await interaction.response.send_message(
                embed=_voice_embed(
                    "⚠️ Комната открыта",
                    "Сначала закрой комнату, чтобы управлять индивидуальным доступом.",
                ),
                ephemeral=True,
            )
            return
        view = VoiceMemberSelectView(self, allow=False)
        await interaction.response.edit_message(
            embed=self.embed("Выбери участника, которому запретить вход."), view=view
        )


class TemporaryVoiceCog(commands.Cog):
    voice = app_commands.Group(
        name="voice", description="Создать и настроить личную временную комнату"
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.cleanup_rooms.start()

    async def cog_unload(self) -> None:
        self.cleanup_rooms.cancel()

    @voice.command(name="panel", description="Открыть панель своей временной комнаты")
    @app_commands.guild_only()
    async def voice_panel(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member):
            return
        async with get_session() as session:
            room = (
                await session.exec(
                    select(TemporaryVoiceRoom).where(
                        TemporaryVoiceRoom.guild_id == interaction.guild_id,
                        TemporaryVoiceRoom.owner_id == interaction.user.id,
                    )
                )
            ).first()
        if room is not None:
            view = VoiceSettingsView(
                self.bot,
                interaction.user.id,
                room.channel_id,
                join_enabled=interaction.user.voice is not None
                and interaction.user.voice.channel is not None,
            )
            room_channel = (
                interaction.guild.get_channel(room.channel_id) if interaction.guild else None
            )
            if isinstance(room_channel, discord.VoiceChannel):
                view.is_locked = (
                    room_channel.overwrites_for(room_channel.guild.default_role).connect is False
                )
                view.sync_access_buttons()
                view.allowed_user_ids = {
                    target.id
                    for target, overwrite in room_channel.overwrites.items()
                    if isinstance(target, discord.Member)
                    and overwrite.connect is True
                    and target.id != interaction.user.id
                }
                view.list_allowed.disabled = not view.allowed_user_ids
            embed = _voice_embed(
                "Твоя голосовая комната",
                "У тебя уже есть временная комната. Настрой её кнопками ниже.",
            )
        else:
            view = VoiceHomeView(self.bot, interaction.user.id)
            embed = _voice_embed(
                "Твоя голосовая комната",
                "Создай личную комнату или открой настройки, если она уже существует.",
            )
        # Use a normal bot-authored message: ephemeral interaction webhooks expire.
        await interaction.response.send_message(embed=embed, view=view)
        message = await interaction.original_response()
        if isinstance(view, VoiceSettingsView):
            view.set_panel_message(message)

    @voice.command(
        name="setup", description="Выбрать категорию для временных комнат (владелец сервера)"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(can_manage_voice)
    @app_commands.describe(
        category="Категория, в которой бот будет создавать временные голосовые комнаты",
        default_limit="Лимит участников для новых комнат; 0 — без ограничения",
    )
    async def setup_voice(
        self,
        interaction: discord.Interaction,
        category: discord.CategoryChannel,
        default_limit: app_commands.Range[int, 0, 99] = 0,
    ) -> None:
        guild = interaction.guild
        if guild is None or not can_manage_voice(interaction):
            await send_embed(
                interaction,
                self.bot,
                "Настраивать категорию временных комнат может только владелец сервера.",
            )
            return
        if category.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выбери категорию этого сервера.")
            return
        async with get_session() as session:
            config = (
                await session.exec(
                    select(GuildVoiceConfig).where(GuildVoiceConfig.guild_id == guild.id)
                )
            ).first()
            if config is None:
                config = GuildVoiceConfig(
                    guild_id=guild.id,
                    lobby_channel_id=category.id,
                    category_id=category.id,
                    default_user_limit=default_limit,
                )
            else:
                config.category_id, config.default_user_limit = category.id, default_limit
            session.add(config)
            await session.commit()
        await send_embed(
            interaction,
            self.bot,
            f"✅ Временные комнаты настроены в категории {category.name}. Теперь участники могут использовать /voice.",
        )

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        if (
            before.channel is not None
            and before.channel != after.channel
            and isinstance(before.channel, discord.VoiceChannel)
        ):
            await self._handle_room_leave(member, before.channel)

    async def _handle_room_leave(
        self, member: discord.Member, channel: discord.VoiceChannel
    ) -> None:
        async with get_session() as session:
            room = (
                await session.exec(
                    select(TemporaryVoiceRoom).where(
                        TemporaryVoiceRoom.channel_id == channel.id,
                        TemporaryVoiceRoom.guild_id == member.guild.id,
                    )
                )
            ).first()
        if room is None:
            return
        # Reuse created_at as the start of the current empty-room countdown.
        room.created_at = datetime.now(UTC)
        async with get_session() as session:
            session.add(room)
            await session.commit()
        await asyncio.sleep(1)
        remaining = list(channel.members)
        if not remaining:
            await asyncio.sleep(59)
            async with get_session() as session:
                current_room = (
                    await session.exec(
                        select(TemporaryVoiceRoom).where(
                            TemporaryVoiceRoom.channel_id == channel.id
                        )
                    )
                ).first()
            if (
                current_room is not None
                and not channel.members
                and datetime.now(UTC) - current_room.created_at >= timedelta(minutes=1)
            ):
                await self._delete_room(channel)
        elif room.owner_id == member.id:
            await self._transfer_owner(channel, room, remaining[0])

    async def _transfer_owner(
        self, channel: discord.VoiceChannel, room: TemporaryVoiceRoom, new_owner: discord.Member
    ) -> None:
        try:
            old_owner = channel.guild.get_member(room.owner_id)
            if old_owner is not None:
                overwrite = channel.overwrites_for(old_owner)
                overwrite.manage_channels = False
                overwrite.move_members = False
                await channel.set_permissions(old_owner, overwrite=overwrite)
            overwrite = channel.overwrites_for(new_owner)
            overwrite.view_channel, overwrite.connect = True, True
            overwrite.manage_channels, overwrite.move_members = True, True
            await channel.set_permissions(new_owner, overwrite=overwrite)
            async with get_session() as session:
                stored = (
                    await session.exec(
                        select(TemporaryVoiceRoom).where(
                            TemporaryVoiceRoom.channel_id == channel.id
                        )
                    )
                ).first()
                if stored is not None:
                    stored.owner_id = new_owner.id
                    session.add(stored)
                    await session.commit()
        except discord.HTTPException:
            log.exception("Could not transfer temporary room ownership for channel %s", channel.id)

    async def _delete_room(self, channel: discord.VoiceChannel) -> None:
        try:
            await channel.delete(reason="Temporary voice room is empty")
        except discord.NotFound:
            pass
        except discord.HTTPException:
            log.exception("Could not delete empty temporary voice room %s", channel.id)
            return
        async with get_session() as session:
            room = (
                await session.exec(
                    select(TemporaryVoiceRoom).where(TemporaryVoiceRoom.channel_id == channel.id)
                )
            ).first()
            if room is not None:
                await session.delete(room)
                await session.commit()

    @tasks.loop(seconds=60)
    async def cleanup_rooms(self) -> None:
        async with get_session() as session:
            rooms = (await session.exec(select(TemporaryVoiceRoom))).all()
        for room in rooms:
            guild = self.bot.get_guild(room.guild_id)
            if guild is None:
                continue
            channel = guild.get_channel(room.channel_id)
            if not isinstance(channel, discord.VoiceChannel):
                async with get_session() as session:
                    stored = (
                        await session.exec(
                            select(TemporaryVoiceRoom).where(
                                TemporaryVoiceRoom.channel_id == room.channel_id
                            )
                        )
                    ).first()
                    if stored is not None:
                        await session.delete(stored)
                        await session.commit()
            elif not channel.members:
                # Give the owner time to join manually if Discord could not move them
                # during creation. Stale empty rooms are still cleaned up afterwards.
                created_at = room.created_at
                if created_at.tzinfo is None:
                    created_at = created_at.replace(tzinfo=UTC)
                if datetime.now(UTC) - created_at >= timedelta(minutes=1):
                    await self._delete_room(channel)
            elif room.owner_id not in {member.id for member in channel.members}:
                await self._transfer_owner(channel, room, channel.members[0])

    @cleanup_rooms.before_loop
    async def before_cleanup_rooms(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TemporaryVoiceCog(bot))

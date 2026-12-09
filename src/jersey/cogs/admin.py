from __future__ import annotations

import logging
from typing import Any, cast

import discord
from discord import app_commands
from discord.ext import commands
from sqlmodel import select

from jersey.database import get_session
from jersey.models import GuildChannelConfig, GuildJoinRole, GuildVoiceConfig
from jersey.permissions import can_manage_roles, can_manage_voice, is_guild_admin
from jersey.utils.embeds import create_embed, send_embed

log = logging.getLogger(__name__)


def _selected_component_ids(data: object) -> list[int]:
    if not isinstance(data, dict):
        return []
    values = data.get("values", [])
    if not isinstance(values, list):
        return []
    result: list[int] = []
    for value in values:
        try:
            item = int(value)
        except (TypeError, ValueError):
            continue
        if item > 0 and item not in result:
            result.append(item)
    return result


def _selected_component_id(data: object) -> int | None:
    values = _selected_component_ids(data)
    return values[0] if values else None


class AdminPanelView(discord.ui.View):
    SECTIONS = {
        "reminders": (
            "⏰ Reminders",
            "Канал для планировщика и доставки напоминаний в канал.",
        ),
        "polls": (
            "📊 Polls",
            "Канал, в котором участники открывают панель и публикуют голосования.",
        ),
        "audit": (
            "🧾 Аудит-логи",
            "События сервера и команды Discord без содержимого обычных сообщений.",
        ),
        "voice": (
            "🎧 Voice",
            "Настройка категории, в которой создаются временные голосовые комнаты.",
        ),
        "roles": (
            "🎭 Roles",
            "Автоматическая роль новых участников и ручная выдача ролей.",
        ),
        "clear": (
            "🧹 Очистка сообщений",
            "Удаление последних сообщений в выбранном текстовом канале.",
        ),
    }

    def __init__(self, bot: commands.Bot, owner_id: int, guild_id: int) -> None:
        super().__init__(timeout=300)
        self.bot = bot
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.section = "home"
        self.role_action = ""
        self.selected_member: discord.Member | None = None
        self.selected_role: discord.Role | None = None
        self.selected_roles: list[discord.Role] = []
        self.default_limit = 0
        self.voice_category_id: int | None = None
        self.clear_channel_id: int | None = None
        self.panel_message: discord.Message | None = None
        self._build_items()

    def _build_items(self) -> None:
        self.clear_items()
        section_select = discord.ui.Select(
            placeholder=(
                "Раздел настроек" if self.section == "home" else "Перейти в другой раздел"
            ),
            min_values=1,
            max_values=1,
            row=0,
            options=[
                discord.SelectOption(label="Главная", value="home", emoji="⚙️"),
                *[
                    discord.SelectOption(label=label, value=key, description=desc[:100])
                    for key, (label, desc) in self.SECTIONS.items()
                ],
            ],
        )
        section_select.callback = self._section_selected
        self.add_item(section_select)

        if self.section in {"reminders", "polls", "audit"}:
            channel_select = discord.ui.ChannelSelect(
                channel_types=[discord.ChannelType.text],
                placeholder={
                    "reminders": "Выбрать канал напоминаний",
                    "polls": "Выбрать канал голосований",
                    "audit": "Выбрать канал аудит-логов",
                }[self.section],
                min_values=1,
                max_values=1,
                row=1,
            )
            channel_select.callback = self._channel_selected
            self.add_item(channel_select)
            clear = discord.ui.Button(
                label=(
                    "Отключить логирование"
                    if self.section == "audit"
                    else "Сбросить канал"
                ),
                style=discord.ButtonStyle.danger,
                row=2,
            )
            clear.callback = self._clear_channel
            self.add_item(clear)

        elif self.section == "clear":
            channel_select = discord.ui.ChannelSelect(
                channel_types=[discord.ChannelType.text],
                placeholder="Канал для очистки сообщений",
                min_values=1,
                max_values=1,
                row=1,
            )
            channel_select.callback = self._clear_channel_selected
            self.add_item(channel_select)
            clear_button = discord.ui.Button(
                label="Настроить количество и очистить",
                style=discord.ButtonStyle.danger,
                row=2,
                disabled=self.clear_channel_id is None,
            )
            clear_button.callback = self._open_clear_modal
            self.add_item(clear_button)

        elif self.section == "voice":
            category_select = discord.ui.ChannelSelect(
                channel_types=[discord.ChannelType.category],
                placeholder="Категория временных комнат",
                min_values=1,
                max_values=1,
                row=1,
            )
            category_select.callback = self._voice_category_selected
            self.add_item(category_select)
            limit_button = discord.ui.Button(
                label=f"Лимит: {self.default_limit or 'не установлен'}",
                style=discord.ButtonStyle.secondary,
                row=2,
            )
            limit_button.callback = self._open_voice_limit_modal
            self.add_item(limit_button)

        elif self.section == "roles":
            action_select = discord.ui.Select(
                placeholder="Действие с ролями",
                min_values=1,
                max_values=1,
                row=1,
                options=[
                    discord.SelectOption(
                        label="Установить роль новичка", value="join_set", emoji="👋"
                    ),
                    discord.SelectOption(
                        label="Убрать роль новичка", value="join_remove", emoji="🗑️"
                    ),
                    discord.SelectOption(label="Выдать роль участнику", value="give", emoji="➕"),
                ],
            )
            action_select.callback = self._role_action_selected
            self.add_item(action_select)
            if self.role_action in {"join_set", "give"}:
                role_select = discord.ui.RoleSelect(
                    placeholder="Выбрать роль",
                    min_values=1,
                    max_values=25 if self.role_action == "give" else 1,
                    row=2,
                )
                role_select.callback = self._role_selected
                self.add_item(role_select)
            if self.role_action == "give":
                member_select = discord.ui.UserSelect(
                    placeholder="Выбрать участника",
                    min_values=1,
                    max_values=1,
                    row=3,
                )
                member_select.callback = self._member_selected
                self.add_item(member_select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.user.id != self.owner_id
            or interaction.guild_id != self.guild_id
            or not is_guild_admin(interaction)
        ):
            await send_embed(
                interaction,
                self.bot,
                "Управлять панелью может только администратор сервера.",
            )
            return False
        if self.section == "voice" and not can_manage_voice(interaction):
            await send_embed(
                interaction,
                self.bot,
                "Настройка Voice доступна владельцу сервера и администраторам.",
            )
            return False
        if self.section == "roles" and not can_manage_roles(interaction):
            await send_embed(
                interaction,
                self.bot,
                "Управление ролями доступно владельцу сервера и администраторам.",
            )
            return False
        return True

    async def _load_state(
        self,
    ) -> tuple[
        GuildChannelConfig | None,
        GuildVoiceConfig | None,
        GuildJoinRole | None,
    ]:
        async with get_session() as session:
            channels = await session.get(GuildChannelConfig, self.guild_id)
            voice = await session.get(GuildVoiceConfig, self.guild_id)
            join_role = (
                await session.exec(
                    select(GuildJoinRole).where(GuildJoinRole.guild_id == self.guild_id)
                )
            ).first()
        self.voice_category_id = voice.category_id if voice is not None else None
        self.default_limit = voice.default_user_limit if voice is not None else 0
        return channels, voice, join_role

    def build_embed(
        self,
        config: GuildChannelConfig | None = None,
        voice: GuildVoiceConfig | None = None,
        join_role: GuildJoinRole | None = None,
    ) -> discord.Embed:
        if self.section == "home":
            embed = create_embed(
                title="Админ панель сервера",
                description=(
                    "Выбери раздел, который хочешь настроить. "
                    "Все административные действия собраны здесь."
                ),
            )
            reminders = (
                f"<#{config.reminders_channel_id}>"
                if config is not None and config.reminders_channel_id
                else "не настроен"
            )
            polls = (
                f"<#{config.polls_channel_id}>"
                if config is not None and config.polls_channel_id
                else "не настроен"
            )
            category = f"<#{voice.category_id}>" if voice is not None else "не настроена"
            limit = (
                str(voice.default_user_limit)
                if voice is not None and voice.default_user_limit
                else "не установлен"
            )
            role = f"<@&{join_role.role_id}>" if join_role is not None else "не установлена"
            embed.add_field(name="⏰ Reminders", value=f"Канал: {reminders}", inline=False)
            audit_channel = (
                f"<#{config.audit_log_channel_id}>"
                if config is not None and config.audit_log_channel_id
                else "выключено"
            )
            embed.add_field(name="📊 Polls", value=f"Канал: {polls}", inline=False)
            embed.add_field(name="🧾 Аудит-логи", value=f"Канал: {audit_channel}", inline=False)
            embed.add_field(
                name="🎧 Voice",
                value=f"Категория: {category}\nЛимит: {limit}",
                inline=False,
            )
            embed.add_field(name="🎭 Roles", value=f"Роль новичка: {role}", inline=False)
        else:
            label, purpose = self.SECTIONS[self.section]
            description = purpose
            if self.section in {"reminders", "polls", "audit"}:
                channel_id = None
                if config is not None:
                    channel_id = {
                        "reminders": config.reminders_channel_id,
                        "polls": config.polls_channel_id,
                        "audit": config.audit_log_channel_id,
                    }[self.section]
                current_channel = (
                    f"<#{channel_id}>"
                    if channel_id
                    else ("выключено" if self.section == "audit" else "не настроен")
                )
                description += f"\n\n**Текущий канал:** {current_channel}"
                if self.section == "audit":
                    description += (
                        "\n\nЛогируются вход и выход участников, изменения их ролей, "
                        "slash-команды и метаданные создания сообщений. "
                        "Содержимое сообщений и вложения не собираются."
                    )
            elif self.section == "clear":
                channel = (
                    f"<#{self.clear_channel_id}>"
                    if self.clear_channel_id is not None
                    else "не выбран"
                )
                description += (
                    f"\n\n**Канал:** {channel}\nВыбери канал, затем укажи количество сообщений."
                )
            elif self.section == "voice":
                current_category = (
                    f"<#{self.voice_category_id}>"
                    if self.voice_category_id is not None
                    else "не настроена"
                )
                limit = str(self.default_limit) if self.default_limit else "не установлен"
                description += (
                    f"\n\n**Текущая категория:** {current_category}"
                    f"\n**Лимит новых комнат:** {limit}"
                )
            elif self.section == "roles":
                descriptions = {
                    "join_set": "Выбери роль, которая будет автоматически выдаваться новым участникам.",
                    "join_remove": "Отключи автоматическую выдачу роли новым участникам.",
                    "give": "Выбери участника и роль, которую нужно ему выдать.",
                }
                description += "\n\n" + descriptions.get(
                    self.role_action, "Выбери действие с ролями."
                )
            embed = create_embed(title=label, description=description)
        embed.set_footer(text="Jersey • Systems")
        return embed

    async def _sync_panel(self) -> None:
        if self.panel_message is None:
            return
        channels, voice, join_role = await self._load_state()
        await self.panel_message.edit(
            embed=self.build_embed(channels, voice, join_role),
            view=self,
        )

    async def _refresh(self, interaction: discord.Interaction) -> None:
        self._build_items()
        channels, voice, join_role = await self._load_state()
        await interaction.response.edit_message(
            embed=self.build_embed(channels, voice, join_role),
            view=self,
        )

    async def _section_selected(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values", []) if interaction.data else []
        if values and values[0] in {"home", *self.SECTIONS}:
            self.section = str(values[0])
        self.role_action = ""
        self.selected_member = None
        self.selected_role = None
        self.selected_roles = []
        if self.section == "voice" and not can_manage_voice(interaction):
            self.section = "home"
            await send_embed(
                interaction,
                self.bot,
                "Настройка Voice доступна владельцу сервера и администраторам.",
            )
            return
        await self._refresh(interaction)

    async def _channel_selected(self, interaction: discord.Interaction) -> None:
        channel_id = _selected_component_id(interaction.data)
        guild = interaction.guild
        if guild is None:
            await send_embed(interaction, self.bot, "Эта настройка доступна только на сервере.")
            return
        channel = guild.get_channel(channel_id) if channel_id is not None else None
        if not isinstance(channel, discord.TextChannel):
            await send_embed(interaction, self.bot, "Выбери обычный текстовый канал этого сервера.")
            return
        bot_member = guild.me
        if bot_member is None:
            await send_embed(
                interaction,
                self.bot,
                "Не удалось проверить права бота на выбранном канале.",
            )
            return
        permissions = channel.permissions_for(bot_member)
        if not (permissions.view_channel and permissions.send_messages and permissions.embed_links):
            await send_embed(
                interaction,
                self.bot,
                "У бота должны быть права «Просмотр канала», «Отправка сообщений» "
                "и «Встраивание ссылок».",
            )
            return
        async with get_session() as session:
            config = await session.get(GuildChannelConfig, self.guild_id)
            if config is None:
                config = GuildChannelConfig(guild_id=self.guild_id)
            if self.section == "reminders":
                config.reminders_channel_id = channel.id
            elif self.section == "polls":
                config.polls_channel_id = channel.id
            else:
                config.audit_log_channel_id = channel.id
            session.add(config)
            await session.commit()
        if self.section == "audit":
            audit_logs = getattr(self.bot, "audit_logs", None)
            if audit_logs is not None:
                audit_logs.set_channel(self.guild_id, channel.id)
        await interaction.response.edit_message(
            embed=self.build_embed(config),
            view=self,
        )

    async def _clear_channel(self, interaction: discord.Interaction) -> None:
        async with get_session() as session:
            config = await session.get(GuildChannelConfig, self.guild_id)
            if config is not None:
                if self.section == "reminders":
                    config.reminders_channel_id = None
                elif self.section == "polls":
                    config.polls_channel_id = None
                else:
                    config.audit_log_channel_id = None
                session.add(config)
                await session.commit()
        if self.section == "audit":
            audit_logs = getattr(self.bot, "audit_logs", None)
            if audit_logs is not None:
                audit_logs.set_channel(self.guild_id, None)
        await interaction.response.edit_message(embed=self.build_embed(config), view=self)

    async def _clear_channel_selected(self, interaction: discord.Interaction) -> None:
        channel_id = _selected_component_id(interaction.data)
        guild = interaction.guild
        channel = guild.get_channel(channel_id) if guild and channel_id else None
        if not isinstance(channel, discord.TextChannel):
            await send_embed(interaction, self.bot, "Выбери текстовый канал этого сервера.")
            return
        self.clear_channel_id = channel.id
        await self._refresh(interaction)

    async def _open_clear_modal(self, interaction: discord.Interaction) -> None:
        if self.clear_channel_id is None:
            await send_embed(interaction, self.bot, "Сначала выбери канал для очистки.")
            return
        await interaction.response.send_modal(ClearMessagesModal(self))

    async def _open_voice_limit_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(VoiceLimitModal(self))

    async def _voice_category_selected(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        category_id = _selected_component_id(interaction.data)
        category = (
            guild.get_channel(category_id)
            if guild is not None and category_id is not None
            else None
        )
        if not isinstance(category, discord.CategoryChannel):
            await send_embed(interaction, self.bot, "Выбери категорию этого сервера.")
            return
        self.voice_category_id = category.id
        cog = cast(Any, self.bot.get_cog("TemporaryVoiceCog"))
        if cog is None:
            await send_embed(interaction, self.bot, "Модуль временных комнат сейчас недоступен.")
            return
        configured = await cog.setup_voice(interaction, category, self.default_limit, respond=False)
        if not configured:
            await send_embed(
                interaction,
                self.bot,
                "Не удалось сохранить настройки Voice. Проверь права и повтори.",
            )
            return
        channels, voice, join_role = await self._load_state()
        await interaction.response.edit_message(
            embed=self.build_embed(channels, voice, join_role),
            view=self,
        )

    async def _role_action_selected(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values", []) if interaction.data else []
        self.role_action = str(values[0]) if values else ""
        self.selected_member = None
        self.selected_role = None
        self.selected_roles = []
        if self.role_action == "join_remove":
            cog = cast(Any, self.bot.get_cog("RolesCommandsCog"))
            if cog is None:
                await send_embed(interaction, self.bot, "Модуль ролей сейчас недоступен.")
                return
            await cog.remove_join_role(interaction)
            await self._sync_panel()
            return
        await self._refresh(interaction)

    async def _role_selected(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        role_ids = _selected_component_ids(interaction.data)
        selected = [guild.get_role(role_id) for role_id in role_ids] if guild else []
        roles = [role for role in selected if role is not None]
        if not roles or len(roles) != len(role_ids):
            await send_embed(interaction, self.bot, "Не удалось найти все выбранные роли.")
            return
        if self.role_action == "join_set":
            cog = cast(Any, self.bot.get_cog("RolesCommandsCog"))
            if cog is None:
                await send_embed(interaction, self.bot, "Модуль ролей сейчас недоступен.")
                return
            await cog.set_join_role(interaction, roles[0])
            await self._sync_panel()
            return
        self.selected_roles = roles
        if self.selected_member is not None:
            await self._apply_give(interaction)
        else:
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _member_selected(self, interaction: discord.Interaction) -> None:
        member_id = _selected_component_id(interaction.data)
        member = (
            interaction.guild.get_member(member_id)
            if interaction.guild is not None and member_id is not None
            else None
        )
        if member is None:
            await send_embed(interaction, self.bot, "Участник не найден на этом сервере.")
            return
        self.selected_member = member
        if self.selected_roles:
            await self._apply_give(interaction)
        else:
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _apply_give(self, interaction: discord.Interaction) -> None:
        if self.selected_member is None or not self.selected_roles:
            return
        cog = cast(Any, self.bot.get_cog("RolesCommandsCog"))
        if cog is None:
            await send_embed(interaction, self.bot, "Модуль ролей сейчас недоступен.")
            return
        await cog.give_roles(interaction, self.selected_member, self.selected_roles)
        await self._sync_panel()


class VoiceLimitModal(discord.ui.Modal, title="Лимит временной комнаты"):
    limit = discord.ui.TextInput(
        label="Количество участников (0 — без лимита)",
        min_length=1,
        max_length=2,
        default="0",
    )

    def __init__(self, view: AdminPanelView) -> None:
        super().__init__()
        self.admin_view = view
        self.limit.default = str(view.default_limit)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if (
            interaction.user.id != self.admin_view.owner_id
            or not is_guild_admin(interaction)
            or not can_manage_voice(interaction)
        ):
            await send_embed(
                interaction,
                self.admin_view.bot,
                "У тебя больше нет доступа к настройкам Voice.",
            )
            return
        try:
            limit = int(str(self.limit))
        except ValueError:
            await interaction.response.send_message(
                embed=create_embed(
                    title="Некорректный лимит",
                    description="Укажи целое число от 0 до 99.",
                ),
                ephemeral=True,
            )
            return
        if not 0 <= limit <= 99:
            await interaction.response.send_message(
                embed=create_embed(
                    title="Некорректный лимит",
                    description="Укажи целое число от 0 до 99.",
                ),
                ephemeral=True,
            )
            return
        guild = interaction.guild
        category = (
            guild.get_channel(self.admin_view.voice_category_id)
            if guild is not None and self.admin_view.voice_category_id is not None
            else None
        )
        if not isinstance(category, discord.CategoryChannel):
            await send_embed(
                interaction,
                self.admin_view.bot,
                "Сначала выбери категорию временных комнат.",
            )
            return
        self.admin_view.default_limit = limit
        cog = cast(Any, self.admin_view.bot.get_cog("TemporaryVoiceCog"))
        if cog is None:
            await send_embed(
                interaction,
                self.admin_view.bot,
                "Модуль временных комнат сейчас недоступен.",
            )
            return
        await cog.setup_voice(interaction, category, limit)
        channels, voice, join_role = await self.admin_view._load_state()
        if self.admin_view.panel_message is not None:
            await self.admin_view.panel_message.edit(
                embed=self.admin_view.build_embed(channels, voice, join_role),
                view=self.admin_view,
            )


class AdminCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="admin", description="Открыть административную панель сервера")
    @app_commands.guild_only()
    async def admin(self, interaction: discord.Interaction) -> None:
        if not is_guild_admin(interaction):
            await send_embed(
                interaction, self.bot, "Панель доступна владельцу сервера и администраторам."
            )
            return
        view = AdminPanelView(self.bot, interaction.user.id, interaction.guild_id or 0)
        channels, voice, join_role = await view._load_state()
        await interaction.response.send_message(
            embed=view.build_embed(channels, voice, join_role), view=view, ephemeral=True
        )
        view.panel_message = await interaction.original_response()


class ClearMessagesModal(discord.ui.Modal, title="Очистка сообщений"):
    amount = discord.ui.TextInput(
        label="Количество последних сообщений (1–100)",
        min_length=1,
        max_length=3,
        default="20",
    )

    def __init__(self, view: AdminPanelView) -> None:
        super().__init__()
        self.admin_view = view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        view = self.admin_view
        guild = interaction.guild
        actor = interaction.user
        if (
            interaction.user.id != view.owner_id
            or not is_guild_admin(interaction)
            or guild is None
            or not isinstance(actor, discord.Member)
        ):
            await send_embed(interaction, view.bot, "У тебя больше нет доступа к очистке.")
            return
        try:
            amount = int(str(self.amount))
        except ValueError:
            await send_embed(interaction, view.bot, "Укажи целое число от 1 до 100.")
            return
        if not 1 <= amount <= 100:
            await send_embed(interaction, view.bot, "Укажи целое число от 1 до 100.")
            return
        target = guild.get_channel(view.clear_channel_id) if view.clear_channel_id else None
        if not isinstance(target, discord.TextChannel):
            await send_embed(interaction, view.bot, "Выбранный канал больше не существует.")
            return
        if not target.permissions_for(actor).manage_messages:
            await send_embed(
                interaction, view.bot, "Нужно право «Управление сообщениями» в канале."
            )
            return
        bot_member = guild.me
        permissions = target.permissions_for(bot_member) if bot_member else None
        if permissions is None or not (
            permissions.view_channel
            and permissions.read_message_history
            and permissions.manage_messages
        ):
            await send_embed(
                interaction,
                view.bot,
                "Боту нужны права просмотра, истории сообщений и управления сообщениями.",
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            deleted = await target.purge(
                limit=amount, bulk=True, reason=f"/admin clear by {actor.id}"
            )
        except discord.Forbidden:
            await send_embed(
                interaction, view.bot, "Discord запретил удаление. Проверь права бота."
            )
            return
        except discord.HTTPException:
            log.exception("Discord API failed while clearing channel %s", target.id)
            await send_embed(
                interaction, view.bot, "Discord API не выполнил очистку. Попробуй позже."
            )
            return
        await send_embed(
            interaction,
            view.bot,
            f"Удалено сообщений: **{len(deleted)}** из проверенных **{amount}**.",
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))

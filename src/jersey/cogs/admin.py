from __future__ import annotations

from typing import Any, cast

import discord
from discord import app_commands
from sqlmodel import select
from discord.ext import commands

from jersey.database import get_session
from jersey.models import GuildChannelConfig, GuildJoinRole, GuildVoiceConfig
from jersey.permissions import can_manage_roles, can_manage_voice, is_guild_admin
from jersey.utils.embeds import create_embed, send_embed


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
        "voice": (
            "🎧 Voice",
            "Настройка категории, в которой создаются временные голосовые комнаты.",
        ),
        "roles": (
            "🎭 Roles",
            "Автоматическая роль новых участников и ручная выдача ролей.",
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
        self.default_limit = 0
        self.voice_category_id: int | None = None
        self.panel_message: discord.Message | None = None
        self._build_items()

    def _build_items(self) -> None:
        self.clear_items()
        section_select = discord.ui.Select(
            placeholder=(
                "Раздел настроек"
                if self.section == "home"
                else "Перейти в другой раздел"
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

        if self.section in {"reminders", "polls"}:
            channel_select = discord.ui.ChannelSelect(
                channel_types=[discord.ChannelType.text],
                placeholder=(
                    "Выбрать канал напоминаний"
                    if self.section == "reminders"
                    else "Выбрать канал голосований"
                ),
                min_values=1,
                max_values=1,
                row=1,
            )
            channel_select.callback = self._channel_selected
            self.add_item(channel_select)
            clear = discord.ui.Button(
                label="Сбросить канал", style=discord.ButtonStyle.danger, row=2
            )
            clear.callback = self._clear_channel
            self.add_item(clear)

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
                label=f"Лимит: {self.default_limit or 'без лимита'}",
                style=discord.ButtonStyle.secondary,
                row=2,
            )
            limit_button.callback = self._open_voice_limit_modal
            self.add_item(limit_button)
            save_voice = discord.ui.Button(
                label="Сохранить настройки Voice",
                style=discord.ButtonStyle.success,
                row=3,
            )
            save_voice.callback = self._save_voice_settings
            self.add_item(save_voice)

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
                    discord.SelectOption(
                        label="Выдать роль участнику", value="give", emoji="➕"
                    ),
                ],
            )
            action_select.callback = self._role_action_selected
            self.add_item(action_select)
            if self.role_action in {"join_set", "give"}:
                role_select = discord.ui.RoleSelect(
                    placeholder="Выбрать роль",
                    min_values=1,
                    max_values=1,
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
        if interaction.user.id != self.owner_id or not is_guild_admin(interaction):
            await send_embed(
                interaction,
                self.bot,
                "Управлять панелью может только администратор сервера.",
            )
            return False
        if self.section == "voice" and not can_manage_voice(interaction):
            await send_embed(
                interaction, self.bot, "Настройка Voice доступна владельцу сервера."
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

    async def _config(self) -> GuildChannelConfig | None:
        async with get_session() as session:
            return await session.get(GuildChannelConfig, self.guild_id)

    async def _load_state(
        self,
    ) -> tuple[GuildChannelConfig | None, GuildVoiceConfig | None, GuildJoinRole | None]:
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
            embed.add_field(name="📊 Polls", value=f"Канал: {polls}", inline=False)
            embed.add_field(
                name="🎧 Voice",
                value=f"Категория: {category}\nЛимит: {limit}",
                inline=False,
            )
            embed.add_field(name="🎭 Roles", value=f"Роль новичка: {role}", inline=False)
        else:
            label, purpose = self.SECTIONS[self.section]
            description = purpose
            if self.section in {"reminders", "polls"}:
                channel_id = None
                if config is not None:
                    channel_id = (
                        config.reminders_channel_id
                        if self.section == "reminders"
                        else config.polls_channel_id
                    )
                current_channel = f"<#{channel_id}>" if channel_id else "не настроен"
                description += f"\n\n**Текущий канал:** {current_channel}"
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
        embed.set_footer(text="Jersey • Systems  ·  Настройки сервера")
        return embed

    async def _refresh(self, interaction: discord.Interaction) -> None:
        if self.section == "voice":
            async with get_session() as session:
                voice_config = await session.get(GuildVoiceConfig, self.guild_id)
            self.voice_category_id = (
                voice_config.category_id if voice_config is not None else None
            )
            self.default_limit = (
                voice_config.default_user_limit if voice_config is not None else 0
            )
        self._build_items()
        await interaction.response.edit_message(
            embed=self.build_embed(await self._config()),
            view=self,
        )

    async def _section_selected(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values", []) if interaction.data else []
        if values and values[0] in {"home", *self.SECTIONS}:
            self.section = str(values[0])
        self.role_action = ""
        self.selected_member = None
        self.selected_role = None
        if self.section == "voice" and not can_manage_voice(interaction):
            self.section = "home"
            await send_embed(
                interaction, self.bot, "Настройка Voice доступна владельцу сервера."
            )
            return
        await self._refresh(interaction)

    async def _channel_selected(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values", []) if interaction.data else []
        try:
            channel_id = int(values[0]) if values else 0
        except (TypeError, ValueError):
            channel_id = 0
        guild = interaction.guild
        if guild is None:
            await send_embed(interaction, self.bot, "Эта настройка доступна только на сервере.")
            return
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            await send_embed(
                interaction, self.bot, "Выбери обычный текстовый канал этого сервера."
            )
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
        if not (
            permissions.view_channel
            and permissions.send_messages
            and permissions.embed_links
        ):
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
            else:
                config.polls_channel_id = channel.id
            session.add(config)
            await session.commit()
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
                else:
                    config.polls_channel_id = None
                session.add(config)
                await session.commit()
        await interaction.response.edit_message(embed=self.build_embed(config), view=self)

    async def _open_voice_limit_modal(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(VoiceLimitModal(self))

    async def _save_voice_settings(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        category = (
            guild.get_channel(self.voice_category_id)
            if guild is not None and self.voice_category_id is not None
            else None
        )
        if not isinstance(category, discord.CategoryChannel):
            await send_embed(
                interaction,
                self.bot,
                "Сначала выбери категорию временных комнат.",
            )
            return
        cog = cast(Any, self.bot.get_cog("TemporaryVoiceCog"))
        if cog is None:
            await send_embed(
                interaction,
                self.bot,
                "Модуль временных комнат сейчас недоступен.",
            )
            return
        await cog.setup_voice(interaction, category, self.default_limit)
        if interaction.message is not None:
            await interaction.message.edit(embed=self.build_embed(), view=self)

    async def _voice_category_selected(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values", []) if interaction.data else []
        guild = interaction.guild
        category = guild.get_channel(int(values[0])) if guild is not None and values else None
        if not isinstance(category, discord.CategoryChannel):
            await send_embed(
                interaction, self.bot, "Выбери категорию этого сервера."
            )
            return
        self.voice_category_id = category.id
        cog = cast(Any, self.bot.get_cog("TemporaryVoiceCog"))
        if cog is None:
            await send_embed(
                interaction, self.bot, "Модуль временных комнат сейчас недоступен."
            )
            return
        await cog.setup_voice(interaction, category, self.default_limit)
        if interaction.message is not None:
            await interaction.message.edit(embed=self.build_embed(), view=self)

    async def _role_action_selected(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values", []) if interaction.data else []
        self.role_action = str(values[0]) if values else ""
        self.selected_member = None
        self.selected_role = None
        if self.role_action == "join_remove":
            cog = cast(Any, self.bot.get_cog("RolesCommandsCog"))
            if cog is None:
                await send_embed(
                    interaction, self.bot, "Модуль ролей сейчас недоступен."
                )
                return
            await cog.remove_join_role(interaction)
            return
        await self._refresh(interaction)

    async def _role_selected(self, interaction: discord.Interaction) -> None:
        values = getattr(interaction, "data", None) or {}
        raw_values = values.get("values", [])
        if not raw_values:
            await send_embed(interaction, self.bot, "Выбери роль.")
            return
        role_id = int(raw_values[0])
        role = interaction.guild.get_role(role_id) if interaction.guild else None
        if role is None:
            await send_embed(
                interaction, self.bot, "Роль не найдена на этом сервере."
            )
            return
        self.selected_role = role
        if self.role_action == "join_set":
            cog = cast(Any, self.bot.get_cog("RolesCommandsCog"))
            if cog is None:
                await send_embed(interaction, self.bot, "Модуль ролей сейчас недоступен.")
                return
            await cog.set_join_role(interaction, role)
            return
        if self.selected_member is not None:
            await self._apply_give(interaction)
        else:
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _member_selected(self, interaction: discord.Interaction) -> None:
        values = getattr(interaction, "data", None) or {}
        raw_values = values.get("values", [])
        member_id = int(raw_values[0]) if raw_values else 0
        member = interaction.guild.get_member(member_id) if interaction.guild else None
        if member is None:
            await send_embed(
                interaction, self.bot, "Участник не найден на этом сервере."
            )
            return
        self.selected_member = member
        if self.selected_role is not None:
            await self._apply_give(interaction)
        else:
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _apply_give(self, interaction: discord.Interaction) -> None:
        if self.selected_member is None or self.selected_role is None:
            return
        cog = cast(Any, self.bot.get_cog("RolesCommandsCog"))
        if cog is None:
            await send_embed(interaction, self.bot, "Модуль ролей сейчас недоступен.")
            return
        await cog.give_role(interaction, self.selected_member, self.selected_role)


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
        self.admin_view.default_limit = limit
        await interaction.response.send_message(
            embed=create_embed(
                title="Лимит обновлён",
                description=(
                    f"Лимит новых комнат: **{limit or 'без лимита'}**. "
                    "Нажми «Сохранить настройки Voice»."
                ),
            ),
            ephemeral=True,
        )
        if self.admin_view.panel_message is not None:
            await self.admin_view.panel_message.edit(
                embed=self.admin_view.build_embed(),
                view=self.admin_view,
            )


class AdminCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="admin", description="Панель настроек сервера")
    @app_commands.guild_only()
    async def admin_panel(self, interaction: discord.Interaction) -> None:
        if not is_guild_admin(interaction):
            await send_embed(
                interaction,
                self.bot,
                "Панель доступна владельцу сервера и администраторам.",
            )
            return
        view = AdminPanelView(self.bot, interaction.user.id, interaction.guild_id or 0)
        await interaction.response.send_message(
            embed=view.build_embed(),
            view=view,
            ephemeral=True,
        )
        view.panel_message = await interaction.original_response()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))

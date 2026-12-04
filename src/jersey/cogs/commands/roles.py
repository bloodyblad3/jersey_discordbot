from __future__ import annotations

import json
import logging

import discord
from discord import app_commands
from discord.ext import commands
from sqlmodel import select

from jersey.cogs.community import GameRoleView, _role_options
from jersey.database import get_session
from jersey.models import GameRolePanel, GuildJoinRole, ReactionRoleMessage
from jersey.utils.embeds import create_embed, send_embed

log = logging.getLogger(__name__)


def _panel_creation_message(jump_url: str, message_id: int, next_step: str) -> str:
    return f"Панель создана: {jump_url}\nMessage ID: `{message_id}`\nСледующий шаг: {next_step}."


def _role_options(raw: str) -> list[dict[str, str | int]]:
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(value, list):
        return []
    return [
        item
        for item in value
        if isinstance(item, dict)
        and isinstance(item.get("id"), int)
        and isinstance(item.get("label"), str)
    ][:25]


class GameRoleSelect(discord.ui.Select):
    def __init__(self, bot: commands.Bot, roles: list[dict[str, str | int]]) -> None:
        self.bot = bot
        options = [
            discord.SelectOption(label=str(item["label"])[:100], value=str(item["id"]))
            for item in roles
        ]
        super().__init__(
            placeholder="Выбери игру — роль включится или выключится",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="jersey:game_roles",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        reset_view = GameRoleView(
            self.bot,
            [{"id": int(option.value), "label": option.label} for option in self.options],
        )
        await interaction.response.edit_message(view=reset_view)

        guild = interaction.guild
        member = interaction.user
        if guild is None or not isinstance(member, discord.Member):
            await send_embed(interaction, self.bot, "❌ Это меню работает только на сервере.")
            return

        role_id = _selected_role_id(interaction.data)
        if role_id is None:
            await send_embed(interaction, self.bot, "❌ Не удалось определить выбранную роль.")
            return

        role = guild.get_role(role_id)
        bot_member = guild.me
        if role is None:
            await send_embed(interaction, self.bot, "❌ Эта роль больше не существует.")
            return
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            await send_embed(interaction, self.bot, "❌ Боту нужно право Manage Roles.")
            return
        if role.is_default() or role.managed or role >= bot_member.top_role:
            await send_embed(
                interaction,
                self.bot,
                "❌ Бот не может управлять этой ролью из-за её иерархии.",
            )
            return

        lock = _member_role_lock(guild.id, member.id)
        try:
            async with lock:
                # The cache may lag behind a previous interaction; fetch authoritative roles.
                current_member = await guild.fetch_member(member.id)
                if role in current_member.roles:
                    await current_member.remove_roles(
                        role,
                        reason="Game role menu toggle",
                    )
                    message = f"Роль {role.mention} снята."
                else:
                    await current_member.add_roles(
                        role,
                        reason="Game role menu toggle",
                    )
                    message = f"Роль {role.mention} выдана."
        except discord.NotFound:
            message = "❌ Не удалось найти участника на сервере."
        except discord.Forbidden:
            message = "❌ Discord запретил изменить эту роль. Проверьте права и иерархию ролей."
        except discord.HTTPException:
            log.exception(
                "Could not toggle game role %s for member %s",
                role.id,
                member.id,
            )
            message = "❌ Не удалось изменить роль. Попробуйте ещё раз."

        await send_embed(interaction, self.bot, message)


class GameRoleView(discord.ui.View):
    def __init__(self, bot: commands.Bot, roles: list[dict[str, str | int]]) -> None:
        super().__init__(timeout=None)
        self.add_item(GameRoleSelect(bot, roles))


class CommunityCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        async with get_session() as session:
            panels = (await session.exec(select(GameRolePanel))).all()
        for panel in panels:
            roles = _role_options(panel.roles_json)
            if roles:
                self.bot.add_view(
                    GameRoleView(self.bot, roles),
                    message_id=panel.message_id,
                )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        async with get_session() as session:
            config = (
                await session.exec(
                    select(GuildJoinRole).where(GuildJoinRole.guild_id == member.guild.id)
                )
            ).first()
        if config is None:
            return

        role = member.guild.get_role(config.role_id)
        bot_member = member.guild.me
        if role is None:
            log.warning(
                "Configured join role %s no longer exists in guild %s",
                config.role_id,
                member.guild.id,
            )
            return
        if (
            bot_member is None
            or not bot_member.guild_permissions.manage_roles
            or role >= bot_member.top_role
        ):
            log.warning(
                "Bot cannot assign join role %s in guild %s",
                role.id,
                member.guild.id,
            )
            return

        try:
            await member.add_roles(role, reason="Configured automatic join role")
        except discord.Forbidden:
            log.warning(
                "Discord denied automatic join role %s in guild %s",
                role.id,
                member.guild.id,
            )
        except discord.HTTPException:
            log.exception("Failed to assign join role to member %s", member.id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CommunityCog(bot))


class RolesCommandsCog(commands.Cog):
    roles = app_commands.Group(name="roles", description="Панели и управление ролями")
    panel = app_commands.Group(
        name="panel",
        description="Создавать панели выдачи ролей",
        parent=roles,
    )
    game = app_commands.Group(
        name="game",
        description="Управлять игровыми ролями",
        parent=roles,
    )
    join = app_commands.Group(
        name="join",
        description="Настроить роль новых участников",
        parent=roles,
    )
    reaction = app_commands.Group(
        name="reaction",
        description="Настроить роли за реакции",
        parent=roles,
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _get_panel(
        self,
        interaction: discord.Interaction,
        message_id: str,
    ) -> GameRolePanel | None:
        guild = interaction.guild
        if guild is None:
            return None
        try:
            numeric_id = int(message_id)
        except ValueError:
            return None

        async with get_session() as session:
            return (
                await session.exec(
                    select(GameRolePanel).where(
                        GameRolePanel.guild_id == guild.id,
                        GameRolePanel.message_id == numeric_id,
                    )
                )
            ).first()

    @panel.command(
        name="create",
        description="Создать панель выдачи ролей",
    )
    @app_commands.choices(
        panel_type=[
            app_commands.Choice(name="Выпадающее меню", value="menu"),
            app_commands.Choice(name="Реакции", value="reactions"),
        ]
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def create_role_panel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        panel_type: app_commands.Choice[str],
        title: str = "Выбери свои роли",
        description: str = "Выбери интересующие тебя роли с помощью элементов под сообщением.",
    ) -> None:
        guild = interaction.guild
        if guild is None or channel.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выберите текстовый канал этого сервера.")
            return

        await interaction.response.defer(ephemeral=True)
        embed = create_embed(title=title, description=description, guild=guild, bot=self.bot)
        if panel_type.value == "menu":
            embed.add_field(
                name="Как это работает",
                value="Выбор выдаёт роль. Повторный выбор снимает её.",
                inline=False,
            )
        else:
            embed.add_field(
                name="Как это работает",
                value="Добавьте эмодзи и роли командами управления реакциями.",
                inline=False,
            )

        message = await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        try:
            async with get_session() as session:
                if panel_type.value == "menu":
                    session.add(
                        GameRolePanel(
                            guild_id=guild.id,
                            channel_id=channel.id,
                            message_id=message.id,
                        )
                    )
                else:
                    session.add(
                        ReactionRoleMessage(
                            guild_id=guild.id,
                            channel_id=channel.id,
                            message_id=message.id,
                            emoji_role_map="{}",
                        )
                    )
                await session.commit()
        except Exception:
            await message.delete()
            raise

        next_step = "/roles game add" if panel_type.value == "menu" else "/roles reaction add"
        await send_embed(
            interaction,
            self.bot,
            _panel_creation_message(message.jump_url, message.id, next_step),
        )

    @game.command(
        name="add",
        description="Добавить игру и роль в панель",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def add_game_role(
        self,
        interaction: discord.Interaction,
        message_id: str,
        role: discord.Role,
        label: str = "",
    ) -> None:
        guild = interaction.guild
        if guild is None or role.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выберите роль этого сервера.")
            return

        bot_member = guild.me
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            await send_embed(interaction, self.bot, "Боту нужно право Manage Roles.")
            return
        if role.is_default() or role.managed or role >= bot_member.top_role:
            await send_embed(
                interaction,
                self.bot,
                "Бот не может управлять этой ролью из-за её типа или иерархии.",
            )
            return

        await interaction.response.defer(ephemeral=True)
        panel = await self._get_panel(interaction, message_id)
        if panel is None:
            await send_embed(
                interaction,
                self.bot,
                "Панель не найдена. Создайте её через /roles panel create "
                "с типом «Выпадающее меню».",
            )
            return

        roles = _role_options(panel.roles_json)
        if any(int(item["id"]) == role.id for item in roles):
            await send_embed(interaction, self.bot, "Эта роль уже добавлена в панель.")
            return
        if len(roles) >= 25:
            await send_embed(
                interaction,
                self.bot,
                "В одной панели Discord можно разместить не более 25 ролей.",
            )
            return

        roles.append({"id": role.id, "label": (label.strip() or role.name)[:100]})
        channel = guild.get_channel(panel.channel_id)
        if not isinstance(channel, discord.TextChannel):
            await send_embed(interaction, self.bot, "Канал панели не найден.")
            return
        try:
            message = await channel.fetch_message(panel.message_id)
            view = GameRoleView(self.bot, roles)
            await message.edit(view=view)
        except discord.HTTPException:
            log.exception("Could not update game-role panel %s", panel.message_id)
            await send_embed(
                interaction,
                self.bot,
                "Не удалось обновить сообщение панели в Discord.",
            )
            return

        async with get_session() as session:
            stored = (
                await session.exec(
                    select(GameRolePanel).where(GameRolePanel.message_id == panel.message_id)
                )
            ).first()
            if stored is not None:
                stored.roles_json = json.dumps(roles, ensure_ascii=False)
                session.add(stored)
                await session.commit()

        self.bot.add_view(view, message_id=panel.message_id)
        await send_embed(
            interaction,
            self.bot,
            f"Добавлена игра **{roles[-1]['label']}** → {role.mention}",
        )

    @game.command(
        name="remove",
        description="Удалить игру из панели",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_game_role(
        self,
        interaction: discord.Interaction,
        message_id: str,
        role: discord.Role,
    ) -> None:
        guild = interaction.guild
        if guild is None or role.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выберите роль этого сервера.")
            return

        await interaction.response.defer(ephemeral=True)
        panel = await self._get_panel(interaction, message_id)
        if panel is None:
            await send_embed(interaction, self.bot, "Панель не найдена.")
            return

        existing_roles = _role_options(panel.roles_json)
        roles = [item for item in existing_roles if int(item["id"]) != role.id]
        if len(roles) == len(existing_roles):
            await send_embed(interaction, self.bot, "Эта роль не найдена в панели.")
            return

        channel = guild.get_channel(panel.channel_id)
        if not isinstance(channel, discord.TextChannel):
            await send_embed(interaction, self.bot, "Канал панели не найден.")
            return
        try:
            message = await channel.fetch_message(panel.message_id)
            view = GameRoleView(self.bot, roles) if roles else None
            await message.edit(view=view)
        except discord.HTTPException:
            log.exception("Could not update game-role panel %s", panel.message_id)
            await send_embed(
                interaction,
                self.bot,
                "Не удалось обновить сообщение панели в Discord.",
            )
            return

        async with get_session() as session:
            stored = (
                await session.exec(
                    select(GameRolePanel).where(GameRolePanel.message_id == panel.message_id)
                )
            ).first()
            if stored is not None:
                stored.roles_json = json.dumps(roles, ensure_ascii=False)
                session.add(stored)
                await session.commit()

        await send_embed(
            interaction,
            self.bot,
            f"Удалена игровая роль {role.mention} из панели.",
        )

    @join.command(
        name="set",
        description="Настроить роль для новых участников",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def set_join_role(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
    ) -> None:
        guild = interaction.guild
        if guild is None or role.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выберите роль этого сервера.")
            return

        bot_member = guild.me
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            await send_embed(interaction, self.bot, "Боту нужно право Manage Roles.")
            return
        if role.is_default() or role.managed or role >= bot_member.top_role:
            await send_embed(
                interaction,
                self.bot,
                "Бот не может выдавать эту роль из-за её типа или иерархии.",
            )
            return

        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            config = (
                await session.exec(select(GuildJoinRole).where(GuildJoinRole.guild_id == guild.id))
            ).first()
            if config is None:
                config = GuildJoinRole(guild_id=guild.id, role_id=role.id)
            else:
                config.role_id = role.id
            session.add(config)
            await session.commit()

        await send_embed(
            interaction,
            self.bot,
            f"Автоматическая роль новых участников: {role.mention}",
        )

    @join.command(
        name="clear",
        description="Отключить автоматическую роль новых участников",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_join_role(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return

        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            config = (
                await session.exec(select(GuildJoinRole).where(GuildJoinRole.guild_id == guild.id))
            ).first()
            if config is not None:
                await session.delete(config)
                await session.commit()

        await send_embed(interaction, self.bot, "Автоматическая роль отключена.")

    @reaction.command(
        name="add", description="Добавить пару эмодзи→роль к сообщению"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def add_reaction_role(
        self,
        interaction: discord.Interaction,
        message_id: str,
        emoji: str,
        role: discord.Role,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            numeric_id = int(message_id)
        except ValueError:
            await send_embed(
                interaction,
                self.bot,
                "❌ `message_id` должен быть числом.",
            )
            return
        if interaction.guild is None or role.guild.id != interaction.guild.id:
            await send_embed(
                interaction,
                self.bot,
                "Выберите роль этого сервера.",
            )
            return
        bot_member = interaction.guild.me
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            await send_embed(
                interaction,
                self.bot,
                "❌ Боту нужно право Manage Roles.",
            )
            return
        if role.is_default() or role.managed or role >= bot_member.top_role:
            await send_embed(
                interaction,
                self.bot,
                "❌ Бот не может управлять этой ролью из-за её типа или иерархии.",
            )
            return

        async with get_session() as session:
            role_message = (
                await session.exec(
                    select(ReactionRoleMessage).where(
                        ReactionRoleMessage.message_id == numeric_id,
                        ReactionRoleMessage.guild_id == interaction.guild_id,
                    )
                )
            ).first()
            if role_message is None:
                await send_embed(
                    interaction,
                    self.bot,
                    "❌ Сообщение не найдено в базе.",
                )
                return
            channel = interaction.guild.get_channel(role_message.channel_id)
            if not isinstance(channel, discord.TextChannel):
                await send_embed(
                    interaction,
                    self.bot,
                    "❌ Канал сообщения не найден.",
                )
                return
            try:
                message = await channel.fetch_message(numeric_id)
            except discord.NotFound:
                await send_embed(
                    interaction,
                    self.bot,
                    "❌ Сообщение не найдено в Discord.",
                )
                return
            emoji_role_map: dict[str, int] = json.loads(role_message.emoji_role_map)
            if emoji in emoji_role_map:
                await send_embed(
                    interaction,
                    self.bot,
                    f"⚠️ {emoji} уже привязан к роли <@&{emoji_role_map[emoji]}>.",
                )
                return
            try:
                await message.add_reaction(emoji)
            except discord.HTTPException:
                log.exception("Could not add reaction %s to message %s", emoji, numeric_id)
                await send_embed(
                    interaction,
                    self.bot,
                    "❌ Не удалось добавить эту реакцию.",
                )
                return
            emoji_role_map[emoji] = role.id
            role_message.emoji_role_map = json.dumps(emoji_role_map, ensure_ascii=False)
            session.add(role_message)
            await session.commit()
        await send_embed(
            interaction,
            self.bot,
            f"✅ Добавлено: {emoji} → {role.mention}",
        )

    @reaction.command(name="list", description="Показать роли сообщения")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_roles=True)
    @app_commands.checks.has_permissions(manage_roles=True)
    async def list_reaction_roles(self, interaction: discord.Interaction, message_id: str) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            numeric_id = int(message_id)
        except ValueError:
            await send_embed(
                interaction,
                self.bot,
                "❌ `message_id` должен быть числом.",
            )
            return
        async with get_session() as session:
            role_message = (
                await session.exec(
                    select(ReactionRoleMessage).where(
                        ReactionRoleMessage.message_id == numeric_id,
                        ReactionRoleMessage.guild_id == interaction.guild_id,
                    )
                )
            ).first()
        if role_message is None:
            await send_embed(
                interaction,
                self.bot,
                "❌ Сообщение не найдено.",
            )
            return
        emoji_role_map = json.loads(role_message.emoji_role_map)
        lines = [f"{emoji} → <@&{role_id}>" for emoji, role_id in emoji_role_map.items()]
        embed = create_embed(
            title="Привязанные роли",
            description="\n".join(lines) or "Пусто",
            guild=interaction.guild,
            bot=self.bot,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @reaction.command(name="remove", description="Удалить пару эмодзи→роль")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_reaction_role(
        self, interaction: discord.Interaction, message_id: str, emoji: str
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            numeric_id = int(message_id)
        except ValueError:
            await send_embed(
                interaction,
                self.bot,
                "❌ `message_id` должен быть числом.",
            )
            return
        async with get_session() as session:
            role_message = (
                await session.exec(
                    select(ReactionRoleMessage).where(
                        ReactionRoleMessage.message_id == numeric_id,
                        ReactionRoleMessage.guild_id == interaction.guild_id,
                    )
                )
            ).first()
            if role_message is None:
                await send_embed(
                    interaction,
                    self.bot,
                    "❌ Сообщение не найдено.",
                )
                return
            emoji_role_map = json.loads(role_message.emoji_role_map)
            if emoji not in emoji_role_map:
                await send_embed(
                    interaction,
                    self.bot,
                    f"❌ Пары с `{emoji}` нет.",
                )
                return
            role_id = emoji_role_map.pop(emoji)
            role_message.emoji_role_map = json.dumps(emoji_role_map, ensure_ascii=False)
            session.add(role_message)
            await session.commit()
            channel = (
                interaction.guild.get_channel(role_message.channel_id)
                if interaction.guild
                else None
            )
            if isinstance(channel, discord.TextChannel) and self.bot.user:
                try:
                    message = await channel.fetch_message(numeric_id)
                    await message.remove_reaction(emoji, self.bot.user)
                except discord.HTTPException:
                    log.warning(
                        "Could not remove bot reaction %s from message %s",
                        emoji,
                        numeric_id,
                    )
        await send_embed(
            interaction,
            self.bot,
            f"✅ Удалена пара {emoji} (роль <@&{role_id}>)",
        )

    @reaction.command(
        name="edit",
        description="Изменить роль, привязанную к эмодзи в сообщении",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def edit_reaction_role(
        self,
        interaction: discord.Interaction,
        message_id: str,
        emoji: str,
        role: discord.Role,
    ) -> None:
        try:
            numeric_id = int(message_id)
        except ValueError:
            await send_embed(
                interaction,
                self.bot,
                "message_id должен быть числом.",
            )
            return
        guild = interaction.guild
        bot_member = guild.me if guild else None
        if guild is None or role.guild.id != guild.id:
            await send_embed(
                interaction,
                self.bot,
                "Выберите роль этого сервера.",
            )
            return
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            await send_embed(
                interaction,
                self.bot,
                "❌ Боту нужно право Manage Roles.",
            )
            return
        if role.is_default() or role.managed or role >= bot_member.top_role:
            await send_embed(
                interaction,
                self.bot,
                "❌ Бот не может управлять этой ролью из-за её типа или иерархии.",
            )
            return
        async with get_session() as session:
            record = (
                await session.exec(
                    select(ReactionRoleMessage).where(
                        ReactionRoleMessage.guild_id == guild.id,
                        ReactionRoleMessage.message_id == numeric_id,
                    )
                )
            ).first()
            if record is None:
                await send_embed(
                    interaction,
                    self.bot,
                    "Сообщение не найдено в конфигурации.",
                )
                return
            mapping = json.loads(record.emoji_role_map or "{}")
            if emoji not in mapping:
                await send_embed(
                    interaction,
                    self.bot,
                    f"Эмодзи {emoji} не привязано к этому сообщению.",
                )
                return
            mapping[emoji] = role.id
            record.emoji_role_map = json.dumps(mapping, ensure_ascii=False)
            session.add(record)
            await session.commit()
        await send_embed(
            interaction,
            self.bot,
            f"✅ Привязка обновлена: {emoji} → {role.mention}.",
        )

    @reaction.command(
        name="panels",
        description="Показать все сообщения Reaction Roles на сервере",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def reaction_roles(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await send_embed(
                interaction,
                self.bot,
                "Команда доступна только на сервере.",
            )
            return
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            records = (
                await session.exec(
                    select(ReactionRoleMessage).where(ReactionRoleMessage.guild_id == guild.id)
                )
            ).all()
        embed = create_embed(title="🎭 Reaction Roles", guild=guild, bot=self.bot)
        if not records:
            embed.description = "Настроенных сообщений пока нет."
        else:
            for record in records[:20]:
                channel = guild.get_channel(record.channel_id)
                mapping = json.loads(record.emoji_role_map or "{}")
                lines = [f"{emoji} → <@&{role_id}>" for emoji, role_id in mapping.items()]
                mapping_text = "\n".join(lines) if lines else "Пары ролей не настроены"
                if len(mapping_text) > 850:
                    mapping_text = mapping_text[:847] + "..."
                embed.add_field(
                    name=f"Сообщение {record.message_id}",
                    value=(
                        f"Канал: {channel.mention if channel else '❌ удалён'}\n"
                        + mapping_text
                        + f"\n[Открыть сообщение](https://discord.com/channels/{guild.id}/{record.channel_id}/{record.message_id})"
                    )[:1024],
                    inline=False,
                )
            if len(records) > 20:
                embed.description = (
                    embed.description + "\n\n" if embed.description else ""
                ) + f"Показаны первые 20 из {len(records)} сообщений."
        await interaction.followup.send(embed=embed, ephemeral=True)

    @reaction.command(
        name="clear",
        description="Удалить конфигурацию Reaction Roles для сообщения",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def remove_reaction_role_message(
        self, interaction: discord.Interaction, message_id: str
    ) -> None:
        try:
            numeric_id = int(message_id)
        except ValueError:
            await send_embed(
                interaction,
                self.bot,
                "message_id должен быть числом.",
            )
            return
        async with get_session() as session:
            record = (
                await session.exec(
                    select(ReactionRoleMessage).where(
                        ReactionRoleMessage.guild_id == interaction.guild_id,
                        ReactionRoleMessage.message_id == numeric_id,
                    )
                )
            ).first()
            if record is None:
                await send_embed(
                    interaction,
                    self.bot,
                    "Конфигурация не найдена.",
                )
                return
            await session.delete(record)
            await session.commit()
        await send_embed(
            interaction,
            self.bot,
            "✅ Конфигурация удалена. Само сообщение в Discord не удалялось.",
        )

    @roles.command(name="give", description="Выдать роль участнику вручную")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_roles=True)
    @app_commands.checks.has_permissions(manage_roles=True)
    async def give_role(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        role: discord.Role,
    ) -> None:
        if (
            interaction.guild is None
            or member.guild.id != interaction.guild.id
            or role.guild.id != interaction.guild.id
        ):
            await send_embed(
                interaction,
                self.bot,
                "Укажите участника и роль этого сервера.",
            )
            return
        guild = interaction.guild
        bot_member = guild.me if guild else None
        actor = interaction.user if isinstance(interaction.user, discord.Member) else None
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            await send_embed(
                interaction,
                self.bot,
                "❌ Боту нужно право Manage Roles.",
            )
            return
        if role.is_default() or role.managed or role >= bot_member.top_role:
            await send_embed(
                interaction,
                self.bot,
                "❌ Бот не может управлять этой ролью из-за её типа или иерархии.",
            )
            return
        if (
            actor is not None
            and guild is not None
            and actor.id != guild.owner_id
            and role >= actor.top_role
        ):
            await send_embed(
                interaction,
                self.bot,
                "❌ Вы не можете выдавать роль, которая выше или равна вашей.",
            )
            return
        if member.id == (self.bot.user.id if self.bot.user else None):
            await send_embed(
                interaction,
                self.bot,
                "❌ Нельзя назначить роль самому боту.",
            )
            return
        try:
            await member.add_roles(role, reason=f"Выдано {interaction.user}")
        except discord.Forbidden:
            await send_embed(
                interaction,
                self.bot,
                "❌ Недостаточно прав.",
            )
            return
        except discord.HTTPException:
            log.exception("Could not assign role %s to member %s", role.id, member.id)
            await send_embed(
                interaction,
                self.bot,
                "❌ Discord не принял изменение роли.",
            )
            return
        await send_embed(
            interaction,
            self.bot,
            f"✅ Роль {role.mention} выдана {member.mention}.",
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RolesCommandsCog(bot))

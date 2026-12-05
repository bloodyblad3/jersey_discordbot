from __future__ import annotations

import json
import logging

import discord
from discord import app_commands
from discord.ext import commands
from sqlmodel import select

from jersey.cogs.community import GameRoleView, _role_options
from jersey.database import get_session
from jersey.models import GameRolePanel, GuildJoinRole
from jersey.utils.embeds import create_embed, send_embed

log = logging.getLogger(__name__)


def _panel_creation_message(jump_url: str, message_id: int, next_step: str) -> str:
    return f"Панель создана: {jump_url}\nMessage ID: `{message_id}`\nСледующий шаг: {next_step}."


class RolesCommandsCog(commands.Cog):
    roles = app_commands.Group(name="roles", description="Панели и управление ролями")
    create = app_commands.Group(name="create", description="Создать сообщение или Embed")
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

    @create.command(name="embed", description="Создать и опубликовать Embed-сообщение")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        channel="Канал, в котором нужно опубликовать Embed",
        title="Короткий заголовок сообщения",
        description="Текст сообщения; поддерживается обычный текст Discord",
    )
    async def create_role_panel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        title: str,
        description: str,
    ) -> None:
        guild = interaction.guild
        if guild is None or channel.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выберите текстовый канал этого сервера.")
            return
        title, description = title.strip(), description.strip()
        if not title or len(title) > 256 or len(description) > 4000:
            await send_embed(interaction, self.bot, "Заголовок: 1–256 символов, описание: до 4000.")
            return
        await interaction.response.defer(ephemeral=True)
        embed = create_embed(title=title, description=description, guild=guild, bot=self.bot)
        message = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        try:
            async with get_session() as session:
                session.add(
                    GameRolePanel(
                        guild_id=guild.id,
                        channel_id=channel.id,
                        message_id=message.id,
                        roles_json="[]",
                    )
                )
                await session.commit()
        except Exception:
            await message.delete()
            raise
        await send_embed(
            interaction,
            self.bot,
            f"✅ Embed опубликован: {message.jump_url}\nMessage ID: `{message.id}`",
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
                "Сообщение не найдено. Сначала создайте Embed через /create embed.",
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

    @roles.command(name="give", description="Выдать роль участнику вручную")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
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

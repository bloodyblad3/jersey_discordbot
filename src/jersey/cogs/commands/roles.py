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
from jersey.permissions import can_manage_roles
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

    @create.command(name="embed", description="Создать и опубликовать настраиваемый Embed")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(can_manage_roles)
    @app_commands.describe(
        channel="Канал публикации",
        title="Заголовок (до 256 символов)",
        description="Описание (до 4096 символов)",
        url="Ссылка заголовка",
        color="HEX-цвет, например #5865F2",
        author="Подпись автора",
        author_url="Ссылка автора",
        author_icon_url="Иконка автора",
        footer="Текст нижней подписи",
        footer_icon_url="Иконка нижней подписи",
        image_url="URL основного изображения",
        thumbnail_url="URL миниатюры",
        fields_json="JSON-массив полей Embed",
        content="Текст вне Embed (до 2000 символов)",
        timestamp="Добавить текущую временную отметку",
    )
    async def create_embed_message(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        title: str,
        description: str,
        url: str = "",
        color: str = "#5865F2",
        author: str = "",
        author_url: str = "",
        author_icon_url: str = "",
        footer: str = "",
        footer_icon_url: str = "",
        image_url: str = "",
        thumbnail_url: str = "",
        fields_json: str = "",
        content: str = "",
        timestamp: bool = False,
    ) -> None:
        guild = interaction.guild
        if guild is None or channel.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выберите текстовый канал этого сервера.")
            return
        title, description, content = title.strip(), description.strip(), content.strip()
        if not title or len(title) > 256 or len(description) > 4096 or len(content) > 2000:
            await send_embed(
                interaction,
                self.bot,
                "Заголовок: 1–256, описание: до 4096, текст: до 2000 символов.",
            )
            return
        hex_color = color.strip().removeprefix("#")
        if len(hex_color) not in {3, 6} or any(
            c not in "0123456789abcdefABCDEF" for c in hex_color
        ):
            await send_embed(interaction, self.bot, "Цвет должен быть HEX, например #5865F2.")
            return
        if len(hex_color) == 3:
            hex_color = "".join(c * 2 for c in hex_color)
        embed = discord.Embed(
            title=title,
            description=description,
            url=url.strip() or None,
            color=discord.Color(int(hex_color, 16)),
            timestamp=discord.utils.utcnow() if timestamp else None,
        )
        if author.strip():
            embed.set_author(
                name=author.strip()[:256],
                url=author_url.strip() or None,
                icon_url=author_icon_url.strip() or None,
            )
        if footer.strip():
            embed.set_footer(
                text=footer.strip()[:2048],
                icon_url=footer_icon_url.strip() or None,
            )
        if image_url.strip():
            embed.set_image(url=image_url.strip())
        if thumbnail_url.strip():
            embed.set_thumbnail(url=thumbnail_url.strip())
        if fields_json.strip():
            try:
                fields = json.loads(fields_json)
            except json.JSONDecodeError:
                await send_embed(
                    interaction, self.bot, "Поля должны быть корректным JSON-массивом."
                )
                return
            if not isinstance(fields, list) or not 1 <= len(fields) <= 25:
                await send_embed(interaction, self.bot, "Можно добавить от 1 до 25 полей.")
                return
            for field in fields:
                if not isinstance(field, dict):
                    await send_embed(interaction, self.bot, "Каждое поле должно быть объектом.")
                    return
                name, value, inline = (
                    field.get("name"),
                    field.get("value"),
                    field.get("inline", False),
                )
                if (
                    not isinstance(name, str)
                    or not isinstance(value, str)
                    or not name.strip()
                    or not value.strip()
                    or len(name) > 256
                    or len(value) > 1024
                    or not isinstance(inline, bool)
                ):
                    await send_embed(
                        interaction,
                        self.bot,
                        "Имя поля: 1–256, значение: 1–1024 символа; inline — true/false.",
                    )
                    return
                embed.add_field(name=name, value=value, inline=inline)
        if len(embed) > 6000:
            await send_embed(
                interaction,
                self.bot,
                "Суммарный текст Embed не должен превышать 6000 символов.",
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await channel.send(
                content=content or None,
                embed=embed,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.Forbidden:
            await send_embed(
                interaction,
                self.bot,
                "У бота нет прав публиковать Embed в этом канале.",
            )
            return
        except discord.HTTPException:
            log.exception("Could not publish custom embed to channel %s", channel.id)
            await send_embed(
                interaction, self.bot, "Discord не принял Embed. Проверь ссылки и лимиты."
            )
            return
        await send_embed(interaction, self.bot, f"✅ Embed опубликован: {message.jump_url}")

    @create.command(name="image", description="Опубликовать изображение от лица бота без Embed")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(can_manage_roles)
    @app_commands.describe(
        channel="Канал публикации", image="Файл изображения", content="Подпись до 2000 символов"
    )
    async def create_image(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        image: discord.Attachment,
        content: str = "",
    ) -> None:
        guild = interaction.guild
        if guild is None or channel.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выберите текстовый канал этого сервера.")
            return
        if not image.content_type or not image.content_type.startswith("image/"):
            await send_embed(interaction, self.bot, "Прикрепи файл изображения.")
            return
        if len(content) > 2000:
            await send_embed(interaction, self.bot, "Подпись не должна превышать 2000 символов.")
            return
        permissions = channel.permissions_for(guild.me) if guild.me else None
        if permissions is None or not (
            permissions.view_channel and permissions.send_messages and permissions.attach_files
        ):
            await send_embed(
                interaction, self.bot, "Боту нужны права просмотра, отправки и прикрепления файлов."
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await channel.send(
                content=content.strip() or None,
                file=await image.to_file(),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.Forbidden:
            await send_embed(interaction, self.bot, "Discord запретил отправку изображения.")
            return
        except discord.HTTPException:
            log.exception("Could not publish image to channel %s", channel.id)
            await send_embed(
                interaction, self.bot, "Не удалось отправить изображение через Discord API."
            )
            return
        await send_embed(interaction, self.bot, f"✅ Изображение опубликовано: {message.jump_url}")

    @create.command(name="edit", description="Изменить Embed бота, сохранив остальные настройки")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(can_manage_roles)
    @app_commands.describe(
        channel="Канал с сообщением",
        message_id="ID опубликованного сообщения бота",
        title="Новый заголовок; пустая строка удалит его",
        description="Новое описание; пустая строка удалит его",
        url="Новая ссылка заголовка",
        color="Новый HEX-цвет",
        author="Новое имя автора; пустая строка удалит автора",
        author_url="Новая ссылка автора",
        author_icon_url="Новая иконка автора",
        footer="Новый футер; пустая строка удалит футер",
        footer_icon_url="Новая иконка футера",
        image_url="Новый URL изображения; пустая строка удалит изображение",
        thumbnail_url="Новый URL миниатюры; пустая строка удалит миниатюру",
        fields_json="Новый JSON-массив полей, заменяющий текущие",
        timestamp="Добавить или убрать временную отметку",
    )
    async def edit_embed(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        message_id: str,
        title: str | None = None,
        description: str | None = None,
        url: str | None = None,
        color: str | None = None,
        author: str | None = None,
        author_url: str | None = None,
        author_icon_url: str | None = None,
        footer: str | None = None,
        footer_icon_url: str | None = None,
        image_url: str | None = None,
        thumbnail_url: str | None = None,
        fields_json: str | None = None,
        timestamp: bool | None = None,
    ) -> None:
        guild = interaction.guild
        if guild is None or channel.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выберите текстовый канал этого сервера.")
            return
        try:
            numeric_message_id = int(message_id)
        except ValueError:
            await send_embed(interaction, self.bot, "Укажи корректный ID сообщения.")
            return
        if numeric_message_id <= 0:
            await send_embed(interaction, self.bot, "Укажи корректный ID сообщения.")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await channel.fetch_message(numeric_message_id)
        except discord.NotFound:
            await send_embed(interaction, self.bot, "Сообщение не найдено или уже удалено.")
            return
        except discord.Forbidden:
            await send_embed(interaction, self.bot, "У бота нет доступа к этому сообщению.")
            return
        except discord.HTTPException:
            log.exception("Could not fetch message %s for embed editing", numeric_message_id)
            await send_embed(interaction, self.bot, "Discord API не позволил получить сообщение.")
            return
        if self.bot.user is None or message.author.id != self.bot.user.id:
            await send_embed(
                interaction,
                self.bot,
                "Изменять можно только сообщения, опубликованные этим ботом.",
            )
            return
        if len(message.embeds) != 1:
            await send_embed(
                interaction,
                self.bot,
                "В сообщении должен находиться ровно один Embed.",
            )
            return
        embed = message.embeds[0].copy()
        if title is not None:
            embed.title = title.strip()[:256] or None
        if description is not None:
            embed.description = description.strip()[:4096] or None
        if url is not None:
            embed.url = url.strip() or None
        if color is not None:
            normalized = color.strip().removeprefix("#")
            if normalized and (
                len(normalized) not in {3, 6}
                or any(char not in "0123456789abcdefABCDEF" for char in normalized)
            ):
                await send_embed(interaction, self.bot, "Цвет должен быть HEX, например #5865F2.")
                return
            if len(normalized) == 3:
                normalized = "".join(char * 2 for char in normalized)
            embed.color = discord.Color(int(normalized, 16)) if normalized else None
        if author is not None or author_url is not None or author_icon_url is not None:
            old_author = embed.author
            author_name = author.strip() if author is not None else getattr(old_author, "name", "")
            if author_name:
                embed.set_author(
                    name=author_name[:256],
                    url=(
                        author_url.strip() or None
                        if author_url is not None
                        else getattr(old_author, "url", None)
                    ),
                    icon_url=(
                        author_icon_url.strip() or None
                        if author_icon_url is not None
                        else getattr(old_author, "icon_url", None)
                    ),
                )
            else:
                embed.remove_author()
        if footer is not None or footer_icon_url is not None:
            old_footer = embed.footer
            footer_text = footer.strip() if footer is not None else getattr(old_footer, "text", "")
            if footer_text:
                embed.set_footer(
                    text=footer_text[:2048],
                    icon_url=(
                        footer_icon_url.strip() or None
                        if footer_icon_url is not None
                        else getattr(old_footer, "icon_url", None)
                    ),
                )
            else:
                embed.remove_footer()
        if image_url is not None:
            if image_url.strip():
                embed.set_image(url=image_url.strip())
            else:
                embed.set_image(url=None)
        if thumbnail_url is not None:
            if thumbnail_url.strip():
                embed.set_thumbnail(url=thumbnail_url.strip())
            else:
                embed.set_thumbnail(url=None)
        if fields_json is not None:
            try:
                fields = json.loads(fields_json) if fields_json.strip() else []
            except json.JSONDecodeError:
                await send_embed(
                    interaction, self.bot, "Поля должны быть корректным JSON-массивом."
                )
                return
            if not isinstance(fields, list) or len(fields) > 25:
                await send_embed(interaction, self.bot, "Можно указать не более 25 полей.")
                return
            embed.clear_fields()
            for field in fields:
                if not isinstance(field, dict):
                    await send_embed(interaction, self.bot, "Каждое поле должно быть объектом.")
                    return
                name, value, inline = (
                    field.get("name"),
                    field.get("value"),
                    field.get("inline", False),
                )
                if (
                    not isinstance(name, str)
                    or not isinstance(value, str)
                    or not name.strip()
                    or not value.strip()
                    or len(name) > 256
                    or len(value) > 1024
                    or not isinstance(inline, bool)
                ):
                    await send_embed(interaction, self.bot, "Проверь длину и формат полей Embed.")
                    return
                embed.add_field(name=name, value=value, inline=inline)
        if timestamp is not None:
            embed.timestamp = discord.utils.utcnow() if timestamp else None
        if len(embed) > 6000:
            await send_embed(
                interaction,
                self.bot,
                "Суммарный текст Embed не должен превышать 6000 символов.",
            )
            return
        try:
            await message.edit(embed=embed)
        except discord.Forbidden:
            await send_embed(interaction, self.bot, "Discord запретил изменение этого сообщения.")
            return
        except discord.HTTPException:
            log.exception("Could not edit embed message %s", numeric_message_id)
            await send_embed(interaction, self.bot, "Не удалось изменить Embed через Discord API.")
            return
        await send_embed(interaction, self.bot, f"✅ Embed обновлён: {message.jump_url}")

    @game.command(name="panel", description="Создать постоянную панель выбора игровых ролей")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(can_manage_roles)
    async def create_game_role_panel(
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
        if not title.strip() or len(title) > 256 or len(description) > 4096:
            await send_embed(interaction, self.bot, "Заголовок: 1–256 символов, описание: до 4096.")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        embed = create_embed(
            title=title.strip(), description=description.strip(), guild=guild, bot=self.bot
        )
        try:
            message = await channel.send(
                embed=embed, allowed_mentions=discord.AllowedMentions.none()
            )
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
            log.exception("Could not create persistent game-role panel")
            await send_embed(
                interaction, self.bot, "Не удалось создать панель ролей. Проверь права и БД."
            )
            return
        await send_embed(interaction, self.bot, f"Панель ролей создана: {message.jump_url}")

    @game.command(
        name="add",
        description="Добавить игру и роль в панель",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(can_manage_roles)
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
    @app_commands.check(can_manage_roles)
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

    async def give_role(
        self, interaction: discord.Interaction, member: discord.Member, role: discord.Role
    ) -> None:
        await self.give_roles(interaction, member, [role])

    async def give_roles(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        roles: list[discord.Role],
    ) -> None:
        guild = interaction.guild
        if guild is None or member.guild.id != guild.id or not roles:
            await send_embed(
                interaction, self.bot, "Укажите участника и хотя бы одну роль этого сервера."
            )
            return
        if any(role.guild.id != guild.id for role in roles) or len(
            {role.id for role in roles}
        ) != len(roles):
            await send_embed(
                interaction, self.bot, "Роли должны принадлежать этому серверу и не повторяться."
            )
            return
        bot_member = guild.me
        actor = interaction.user if isinstance(interaction.user, discord.Member) else None
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            await send_embed(interaction, self.bot, "❌ Боту нужно право Manage Roles.")
            return
        if member.id == (self.bot.user.id if self.bot.user else None):
            await send_embed(interaction, self.bot, "❌ Нельзя назначить роль самому боту.")
            return
        granted: list[str] = []
        unchanged: list[str] = []
        failed: list[str] = []
        for role in roles:
            if role.is_default() or role.managed or role >= bot_member.top_role:
                failed.append(f"{role.mention} — выше роли бота или недоступна")
                continue
            if actor is not None and actor.id != guild.owner_id and role >= actor.top_role:
                failed.append(f"{role.mention} — выше вашей роли")
                continue
            if role in member.roles:
                unchanged.append(role.mention)
                continue
            try:
                await member.add_roles(role, reason=f"Выдано {interaction.user}")
                granted.append(role.mention)
            except discord.Forbidden:
                failed.append(f"{role.mention} — недостаточно прав")
            except discord.HTTPException:
                log.exception("Could not assign role %s to member %s", role.id, member.id)
                failed.append(f"{role.mention} — ошибка Discord API")
        parts: list[str] = []
        if granted:
            parts.append("**Выданы:** " + ", ".join(granted))
        if unchanged:
            parts.append("**Уже были:** " + ", ".join(unchanged))
        if failed:
            parts.append("**Не удалось выдать:** " + "; ".join(failed))
        await send_embed(interaction, self.bot, "\n".join(parts) or "Изменения не выполнены.")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RolesCommandsCog(bot))

from __future__ import annotations

import json
import logging

import discord
from discord import app_commands
from discord.ext import commands
from sqlmodel import select

from jersey.database import get_session
from jersey.models import ReactionRoleMessage, RedditFeed
from jersey.utils.embeds import create_embed

log = logging.getLogger(__name__)


def _clean_subreddit(value: str) -> str:
    value = value.strip()
    for prefix in ("https://www.reddit.com/r/", "https://reddit.com/r/", "r/"):
        if value.startswith(prefix):
            value = value.removeprefix(prefix)
            break
    return value.strip("/")


class SlashCommandsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="setup_reddit", description="Привязать или изменить канал для сабреддита"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def setup_reddit(
        self, interaction: discord.Interaction, subreddit: str, channel: discord.TextChannel
    ) -> None:
        clean_sub = _clean_subreddit(subreddit)
        if not clean_sub or channel.guild.id != interaction.guild_id:
            await interaction.response.send_message(
                "Укажите корректный subreddit и канал этого сервера.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            existing = (
                await session.exec(
                    select(RedditFeed).where(
                        RedditFeed.guild_id == interaction.guild_id,
                        RedditFeed.subreddit == clean_sub,
                    )
                )
            ).first()
            if existing:
                existing.channel_id = channel.id
                session.add(existing)
                message = f"🔄 Канал для r/{clean_sub} успешно изменён на {channel.mention}."
            else:
                session.add(
                    RedditFeed(
                        guild_id=interaction.guild_id,
                        subreddit=clean_sub,
                        channel_id=channel.id,
                    )
                )
                message = f"✅ Новые посты из r/{clean_sub} будут появляться в {channel.mention}."
            await session.commit()
        await interaction.followup.send(message, ephemeral=True)

    @app_commands.command(
        name="list_reddit_feeds", description="Показать все активные Reddit-ленты на сервере"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def list_reddit_feeds(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None:
            return
        async with get_session() as session:
            feeds = (
                await session.exec(
                    select(RedditFeed).where(RedditFeed.guild_id == interaction.guild_id)
                )
            ).all()
        if not feeds:
            await interaction.followup.send(
                "На сервере пока нет активных лент.", ephemeral=True
            )
            return
        embed = create_embed(title="📡 Активные Reddit-ленты", guild=guild)
        embed.set_footer(
            text="Jersey News System",
            icon_url=guild.icon.url if guild.icon else None,
        )
        for feed in feeds:
            channel = guild.get_channel(feed.channel_id)
            channel_mention = channel.mention if channel else "❌ Удалён"
            embed.add_field(
                name=f"r/{feed.subreddit}",
                value=f"Канал: {channel_mention}",
                inline=False,
            )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="remove_reddit", description="Удалить Reddit-ленту с сервера")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def remove_reddit(self, interaction: discord.Interaction, subreddit: str) -> None:
        clean_sub = _clean_subreddit(subreddit)
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            feed = (
                await session.exec(
                    select(RedditFeed).where(
                        RedditFeed.guild_id == interaction.guild_id,
                        RedditFeed.subreddit == clean_sub,
                    )
                )
            ).first()
            if feed is None:
                await interaction.followup.send(
                    f"❌ Лента r/{clean_sub} не найдена.", ephemeral=True
                )
                return
            await session.delete(feed)
            await session.commit()
        await interaction.followup.send(f"🗑️ Лента r/{clean_sub} удалена.", ephemeral=True)

    @app_commands.command(
        name="create_reaction_roles", description="Создать сообщение для выдачи ролей"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def create_reaction_roles(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        title: str,
        description: str = "Реагируйте на сообщение, чтобы получить роль и доступ к каналу.",
        footer: str = "Выберите игры реакциями ниже 👇",
    ) -> None:
        if interaction.guild is None or channel.guild.id != interaction.guild.id:
            await interaction.response.send_message(
                "Выберите канал этого сервера.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        embed = create_embed(title=title, description=description, guild=interaction.guild)
        embed.set_thumbnail(
            url="https://cdn.discordapp.com/attachments/1577141129965473904/1577141487626493962/phoenix_logo.jpg"
        )
        embed.set_footer(
            text=footer,
            icon_url=interaction.guild.icon.url if interaction.guild.icon else None,
        )
        message = await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        try:
            async with get_session() as session:
                session.add(
                    ReactionRoleMessage(
                        guild_id=interaction.guild_id,
                        message_id=message.id,
                        channel_id=channel.id,
                        emoji_role_map="{}",
                    )
                )
                await session.commit()
        except Exception:
            await message.delete()
            raise
        await interaction.followup.send(
            f"✅ Сообщение создано: {message.jump_url}\n**Message ID:** `{message.id}`",
            ephemeral=True,
        )

    @app_commands.command(
        name="add_reaction_role", description="Добавить пару эмодзи→роль к сообщению"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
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
            await interaction.followup.send(
                "❌ `message_id` должен быть числом.", ephemeral=True
            )
            return
        if interaction.guild is None or role.guild.id != interaction.guild.id:
            await interaction.followup.send(
                "Выберите роль этого сервера.", ephemeral=True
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
                await interaction.followup.send(
                    "❌ Сообщение не найдено в базе.", ephemeral=True
                )
                return
            channel = interaction.guild.get_channel(role_message.channel_id)
            if not isinstance(channel, discord.TextChannel):
                await interaction.followup.send(
                    "❌ Канал сообщения не найден.", ephemeral=True
                )
                return
            try:
                message = await channel.fetch_message(numeric_id)
            except discord.NotFound:
                await interaction.followup.send(
                    "❌ Сообщение не найдено в Discord.", ephemeral=True
                )
                return
            emoji_role_map: dict[str, int] = json.loads(role_message.emoji_role_map)
            if emoji in emoji_role_map:
                await interaction.followup.send(
                    f"⚠️ {emoji} уже привязан к роли <@&{emoji_role_map[emoji]}>.",
                    ephemeral=True,
                )
                return
            try:
                await message.add_reaction(emoji)
            except discord.HTTPException:
                log.exception("Could not add reaction %s to message %s", emoji, numeric_id)
                await interaction.followup.send(
                    "❌ Не удалось добавить эту реакцию.", ephemeral=True
                )
                return
            emoji_role_map[emoji] = role.id
            role_message.emoji_role_map = json.dumps(emoji_role_map, ensure_ascii=False)
            session.add(role_message)
            await session.commit()
        await interaction.followup.send(f"✅ Добавлено: {emoji} → {role.mention}", ephemeral=True)

    @app_commands.command(name="list_reaction_roles", description="Показать роли сообщения")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_roles=True)
    async def list_reaction_roles(
        self, interaction: discord.Interaction, message_id: str
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            numeric_id = int(message_id)
        except ValueError:
            await interaction.followup.send(
                "❌ `message_id` должен быть числом.", ephemeral=True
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
            await interaction.followup.send(
                "❌ Сообщение не найдено.", ephemeral=True
            )
            return
        emoji_role_map = json.loads(role_message.emoji_role_map)
        lines = [f"{emoji} → <@&{role_id}>" for emoji, role_id in emoji_role_map.items()]
        embed = create_embed(
            title="Привязанные роли",
            description="\n".join(lines) or "Пусто",
            guild=interaction.guild,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="remove_reaction_role", description="Удалить пару эмодзи→роль")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def remove_reaction_role(
        self, interaction: discord.Interaction, message_id: str, emoji: str
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            numeric_id = int(message_id)
        except ValueError:
            await interaction.followup.send(
                "❌ `message_id` должен быть числом.", ephemeral=True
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
                await interaction.followup.send(
                    "❌ Сообщение не найдено.", ephemeral=True
                )
                return
            emoji_role_map = json.loads(role_message.emoji_role_map)
            if emoji not in emoji_role_map:
                await interaction.followup.send(
                    f"❌ Пары с `{emoji}` нет.", ephemeral=True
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
        await interaction.followup.send(
            f"✅ Удалена пара {emoji} (роль <@&{role_id}>)",
            ephemeral=True,
        )

    @app_commands.command(
        name="create_private_channel",
        description="Создать канал, видимый только одной роли",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def create_private_channel(
        self,
        interaction: discord.Interaction,
        name: str,
        role: discord.Role,
        topic: str = "",
    ) -> None:
        guild = interaction.guild
        if guild is None or role.guild.id != guild.id:
            await interaction.response.send_message(
                "Выберите роль этого сервера.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        bot_member = guild.me
        if bot_member is None:
            await interaction.followup.send(
                "Не удалось определить участника-бота.", ephemeral=True
            )
            return
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            role: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=False,
                add_reactions=True,
                read_message_history=True,
            ),
            bot_member: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                manage_channels=True,
                manage_messages=True,
            ),
        }
        try:
            channel = await guild.create_text_channel(
                name=name,
                topic=topic or None,
                overwrites=overwrites,
                reason=f"Создано {interaction.user} для {role.name}",
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "❌ У бота нет права `Manage Channels`.", ephemeral=True
            )
            return
        await interaction.followup.send(
            f"✅ Канал {channel.mention} создан. Виден только роли {role.mention}.",
            ephemeral=True,
        )

    @app_commands.command(name="give_role", description="Выдать роль участнику вручную")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_roles=True)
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
            await interaction.response.send_message(
                "Укажите участника и роль этого сервера.", ephemeral=True
            )
            return
        try:
            await member.add_roles(role, reason=f"Выдано {interaction.user}")
        except discord.Forbidden:
            await interaction.response.send_message("❌ Недостаточно прав.", ephemeral=True)
            return
        except discord.HTTPException:
            log.exception("Could not assign role %s to member %s", role.id, member.id)
            await interaction.response.send_message(
                "❌ Discord не принял изменение роли.", ephemeral=True
            )
            return
        await interaction.response.send_message(
            f"✅ Роль {role.mention} выдана {member.mention}.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SlashCommandsCog(bot))

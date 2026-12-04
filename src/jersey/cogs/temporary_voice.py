from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands, tasks
from sqlmodel import select

from jersey.database import get_session
from jersey.models import GuildVoiceConfig, TemporaryVoiceRoom
from jersey.utils.embeds import send_embed

log = logging.getLogger(__name__)


class TemporaryVoiceCog(commands.Cog):
    voice = app_commands.Group(name="voice", description="Настроить временную голосовую комнату")

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.cleanup_rooms.start()

    async def cog_unload(self) -> None:
        self.cleanup_rooms.cancel()

    @voice.command(name="setup", description="Настроить lobby для создания временных комнат")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def setup_voice(
        self,
        interaction: discord.Interaction,
        lobby: discord.VoiceChannel,
        category: discord.CategoryChannel,
        default_limit: app_commands.Range[int, 0, 99] = 0,
    ) -> None:
        guild = interaction.guild
        if guild is None or lobby.guild.id != guild.id or category.guild.id != guild.id:
            await send_embed(interaction, self.bot, "Выбери lobby и категорию этого сервера.")
            return
        bot_member = guild.me
        if (
            bot_member is None
            or not bot_member.guild_permissions.manage_channels
            or not bot_member.guild_permissions.move_members
        ):
            await send_embed(
                interaction,
                self.bot,
                "Боту нужны разрешения Manage Channels и Move Members.",
            )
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
                    lobby_channel_id=lobby.id,
                    category_id=category.id,
                    default_user_limit=default_limit,
                )
            else:
                config.lobby_channel_id = lobby.id
                config.category_id = category.id
                config.default_user_limit = default_limit
            session.add(config)
            await session.commit()
        await send_embed(
            interaction,
            self.bot,
            f"✅ Создание временных комнат включено. Заходи в {lobby.mention}, "
            "и Jersey создаст отдельный приватный канал.",
        )

    @voice.command(name="disable", description="Отключить создание новых временных комнат")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def disable_voice(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        async with get_session() as session:
            config = (
                await session.exec(
                    select(GuildVoiceConfig).where(GuildVoiceConfig.guild_id == guild.id)
                )
            ).first()
            if config is not None:
                await session.delete(config)
                await session.commit()
        await send_embed(
            interaction,
            self.bot,
            "Создание новых временных комнат отключено. Уже созданные комнаты продолжат работать.",
        )

    async def _owned_room(
        self,
        interaction: discord.Interaction,
    ) -> tuple[discord.VoiceChannel, TemporaryVoiceRoom] | None:
        guild = interaction.guild
        member = interaction.user
        if guild is None or not isinstance(member, discord.Member) or member.voice is None:
            await send_embed(
                interaction, self.bot, "Сначала зайди в свою временную голосовую комнату."
            )
            return None
        channel = member.voice.channel
        if not isinstance(channel, discord.VoiceChannel):
            await send_embed(
                interaction, self.bot, "Эта команда работает только в обычной голосовой комнате."
            )
            return None
        async with get_session() as session:
            room = (
                await session.exec(
                    select(TemporaryVoiceRoom).where(
                        TemporaryVoiceRoom.channel_id == channel.id,
                        TemporaryVoiceRoom.guild_id == guild.id,
                    )
                )
            ).first()
        if room is None:
            await send_embed(
                interaction, self.bot, "Этот канал не является временной комнатой Jersey."
            )
            return None
        if room.owner_id != member.id:
            await send_embed(
                interaction, self.bot, "Настраивать эту комнату может только её владелец."
            )
            return None
        return channel, room

    @voice.command(name="limit", description="Изменить лимит участников своей комнаты")
    @app_commands.guild_only()
    async def set_limit(
        self,
        interaction: discord.Interaction,
        limit: app_commands.Range[int, 0, 99],
    ) -> None:
        owned = await self._owned_room(interaction)
        if owned is None:
            return
        channel, _ = owned
        await channel.edit(user_limit=limit, reason="Temporary voice room owner changed user limit")
        text = "без лимита" if limit == 0 else str(limit)
        await send_embed(interaction, self.bot, f"✅ Лимит участников: **{text}**.")

    @voice.command(name="rename", description="Переименовать свою временную комнату")
    @app_commands.guild_only()
    async def rename_room(self, interaction: discord.Interaction, name: str) -> None:
        owned = await self._owned_room(interaction)
        if owned is None:
            return
        clean_name = name.strip()
        if not clean_name or len(clean_name) > 100:
            await send_embed(
                interaction, self.bot, "Название должно содержать от 1 до 100 символов."
            )
            return
        channel, _ = owned
        await channel.edit(name=clean_name, reason="Temporary voice room owner renamed channel")
        await send_embed(interaction, self.bot, f"✅ Комната переименована в **{clean_name}**.")

    @voice.command(name="lock", description="Закрыть комнату для остальных участников")
    @app_commands.guild_only()
    async def lock_room(self, interaction: discord.Interaction) -> None:
        owned = await self._owned_room(interaction)
        if owned is None:
            return
        channel, _ = owned
        overwrite = channel.overwrites_for(channel.guild.default_role)
        overwrite.view_channel = False
        overwrite.connect = False
        await channel.set_permissions(
            channel.guild.default_role,
            overwrite=overwrite,
            reason="Temporary voice room owner locked channel",
        )
        await send_embed(
            interaction, self.bot, "🔒 Комната закрыта. Разрешённые участники сохраняют доступ."
        )

    @voice.command(name="unlock", description="Открыть комнату всем участникам сервера")
    @app_commands.guild_only()
    async def unlock_room(self, interaction: discord.Interaction) -> None:
        owned = await self._owned_room(interaction)
        if owned is None:
            return
        channel, _ = owned
        overwrite = channel.overwrites_for(channel.guild.default_role)
        overwrite.view_channel = True
        overwrite.connect = True
        await channel.set_permissions(
            channel.guild.default_role,
            overwrite=overwrite,
            reason="Temporary voice room owner unlocked channel",
        )
        await send_embed(interaction, self.bot, "🔓 Комната открыта для всех участников сервера.")

    @voice.command(name="allow", description="Разрешить участнику вход в свою комнату")
    @app_commands.guild_only()
    async def allow_member(self, interaction: discord.Interaction, member: discord.Member) -> None:
        owned = await self._owned_room(interaction)
        if owned is None:
            return
        channel, room = owned
        if member.id == room.owner_id:
            await send_embed(interaction, self.bot, "Ты уже владелец этой комнаты.")
            return
        overwrite = channel.overwrites_for(member)
        overwrite.view_channel = True
        overwrite.connect = True
        await channel.set_permissions(
            member,
            overwrite=overwrite,
            reason="Temporary voice room owner allowed member",
        )
        await send_embed(
            interaction,
            self.bot,
            f"✅ {member.mention} теперь может видеть комнату и входить в неё.",
        )

    @voice.command(name="deny", description="Запретить участнику вход в свою комнату")
    @app_commands.guild_only()
    async def deny_member(self, interaction: discord.Interaction, member: discord.Member) -> None:
        owned = await self._owned_room(interaction)
        if owned is None:
            return
        channel, room = owned
        if member.id == room.owner_id:
            await send_embed(interaction, self.bot, "Нельзя закрыть доступ самому себе.")
            return
        overwrite = channel.overwrites_for(member)
        overwrite.view_channel = False
        overwrite.connect = False
        await channel.set_permissions(
            member,
            overwrite=overwrite,
            reason="Temporary voice room owner denied member",
        )
        if (
            member.voice is not None
            and member.voice.channel
            and member.voice.channel.id == channel.id
        ):
            await member.move_to(None, reason="Temporary voice room owner denied access")
        await send_embed(
            interaction,
            self.bot,
            f"🚫 {member.mention} больше не может входить в комнату.",
        )

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if after.channel is not None and (
            before.channel is None or before.channel.id != after.channel.id
        ):
            await self._handle_lobby_join(member, after.channel.id)
        if before.channel is not None and (
            after.channel is None or before.channel.id != after.channel.id
        ):
            if isinstance(before.channel, discord.VoiceChannel):
                await self._handle_room_leave(member, before.channel)

    async def _handle_lobby_join(self, member: discord.Member, channel_id: int) -> None:
        async with get_session() as session:
            config = (
                await session.exec(
                    select(GuildVoiceConfig).where(
                        GuildVoiceConfig.guild_id == member.guild.id,
                        GuildVoiceConfig.lobby_channel_id == channel_id,
                    )
                )
            ).first()
        if config is None:
            return
        guild = member.guild
        category = guild.get_channel(config.category_id)
        bot_member = guild.me
        if not isinstance(category, discord.CategoryChannel):
            log.warning(
                "Temporary voice category %s is missing in guild %s",
                config.category_id,
                guild.id,
            )
            return
        if (
            bot_member is None
            or not bot_member.guild_permissions.manage_channels
            or not bot_member.guild_permissions.move_members
        ):
            log.warning(
                "Bot needs Manage Channels and Move Members to create temporary voice rooms"
            )
            return

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=False,
                connect=False,
            ),
            member: discord.PermissionOverwrite(
                view_channel=True,
                connect=True,
                manage_channels=True,
                move_members=True,
            ),
        }
        name = f"{member.display_name[:75]}'s room"
        channel: discord.VoiceChannel | None = None
        try:
            channel = await guild.create_voice_channel(
                name=name,
                category=category,
                overwrites=overwrites,
                user_limit=config.default_user_limit,
                reason=f"Temporary voice room for {member} ({member.id})",
            )
            async with get_session() as session:
                session.add(
                    TemporaryVoiceRoom(
                        channel_id=channel.id,
                        guild_id=guild.id,
                        owner_id=member.id,
                    )
                )
                await session.commit()
            await member.move_to(channel, reason="Joined temporary voice lobby")
            log.info(
                "Created temporary voice room %s for member %s in guild %s",
                channel.id,
                member.id,
                guild.id,
            )
        except discord.HTTPException:
            log.exception("Could not create or move member into temporary voice room")
            if channel is not None:
                await self._delete_room_record(channel.id)
                try:
                    await channel.delete(reason="Failed to initialize temporary voice room")
                except discord.HTTPException:
                    log.exception("Could not remove incomplete voice room %s", channel.id)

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
        remaining = [
            voice_member for voice_member in channel.members if voice_member.id != member.id
        ]
        if not remaining:
            await self._delete_room(channel)
            return
        if room.owner_id == member.id:
            await self._transfer_owner(channel, room, remaining[0])

    async def _transfer_owner(
        self,
        channel: discord.VoiceChannel,
        room: TemporaryVoiceRoom,
        new_owner: discord.Member,
    ) -> None:
        try:
            old_owner = channel.guild.get_member(room.owner_id)
            if old_owner is not None:
                old_overwrite = channel.overwrites_for(old_owner)
                old_overwrite.manage_channels = False
                old_overwrite.move_members = False
                await channel.set_permissions(old_owner, overwrite=old_overwrite)
            new_overwrite = channel.overwrites_for(new_owner)
            new_overwrite.view_channel = True
            new_overwrite.connect = True
            new_overwrite.manage_channels = True
            new_overwrite.move_members = True
            await channel.set_permissions(new_owner, overwrite=new_overwrite)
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
            log.info("Transferred temporary room %s to member %s", channel.id, new_owner.id)
        except discord.HTTPException:
            log.exception("Could not transfer ownership of temporary room %s", channel.id)

    async def _delete_room_record(self, channel_id: int) -> None:
        async with get_session() as session:
            room = (
                await session.exec(
                    select(TemporaryVoiceRoom).where(TemporaryVoiceRoom.channel_id == channel_id)
                )
            ).first()
            if room is not None:
                await session.delete(room)
                await session.commit()

    async def _delete_room(self, channel: discord.VoiceChannel) -> None:
        try:
            await channel.delete(reason="Temporary voice room is empty")
        except discord.NotFound:
            pass
        except discord.HTTPException:
            log.exception("Could not delete empty temporary voice room %s", channel.id)
            return
        await self._delete_room_record(channel.id)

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
                await self._delete_room_record(room.channel_id)
                continue
            if not channel.members:
                await self._delete_room(channel)
                continue
            if room.owner_id not in {member.id for member in channel.members}:
                await self._transfer_owner(channel, room, channel.members[0])

    @cleanup_rooms.before_loop
    async def before_cleanup_rooms(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TemporaryVoiceCog(bot))

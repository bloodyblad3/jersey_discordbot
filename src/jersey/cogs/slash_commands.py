import json
import nextcord
from nextcord.ext import commands
from sqlmodel import select

from jersey.database import get_session
from jersey.models import ReactionRoleMessage, RedditFeed
from jersey.utils.embeds import create_embed

# 8 - Администратор, 268435456 - Управление ролями
PERM_ADMIN = 8
PERM_MANAGE_ROLES = 268435456

class SlashCommandsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ---------- 1. Reddit-ленты ----------
    @nextcord.slash_command(name="setup_reddit", description="Привязать или изменить канал для сабреддита", default_member_permissions=PERM_ADMIN)
    async def setup_reddit(self, interaction: nextcord.Interaction, subreddit: str, channel: nextcord.TextChannel) -> None:
        await interaction.response.defer(ephemeral=True)
        clean_sub = subreddit.replace("r/", "").replace("https://reddit.com/", "").strip("/")

        async with get_session() as session:
            existing = (await session.exec(select(RedditFeed).where(RedditFeed.guild_id == interaction.guild_id, RedditFeed.subreddit == clean_sub))).first()
            if existing:
                existing.channel_id = channel.id
                session.add(existing)
                msg = f"🔄 Канал для r/{clean_sub} успешно изменён на {channel.mention}."
            else:
                session.add(RedditFeed(guild_id=interaction.guild_id, subreddit=clean_sub, channel_id=channel.id))
                msg = f"✅ Новые посты из r/{clean_sub} будут появляться в {channel.mention}."
            await session.commit()
        await interaction.followup.send(msg, ephemeral=True)

    @nextcord.slash_command(name="list_reddit_feeds", description="Показать все активные Reddit-ленты на сервере", default_member_permissions=PERM_ADMIN)
    async def list_reddit_feeds(self, interaction: nextcord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            feeds = (await session.exec(select(RedditFeed).where(RedditFeed.guild_id == interaction.guild_id))).all()
            if not feeds:
                await interaction.followup.send("На сервере пока нет активных лент.", ephemeral=True)
                return
            embed = create_embed(title="📡 Активные Reddit-ленты", guild=interaction.guild)
            embed.set_footer(text="Jersey News System", icon_url=interaction.guild.icon.url if interaction.guild.icon else None)
            for feed in feeds:
                channel = interaction.guild.get_channel(feed.channel_id)
                channel_mention = channel.mention if channel else "❌ Удалён"
                embed.add_field(name=f"r/{feed.subreddit}", value=f"Канал: {channel_mention}", inline=False)
            await interaction.followup.send(embed=embed, ephemeral=True)

    @nextcord.slash_command(name="remove_reddit", description="Удалить Reddit-ленту с сервера", default_member_permissions=PERM_ADMIN)
    async def remove_reddit(self, interaction: nextcord.Interaction, subreddit: str) -> None:
        await interaction.response.defer(ephemeral=True)
        clean_sub = subreddit.replace("r/", "").strip("/")
        async with get_session() as session:
            feed = (await session.exec(select(RedditFeed).where(RedditFeed.guild_id == interaction.guild_id, RedditFeed.subreddit == clean_sub))).first()
            if not feed:
                await interaction.followup.send(f"❌ Лента r/{clean_sub} не найдена.", ephemeral=True)
                return
            await session.delete(feed)
            await session.commit()
        await interaction.followup.send(f"🗑️ Лента r/{clean_sub} удалена.", ephemeral=True)

    # ---------- 2. Реакции-роли ----------
    @nextcord.slash_command(name="create_reaction_roles", description="Создать сообщение для выдачи ролей", default_member_permissions=PERM_ADMIN)
    async def create_reaction_roles(self, interaction: nextcord.Interaction, channel: nextcord.TextChannel, title: str, description: str = "Реагируйте на сообщение, чтобы получить роль и доступ к каналу.", footer: str = "Выберите игры реакциями ниже 👇") -> None:
        await interaction.response.defer(ephemeral=True)
        embed = create_embed(title=title, description=description, guild=interaction.guild)
        embed.set_thumbnail(url="https://cdn.discordapp.com/attachments/1577141129965473904/1577141487626493962/phoenix_logo.jpg?ex=6b1023b8&is=6b0ed238&hm=b5c9c807af2bfcbf3bb4a0a383ac5960943d59fc0e7e6808bcce84c49d914a89&")
        embed.set_footer(text=footer, icon_url=interaction.guild.icon.url if interaction.guild.icon else None)
        message = await channel.send(embed=embed)
        async with get_session() as session:
            session.add(ReactionRoleMessage(guild_id=interaction.guild_id, message_id=message.id, channel_id=channel.id, emoji_role_map="{}"))
            await session.commit()
        await interaction.followup.send(f"✅ Сообщение создано: {message.jump_url}\n**Message ID:** `{message.id}`", ephemeral=True)

    @nextcord.slash_command(name="add_reaction_role", description="Добавить пару эмодзи→роль к сообщению", default_member_permissions=PERM_ADMIN)
    async def add_reaction_role(self, interaction: nextcord.Interaction, message_id: str, emoji: str, role: nextcord.Role) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            msg_id_int = int(message_id)
        except ValueError:
            await interaction.followup.send("❌ `message_id` должен быть числом.", ephemeral=True)
            return
        async with get_session() as session:
            rr_msg = (await session.exec(select(ReactionRoleMessage).where(ReactionRoleMessage.message_id == msg_id_int))).first()
            if not rr_msg:
                await interaction.followup.send("❌ Сообщение не найдено в базе.", ephemeral=True)
                return
            channel = interaction.guild.get_channel(rr_msg.channel_id)
            if not channel: return
            try:
                message = await channel.fetch_message(msg_id_int)
            except nextcord.NotFound:
                await interaction.followup.send("❌ Сообщение не найдено в Discord.", ephemeral=True)
                return
            emoji_role_map: dict[str, int] = json.loads(rr_msg.emoji_role_map)
            if emoji in emoji_role_map:
                await interaction.followup.send(f"⚠️ {emoji} уже привязан к роли <@&{emoji_role_map[emoji]}>.", ephemeral=True)
                return
            try:
                await message.add_reaction(nextcord.PartialEmoji.from_str(emoji))
            except Exception as exc:
                await interaction.followup.send(f"❌ Не удалось добавить реакцию: {exc}", ephemeral=True)
                return
            emoji_role_map[emoji] = role.id
            rr_msg.emoji_role_map = json.dumps(emoji_role_map, ensure_ascii=False)
            session.add(rr_msg)
            await session.commit()
        await interaction.followup.send(f"✅ Добавлено: {emoji} → {role.mention}", ephemeral=True)

    @nextcord.slash_command(name="list_reaction_roles", description="Показать роли сообщения", default_member_permissions=PERM_MANAGE_ROLES)
    async def list_reaction_roles(self, interaction: nextcord.Interaction, message_id: str) -> None:
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            rr_msg = (await session.exec(select(ReactionRoleMessage).where(ReactionRoleMessage.message_id == int(message_id)))).first()
            if not rr_msg:
                await interaction.followup.send("❌ Сообщение не найдено.", ephemeral=True)
                return
            emoji_role_map = json.loads(rr_msg.emoji_role_map)
            lines = [f"{e} → <@&{rid}>" for e, rid in emoji_role_map.items()]
            embed = create_embed(title="Привязанные роли", description="\n".join(lines) or "Пусто", guild=interaction.guild)
            await interaction.followup.send(embed=embed, ephemeral=True)

    @nextcord.slash_command(name="remove_reaction_role", description="Удалить пару эмодзи→роль", default_member_permissions=PERM_ADMIN)
    async def remove_reaction_role(self, interaction: nextcord.Interaction, message_id: str, emoji: str) -> None:
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            rr_msg = (await session.exec(select(ReactionRoleMessage).where(ReactionRoleMessage.message_id == int(message_id)))).first()
            if not rr_msg: return
            emoji_role_map = json.loads(rr_msg.emoji_role_map)
            if emoji not in emoji_role_map:
                await interaction.followup.send(f"❌ Пары с `{emoji}` нет.", ephemeral=True)
                return
            role_id = emoji_role_map.pop(emoji)
            rr_msg.emoji_role_map = json.dumps(emoji_role_map, ensure_ascii=False)
            session.add(rr_msg)
            await session.commit()
            channel = interaction.guild.get_channel(rr_msg.channel_id)
            if channel:
                try:
                    message = await channel.fetch_message(int(message_id))
                    await message.remove_reaction(nextcord.PartialEmoji.from_str(emoji), interaction.guild.me)
                except Exception: pass
        await interaction.followup.send(f"✅ Удалена пара {emoji} (роль <@&{role_id}>)", ephemeral=True)

    # ---------- 3. Приватные каналы и утилиты ----------
    @nextcord.slash_command(name="create_private_channel", description="Создать канал, видимый только одной роли", default_member_permissions=PERM_ADMIN)
    async def create_private_channel(self, interaction: nextcord.Interaction, name: str, role: nextcord.Role, topic: str = "") -> None:
        await interaction.response.defer(ephemeral=True)
        overwrites = {
            interaction.guild.default_role: nextcord.PermissionOverwrite(view_channel=False),
            role: nextcord.PermissionOverwrite(view_channel=True, send_messages=False, add_reactions=True, read_message_history=True),
            interaction.guild.me: nextcord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, manage_messages=True),
        }
        try:
            channel = await interaction.guild.create_text_channel(name=name, topic=topic, overwrites=overwrites, reason=f"Создано {interaction.user} для {role.name}")
        except nextcord.Forbidden:
            await interaction.followup.send("❌ У бота нет права `Manage Channels`.", ephemeral=True)
            return
        await interaction.followup.send(f"✅ Канал {channel.mention} создан. Виден только роли {role.mention}.", ephemeral=True)

    @nextcord.slash_command(name="give_role", description="Выдать роль участнику вручную", default_member_permissions=PERM_MANAGE_ROLES)
    async def give_role(self, interaction: nextcord.Interaction, member: nextcord.Member, role: nextcord.Role) -> None:
        try:
            await member.add_roles(role, reason=f"Выдано {interaction.user}")
            await interaction.response.send_message(f"✅ Роль {role.mention} выдана {member.mention}.", ephemeral=True)
        except nextcord.Forbidden:
            await interaction.response.send_message("❌ Недостаточно прав.", ephemeral=True)


def setup(bot: commands.Bot) -> None:
    bot.add_cog(SlashCommandsCog(bot))
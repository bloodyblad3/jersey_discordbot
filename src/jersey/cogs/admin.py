from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from jersey.database import get_session
from jersey.models import GuildChannelConfig
from jersey.permissions import is_guild_admin
from jersey.utils.embeds import create_embed, send_embed


class AdminPanelView(discord.ui.View):
    def __init__(self, bot: commands.Bot, owner_id: int, guild_id: int) -> None:
        super().__init__(timeout=300)
        self.bot = bot
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.section = "reminders"

        self.channel_select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Канал напоминаний",
            min_values=1,
            max_values=1,
        )
        self.channel_select.callback = self._channel_selected
        self.add_item(self.channel_select)

        self.section_select = discord.ui.Select(
            placeholder="Раздел настроек",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label="Reminders", value="reminders", emoji="⏰"),
                discord.SelectOption(label="Polls", value="polls", emoji="📊"),
            ],
        )
        self.section_select.callback = self._section_selected
        self.add_item(self.section_select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id or not is_guild_admin(interaction):
            await send_embed(
                interaction,
                self.bot,
                "Управлять панелью может только администратор сервера.",
            )
            return False
        return True

    async def _config(self) -> GuildChannelConfig | None:
        async with get_session() as session:
            return await session.get(GuildChannelConfig, self.guild_id)

    def build_embed(self, config: GuildChannelConfig | None) -> discord.Embed:
        channel_id = None
        if config is not None:
            channel_id = (
                config.reminders_channel_id
                if self.section == "reminders"
                else config.polls_channel_id
            )
        section_name = "Reminders" if self.section == "reminders" else "Polls"
        purpose = (
            "Канал для планировщика и доставки напоминаний в канал."
            if self.section == "reminders"
            else "Канал, в котором участники открывают панель и публикуют голосования."
        )
        current_channel = f"<#{channel_id}>" if channel_id else "не настроен"
        embed = create_embed(
            title=f"⚙️  {section_name}",
            description=f"{purpose}\n\n**Текущий канал:** {current_channel}",
        )
        embed.set_footer(text="Jersey • Systems  ·  Настройки сервера")
        return embed

    async def _section_selected(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values", []) if interaction.data else []
        if values and values[0] in {"reminders", "polls"}:
            self.section = str(values[0])
        self.channel_select.placeholder = (
            "Канал напоминаний" if self.section == "reminders" else "Канал голосований"
        )
        await interaction.response.edit_message(
            embed=self.build_embed(await self._config()),
            view=self,
        )

    async def _channel_selected(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values", []) if interaction.data else []
        try:
            channel_id = int(values[0]) if values else 0
        except (TypeError, ValueError):
            channel_id = 0

        guild = interaction.guild
        channel = guild.get_channel(channel_id) if guild is not None else None
        if not isinstance(channel, discord.TextChannel):
            await send_embed(
                interaction,
                self.bot,
                "Выбери обычный текстовый канал этого сервера.",
            )
            return

        bot_member = guild.me if guild is not None else None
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

    @discord.ui.button(label="Сбросить канал", style=discord.ButtonStyle.danger, row=2)
    async def clear_channel(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        async with get_session() as session:
            config = await session.get(GuildChannelConfig, self.guild_id)
            if config is not None:
                if self.section == "reminders":
                    config.reminders_channel_id = None
                else:
                    config.polls_channel_id = None
                session.add(config)
                await session.commit()

        await interaction.response.edit_message(
            embed=self.build_embed(config),
            view=self,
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

        view = AdminPanelView(
            self.bot,
            interaction.user.id,
            interaction.guild_id or 0,
        )
        config = await view._config()
        await interaction.response.send_message(
            embed=view.build_embed(config),
            view=view,
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))

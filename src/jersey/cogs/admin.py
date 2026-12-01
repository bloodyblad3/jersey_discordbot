import os
import sys
import platform
import nextcord
from loguru import logger
from nextcord.ext import commands
from jersey.utils.embeds import create_embed

class AdminCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @nextcord.slash_command(name="status", description="Показать статус бота и системы (только владелец)")
    async def status(self, interaction: nextcord.Interaction) -> None:
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Отказано.", ephemeral=True)
            return
            
        await interaction.response.defer(ephemeral=True)
        
        latency = round(self.bot.latency * 1000, 2)
        guilds = len(self.bot.guilds)
        users = sum(g.member_count for g in self.bot.guilds if g.member_count)
        
        embed = create_embed(
            title="📊 Статус Jersey",
            description="Системная информация и статистика бота.",
            guild=interaction.guild
        )
        embed.add_field(name="Задержка (Ping)", value=f"`{latency} ms`", inline=True)
        embed.add_field(name="Серверов", value=f"`{guilds}`", inline=True)
        embed.add_field(name="Пользователей", value=f"`{users}`", inline=True)
        embed.add_field(name="Python", value=f"`{platform.python_version()}`", inline=True)
        embed.add_field(name="ОС", value=f"`{platform.system()} {platform.release()}`", inline=False)
        
        await interaction.followup.send(embed=embed, ephemeral=True)

    @nextcord.slash_command(name="shutdown", description="Выключить бота (только владелец)")
    async def shutdown(self, interaction: nextcord.Interaction) -> None:
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Отказано.", ephemeral=True)
            return
            
        embed = create_embed("🔴 Завершение работы", "Бот выключается. Процесс завершится.", interaction.guild)
        await interaction.response.send_message(embed=embed, ephemeral=True)
        
        logger.warning("Завершение работы по команде владельца.")
        await self.bot.close()
        sys.exit(0)

    @nextcord.slash_command(name="restart", description="Перезапустить процесс бота (только владелец)")
    async def restart(self, interaction: nextcord.Interaction) -> None:
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Отказано.", ephemeral=True)
            return

        embed = create_embed("🔄 Перезапуск", "Бот перезагружается...", interaction.guild)
        await interaction.response.send_message(embed=embed, ephemeral=True)
        
        logger.warning("Перезапуск по команде владельца.")
        await self.bot.close()
        os.execv(sys.executable, [sys.executable] + sys.argv)

def setup(bot: commands.Bot) -> None:
    bot.add_cog(AdminCog(bot))
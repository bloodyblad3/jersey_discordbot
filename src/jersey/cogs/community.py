from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping

import discord
from discord.ext import commands
from sqlmodel import select

from jersey.database import get_session
from jersey.models import GameRolePanel, GuildJoinRole
from jersey.utils.embeds import send_embed
from jersey.utils.json_data import load_json_list

log = logging.getLogger(__name__)
_MEMBER_ROLE_LOCKS: dict[tuple[int, int], asyncio.Lock] = {}


def _member_role_lock(guild_id: int, member_id: int) -> asyncio.Lock:
    """Serialize role toggles for one member so overlapping clicks use fresh role state."""
    key = (guild_id, member_id)
    return _MEMBER_ROLE_LOCKS.setdefault(key, asyncio.Lock())


def _selected_role_id(interaction_data: Mapping[str, object] | None) -> int | None:
    """Read a select value from this interaction, not the shared persistent View item."""
    raw_values = interaction_data.get("values") if interaction_data else None
    if not isinstance(raw_values, list) or not raw_values:
        return None
    try:
        return int(raw_values[0])
    except (TypeError, ValueError):
        return None


def _panel_creation_message(jump_url: str, message_id: int, next_step: str) -> str:
    return f"Панель создана: {jump_url}\nMessage ID: `{message_id}`\nСледующий шаг: {next_step}."


def _role_options(raw: str) -> list[dict[str, str | int]]:
    value = load_json_list(raw)
    return [
        item
        for item in value
        if isinstance(item, dict)
        and type(item.get("id")) is int
        and item["id"] > 0
        and isinstance(item.get("label"), str)
        and bool(item["label"].strip())
        and len(item["label"]) <= 100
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

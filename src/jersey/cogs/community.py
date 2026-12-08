from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping

import discord
from discord.ext import commands
from sqlmodel import select

from jersey.database import get_session
from jersey.models import GameRolePanel, GuildJoinRole
from jersey.utils.embeds import create_embed, send_embed
from jersey.utils.json_data import load_json_list

log = logging.getLogger(__name__)
_MEMBER_ROLE_LOCKS: dict[tuple[int, int], asyncio.Lock] = {}


def _member_role_lock(guild_id: int, member_id: int) -> asyncio.Lock:
    """Serialize role changes for one member across overlapping interactions."""
    key = (guild_id, member_id)
    return _MEMBER_ROLE_LOCKS.setdefault(key, asyncio.Lock())


def _selected_role_ids(interaction_data: Mapping[str, object] | None) -> list[int] | None:
    """Read selected values from this interaction, never from a shared persistent View."""
    raw_values = interaction_data.get("values") if interaction_data else None
    if not isinstance(raw_values, list) or not all(isinstance(item, str) for item in raw_values):
        return None
    try:
        return [int(value) for value in raw_values]
    except ValueError:
        return None


def _selected_role_id(interaction_data: Mapping[str, object] | None) -> int | None:
    """Backward-compatible single-value parser for older integrations and tests."""
    values = _selected_role_ids(interaction_data)
    return values[0] if values else None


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


def _role_toggle_should_add(role_id: int, current_role_ids: set[int]) -> bool:
    """Return whether selecting a role should grant it rather than remove it."""
    return role_id not in current_role_ids


def _safe_self_assignable(role: discord.Role, bot_member: discord.Member) -> bool:
    """Reject managed, privileged, and hierarchy-protected roles."""
    permissions = role.permissions
    privileged = (
        permissions.administrator
        or permissions.manage_guild
        or permissions.manage_roles
        or permissions.manage_channels
        or permissions.manage_webhooks
        or permissions.manage_messages
        or permissions.kick_members
        or permissions.ban_members
        or permissions.moderate_members
        or permissions.manage_nicknames
        or permissions.manage_events
        or permissions.manage_threads
        or permissions.manage_expressions
        or permissions.view_audit_log
        or permissions.mention_everyone
    )
    return (
        not role.is_default() and not role.managed and role < bot_member.top_role and not privileged
    )


class GameRoleSelect(discord.ui.Select):
    """One interaction toggles only the roles selected in that interaction."""

    def __init__(self, bot: commands.Bot, roles: list[dict[str, str | int]]) -> None:
        self.bot = bot
        self.roles = roles
        self.role_map = {int(item["id"]): str(item["label"]) for item in roles}
        options = [
            discord.SelectOption(label=str(item["label"])[:100], value=str(item["id"]))
            for item in roles
        ]
        super().__init__(
            placeholder="Выбери одну или несколько ролей",
            min_values=1,
            max_values=len(options),
            options=options,
            custom_id="jersey:game_roles",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            await send_embed(interaction, self.bot, "Это меню работает только на сервере.")
            return
        values = _selected_role_ids(interaction.data)
        if not values or len(values) != len(set(values)) or not set(values).issubset(self.role_map):
            await send_embed(interaction, self.bot, "Не удалось проверить выбранные роли.")
            return

        # A new view with no default selections resets the public dropdown after
        # each batch. Roles not selected in this interaction are never touched.
        await interaction.response.defer()
        granted: list[str] = []
        removed: list[str] = []
        failed: list[str] = []

        async with _member_role_lock(guild.id, interaction.user.id):
            try:
                member = await guild.fetch_member(interaction.user.id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                log.exception("Could not fetch member %s for role panel", interaction.user.id)
                await interaction.edit_original_response(view=GameRoleView(self.bot, self.roles))
                await interaction.followup.send(
                    embed=create_embed(
                        title="❌  Не удалось обновить роли",
                        description="Не удалось получить актуальное состояние участника. Повтори попытку.",
                    ),
                    ephemeral=True,
                )
                return

            bot_member = guild.me
            if bot_member is None or not bot_member.guild_permissions.manage_roles:
                await interaction.edit_original_response(view=GameRoleView(self.bot, self.roles))
                await interaction.followup.send(
                    embed=create_embed(
                        title="❌  Недостаточно прав",
                        description="Боту необходимо разрешение **Manage Roles**.",
                    ),
                    ephemeral=True,
                )
                return

            current_role_ids = {role.id for role in member.roles}
            for role_id in values:
                label = self.role_map[role_id]
                role = guild.get_role(role_id)
                if role is None or not _safe_self_assignable(role, bot_member):
                    failed.append(f"{label} — роль недоступна или защищена")
                    continue
                try:
                    if not _role_toggle_should_add(role_id, current_role_ids):
                        await member.remove_roles(
                            role, reason="Member toggled Jersey game role off"
                        )
                        current_role_ids.discard(role_id)
                        removed.append(label)
                    else:
                        await member.add_roles(role, reason="Member toggled Jersey game role on")
                        current_role_ids.add(role_id)
                        granted.append(label)
                except discord.Forbidden:
                    failed.append(f"{label} — Discord запретил изменение")
                except discord.HTTPException:
                    log.exception(
                        "Could not toggle role %s for member %s",
                        role_id,
                        interaction.user.id,
                    )
                    failed.append(f"{label} — ошибка Discord API")

        await interaction.edit_original_response(view=GameRoleView(self.bot, self.roles))
        sections: list[str] = []
        if granted:
            sections.append("**Выданы:** " + ", ".join(granted))
        if removed:
            sections.append("**Сняты:** " + ", ".join(removed))
        if failed:
            sections.append("**Не удалось изменить:** " + "; ".join(failed))
        embed = create_embed(
            title="🎭  Роли обновлены",
            description="\n".join(sections) or "Изменений не потребовалось.",
        )
        embed.set_footer(text="Jersey • Systems")
        await interaction.followup.send(embed=embed, ephemeral=True)


class GameRoleView(discord.ui.View):
    def __init__(self, bot: commands.Bot, roles: list[dict[str, str | int]]) -> None:
        super().__init__(timeout=None)
        if roles:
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

    async def _remove_deleted_role_panels(self, message_ids: list[int]) -> None:
        if not message_ids:
            return
        try:
            async with get_session() as session:
                panels = (
                    await session.exec(
                        select(GameRolePanel).where(GameRolePanel.message_id.in_(message_ids))
                    )
                ).all()
                for panel in panels:
                    await session.delete(panel)
                if panels:
                    await session.commit()
        except Exception:
            log.exception("Could not remove deleted game-role panel references")

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await self._remove_deleted_role_panels([payload.message_id])

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(
        self, payload: discord.RawBulkMessageDeleteEvent
    ) -> None:
        await self._remove_deleted_role_panels(list(payload.message_ids))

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

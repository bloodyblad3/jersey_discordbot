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
    return f"Панель создана: {jump_url}\\nMessage ID: `{message_id}`\\nСледующий шаг: {next_step}."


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


def _draft_embed(
    roles: list[dict[str, str | int]],
    selected_ids: set[int],
    *,
    title: str = "🎭  Управление ролями",
) -> discord.Embed:
    lines = [
        f"{'☑️' if int(item['id']) in selected_ids else '▫️'} **{discord.utils.escape_markdown(str(item['label']))}**"
        for item in roles
    ]
    embed = create_embed(
        title=title,
        description=(
            "Выбери нужные роли в списке и нажми **Применить**. "
            "Будут изменены только роли, перечисленные в этой панели.\n\n"
            + ("\n".join(lines) if lines else "В панели пока нет доступных ролей.")
        ),
    )
    embed.set_footer(text="Jersey • Systems  ·  Выбор применяется только после подтверждения")
    return embed


class RoleDraftSelect(discord.ui.Select):
    def __init__(self, view: RoleDraftView) -> None:
        self.draft_view = view
        selected = view.selected_ids
        options = [
            discord.SelectOption(
                label=str(item["label"])[:100],
                value=str(item["id"]),
                default=int(item["id"]) in selected,
            )
            for item in view.roles
        ]
        super().__init__(
            placeholder="Выбери роли для своего набора",
            min_values=0,
            max_values=len(options),
            options=options,
            custom_id="jersey:game_roles:draft",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.draft_view.owner_id:
            await send_embed(
                interaction, self.draft_view.bot, "Это меню выбора принадлежит другому участнику."
            )
            return
        values = _selected_role_ids(interaction.data)
        if values is None or not set(values).issubset(self.draft_view.role_ids):
            await send_embed(
                interaction, self.draft_view.bot, "Не удалось проверить выбранные роли."
            )
            return
        next_view = RoleDraftView(
            self.draft_view.bot,
            self.draft_view.roles,
            owner_id=self.draft_view.owner_id,
            initial_ids=self.draft_view.initial_ids,
            selected_ids=set(values),
        )
        await interaction.response.edit_message(
            embed=_draft_embed(next_view.roles, next_view.selected_ids),
            view=next_view,
        )


class RoleDraftView(discord.ui.View):
    """Per-user ephemeral draft; the persistent public panel never stores user state."""

    def __init__(
        self,
        bot: commands.Bot,
        roles: list[dict[str, str | int]],
        *,
        owner_id: int,
        initial_ids: set[int],
        selected_ids: set[int] | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.bot = bot
        self.roles = roles
        self.role_ids = {int(item["id"]) for item in roles}
        self.owner_id = owner_id
        self.initial_ids = set(initial_ids) & self.role_ids
        self.selected_ids = set(selected_ids if selected_ids is not None else self.initial_ids)
        self.processing = False
        self.add_item(RoleDraftSelect(self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await send_embed(interaction, self.bot, "Это меню выбора принадлежит другому участнику.")
        return False

    @discord.ui.button(label="✅ Применить", style=discord.ButtonStyle.success, row=1)
    async def apply(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self.processing:
            await send_embed(interaction, self.bot, "Изменения уже применяются.")
            return
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await send_embed(interaction, self.bot, "Это меню работает только на сервере.")
            return
        self.processing = True
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        member_id = interaction.user.id
        granted: list[str] = []
        removed: list[str] = []
        unchanged: list[str] = []
        failed: list[str] = []

        async with _member_role_lock(guild.id, member_id):
            try:
                member = await guild.fetch_member(member_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                log.exception("Could not fetch member %s for role panel", member_id)
                await interaction.edit_original_response(
                    embed=create_embed(
                        title="❌  Не удалось применить роли",
                        description="Не удалось получить актуальное состояние участника. Повтори попытку позже.",
                    ),
                    view=None,
                )
                return

            bot_member = guild.me
            if bot_member is None or not bot_member.guild_permissions.manage_roles:
                await interaction.edit_original_response(
                    embed=create_embed(
                        title="❌  Недостаточно прав",
                        description="Боту необходимо разрешение **Manage Roles**.",
                    ),
                    view=None,
                )
                return

            for item in self.roles:
                role_id = int(item["id"])
                label = str(item["label"])
                role = guild.get_role(role_id)
                if role is None or not _safe_self_assignable(role, bot_member):
                    failed.append(f"{label} — роль удалена, защищена или недоступна боту")
                    continue
                has_role = role in member.roles
                wants_role = role_id in self.selected_ids
                if has_role == wants_role:
                    unchanged.append(label)
                    continue
                try:
                    if wants_role:
                        await member.add_roles(
                            role, reason="Member applied Jersey game-role selection"
                        )
                        granted.append(label)
                    else:
                        await member.remove_roles(
                            role, reason="Member synchronized Jersey game-role selection"
                        )
                        removed.append(label)
                except discord.Forbidden:
                    failed.append(f"{label} — Discord запретил изменение")
                except discord.HTTPException:
                    log.exception("Could not change role %s for member %s", role_id, member_id)
                    failed.append(f"{label} — ошибка Discord API")

        sections: list[str] = []
        if granted:
            sections.append("**Выданы:** " + ", ".join(granted))
        if removed:
            sections.append("**Сняты:** " + ", ".join(removed))
        if unchanged:
            sections.append("**Без изменений:** " + ", ".join(unchanged))
        if failed:
            sections.append("**Не удалось изменить:** " + "; ".join(failed))
        description = "\n".join(sections) or "Изменений не потребовалось."
        embed = create_embed(title="🎭  Результат применения ролей", description=description)
        embed.set_footer(text="Jersey • Systems")
        await interaction.edit_original_response(embed=embed, view=None)

    @discord.ui.button(label="🔄 Сбросить выбор", style=discord.ButtonStyle.secondary, row=1)
    async def reset(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        next_view = RoleDraftView(
            self.bot,
            self.roles,
            owner_id=self.owner_id,
            initial_ids=self.initial_ids,
        )
        await interaction.response.edit_message(
            embed=_draft_embed(next_view.roles, next_view.selected_ids),
            view=next_view,
        )


class GameRoleSelect(discord.ui.Select):
    def __init__(self, bot: commands.Bot, roles: list[dict[str, str | int]]) -> None:
        self.bot = bot
        self.roles = roles
        options = [
            discord.SelectOption(label=str(item["label"])[:100], value=str(item["id"]))
            for item in roles
        ]
        super().__init__(
            placeholder="Выбери несколько ролей для настройки",
            min_values=0,
            max_values=len(options),
            options=options,
            custom_id="jersey:game_roles",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        member = interaction.user
        if guild is None or not isinstance(member, discord.Member):
            await send_embed(interaction, self.bot, "Это меню работает только на сервере.")
            return
        values = _selected_role_ids(interaction.data)
        if values is None or not set(values).issubset({int(item["id"]) for item in self.roles}):
            await send_embed(interaction, self.bot, "Не удалось проверить выбранные роли.")
            return

        initial_ids = {
            int(item["id"])
            for item in self.roles
            if (role := guild.get_role(int(item["id"]))) is not None and role in member.roles
        }
        view = RoleDraftView(
            self.bot,
            self.roles,
            owner_id=member.id,
            initial_ids=initial_ids,
            selected_ids=set(values),
        )
        await interaction.response.send_message(
            embed=_draft_embed(self.roles, set(values)),
            view=view,
            ephemeral=True,
        )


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

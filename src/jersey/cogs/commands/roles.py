from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from urllib.parse import urlsplit

import discord
from discord import app_commands
from discord.ext import commands
from sqlmodel import select

from jersey.cogs.community import (
    GameRoleView,
    _role_options,
    _safe_self_assignable,
)
from jersey.database import get_session
from jersey.models import GameRolePanel, GuildJoinRole
from jersey.permissions import can_manage_roles
from jersey.utils.embeds import (
    JERSEY_ERROR,
    JERSEY_INFO,
    JERSEY_RED,
    JERSEY_WARNING,
    SYSTEMS_FOOTER,
    create_embed,
    send_embed,
)

log = logging.getLogger(__name__)


async def _embed_color_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    """Suggest Jersey's shared status palette while still accepting arbitrary HEX input."""
    presets = (
        ("Jersey Red", JERSEY_RED),
        ("Jersey Warning", JERSEY_WARNING),
        ("Jersey Error", JERSEY_ERROR),
        ("Jersey Info", JERSEY_INFO),
        ("Discord Blurple", 0x5865F2),
    )
    query = current.casefold().strip()
    return [
        app_commands.Choice(name=f"{label} · #{value:06X}", value=f"#{value:06X}")
        for label, value in presets
        if not query or query in label.casefold() or query in f"#{value:06x}"
    ]


async def _icon_source_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    """Offer only icon sources available in the invoking guild and bot session."""
    options: list[app_commands.Choice[str]] = []
    user = interaction.client.user
    if user is not None and user.avatar is not None:
        options.append(app_commands.Choice(name="Аватар бота", value="bot"))
    guild = interaction.guild
    if guild is not None and guild.icon is not None:
        options.append(app_commands.Choice(name="Иконка сервера", value="server"))
    options.extend(
        [
            app_commands.Choice(name="Иконка сервера (если доступна)", value="server_if_available"),
            app_commands.Choice(name="Собственный URL", value="custom"),
            app_commands.Choice(name="Без иконки", value="none"),
        ]
    )
    query = current.casefold().strip()
    return [
        option
        for option in options
        if not query or query in option.name.casefold() or query in option.value
    ]


def _resolve_embed_icon_url(
    interaction: discord.Interaction,
    source: str | None,
    custom_url: str | None,
) -> str | None:
    """Resolve a Discord asset or validate a user-provided HTTP(S) image URL."""
    if source == "none":
        if custom_url and custom_url.strip():
            raise ValueError("При выборе «Без иконки» не указывай собственный URL.")
        return None
    if source in {None, "custom"}:
        value = (custom_url or "").strip()
        if not value:
            if source == "custom":
                raise ValueError("Для собственного изображения укажи URL.")
            return None
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("URL изображения должен начинаться с https:// или http://.")
        return value
    if custom_url and custom_url.strip():
        raise ValueError(
            "Собственный URL можно указать только при выборе соответствующего источника."
        )
    if source == "bot":
        user = interaction.client.user
        if user is None or user.avatar is None:
            raise ValueError("У бота не установлен собственный аватар.")
        return user.display_avatar.url
    if source == "server_if_available":
        guild = interaction.guild
        return guild.icon.url if guild is not None and guild.icon is not None else None
    if source == "server":
        guild = interaction.guild
        if guild is None or guild.icon is None:
            raise ValueError("У этого сервера нет доступной иконки.")
        return guild.icon.url
    raise ValueError("Неизвестный источник изображения.")


def _component_value_ids(data: Mapping[str, object] | None) -> list[int]:
    raw = data.get("values") if data else None
    if not isinstance(raw, list) or not all(isinstance(value, str) for value in raw):
        return []
    try:
        return [int(value) for value in raw]
    except ValueError:
        return []


async def _find_message_channel(
    guild: discord.Guild, message_id: int
) -> tuple[discord.TextChannel | discord.Thread | None, discord.Message | None]:
    """Locate a message by ID because Discord's message endpoint also requires a channel ID."""
    async with get_session() as session:
        panel = (
            await session.exec(
                select(GameRolePanel).where(
                    GameRolePanel.guild_id == guild.id,
                    GameRolePanel.message_id == message_id,
                )
            )
        ).first()
    if panel is not None:
        channel = guild.get_channel(panel.channel_id)
        if isinstance(channel, (discord.TextChannel, discord.Thread)):
            try:
                return channel, await channel.fetch_message(message_id)
            except discord.NotFound:
                return channel, None
            except discord.Forbidden:
                return channel, None
            except discord.HTTPException:
                log.exception("Could not fetch known role-panel message %s", message_id)
                return channel, None

    candidates: list[discord.TextChannel | discord.Thread] = [
        *guild.text_channels,
        *guild.threads,
    ]
    for channel in candidates:
        try:
            return channel, await channel.fetch_message(message_id)
        except (discord.NotFound, discord.Forbidden):
            continue
        except discord.HTTPException:
            log.warning(
                "Could not inspect channel %s while locating message %s",
                channel.id,
                message_id,
                exc_info=True,
            )
    return None, None


class RolesPanelView(discord.ui.View):
    """Admin panel for attaching multiple self-assignable roles to an existing Jersey Embed."""

    def __init__(self, cog: RolesCommandsCog, owner_id: int, guild_id: int) -> None:
        super().__init__(timeout=600)
        self.bot = cog.bot
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.message_id: int | None = None
        self.selected_role_ids: list[int] = []
        self.registered_roles: list[dict[str, str | int]] = []
        self.custom_labels: dict[int, str] = {}
        self.rename_offset = 0
        self.panel_interaction: discord.Interaction | None = None
        self.panel_status: tuple[str, str] | None = None
        self._build_items()

    def _build_items(self) -> None:
        self.clear_items()
        message_button = discord.ui.Button(
            label="1. Указать ID Embed", style=discord.ButtonStyle.secondary, row=0
        )
        message_button.callback = self._open_message_modal
        self.add_item(message_button)
        selected_defaults = [
            discord.SelectDefaultValue(id=role_id, type=discord.SelectDefaultValueType.role)
            for role_id in self.selected_role_ids
        ]
        role_select = discord.ui.RoleSelect(
            placeholder="2. Выбери несколько ролей",
            min_values=1,
            max_values=25,
            default_values=selected_defaults,
            row=1,
        )
        role_select.callback = self._roles_selected
        self.add_item(role_select)
        add_button = discord.ui.Button(
            label="Добавить выбранные",
            emoji="➕",
            style=discord.ButtonStyle.success,
            row=2,
            disabled=not self.selected_role_ids,
        )
        add_button.callback = self._add_selected
        self.add_item(add_button)
        remove_button = discord.ui.Button(
            label="Убрать выбранные",
            emoji="➖",
            style=discord.ButtonStyle.danger,
            row=2,
            disabled=not self.selected_role_ids or not self.registered_roles,
        )
        remove_button.callback = self._remove_selected
        self.add_item(remove_button)
        rename_button = discord.ui.Button(
            label="Переименовать выбранные",
            emoji="✏️",
            style=discord.ButtonStyle.secondary,
            row=2,
            disabled=not self.selected_role_ids,
        )
        rename_button.callback = self._rename_selected
        self.add_item(rename_button)

    def build_embed(self) -> discord.Embed:
        guild = self.bot.get_guild(self.guild_id)
        message_text = str(self.message_id) if self.message_id else "не указан"
        lines = []
        for item in self.registered_roles:
            role = guild.get_role(int(item["id"])) if guild else None
            lines.append(f"• {role.mention if role else item['label']} — **{item['label']}**")
        embed = create_embed(
            title="🎭  Управление панелью ролей",
            description=(
                "Укажи ID существующего Embed Jersey, отметь несколько ролей и добавляй "
                "или убирай их в любое время. Выбор сохраняется после каждого действия.\n\n"
                "**Порядок:** ID сообщения → роли → действие. "
                "Для индивидуального переименования выбери роли и нажми "
                "«Переименовать выбранные». За один шаг можно изменить до 5 названий."
            ),
        )
        embed.add_field(name="ID Embed", value=message_text, inline=True)
        embed.add_field(name="Выбрано", value=str(len(self.selected_role_ids)), inline=True)
        embed.add_field(
            name=f"Роли в панели ({len(self.registered_roles)}/25)",
            value="\n".join(lines)[:1024] or "Панель ещё не настроена.",
            inline=False,
        )
        if self.panel_status is not None:
            embed.add_field(
                name=self.panel_status[0], value=self.panel_status[1][:1024], inline=False
            )
        embed.set_footer(text="Jersey • Systems")
        return embed

    async def _authorized(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.user.id != self.owner_id
            or interaction.guild_id != self.guild_id
            or not can_manage_roles(interaction)
        ):
            await send_embed(interaction, self.bot, "Эта панель доступна только её администратору.")
            return False
        return True

    async def _open_message_modal(self, interaction: discord.Interaction) -> None:
        if not await self._authorized(interaction):
            return
        await interaction.response.send_modal(RolesMessageModal(self))

    async def _roles_selected(self, interaction: discord.Interaction) -> None:
        if not await self._authorized(interaction):
            return
        values = _component_value_ids(interaction.data)
        if len(values) != len(set(values)):
            await send_embed(interaction, self.bot, "В выборе обнаружены повторяющиеся роли.")
            return
        self.selected_role_ids = values[:25]
        self.rename_offset = 0
        self._build_items()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _refresh_registered_roles(self) -> None:
        if self.message_id is None:
            self.registered_roles.clear()
            return
        async with get_session() as session:
            panel = (
                await session.exec(
                    select(GameRolePanel).where(
                        GameRolePanel.guild_id == self.guild_id,
                        GameRolePanel.message_id == self.message_id,
                    )
                )
            ).first()
        self.registered_roles = _role_options(panel.roles_json) if panel else []

    async def _add_selected(self, interaction: discord.Interaction) -> None:
        await self._change_selected(interaction, add=True)

    async def _remove_selected(self, interaction: discord.Interaction) -> None:
        await self._change_selected(interaction, add=False)

    async def _rename_selected(self, interaction: discord.Interaction) -> None:
        if not await self._authorized(interaction):
            return
        if self.message_id is None or not self.selected_role_ids:
            await send_embed(
                interaction, self.bot, "Укажи Embed и выбери хотя бы одну роль для переименования."
            )
            return
        guild = interaction.guild
        if guild is None:
            await send_embed(interaction, self.bot, "Команда доступна только на сервере.")
            return
        selected_roles = [
            role
            for role_id in self.selected_role_ids
            if (role := guild.get_role(role_id)) is not None
        ]
        if not selected_roles:
            await send_embed(interaction, self.bot, "Выбранные роли больше не существуют.")
            return
        if self.rename_offset >= len(selected_roles):
            self.rename_offset = 0
        batch = selected_roles[self.rename_offset : self.rename_offset + 5]
        await interaction.response.send_modal(RoleLabelsModal(self, batch))

    async def _save_role_labels(
        self, interaction: discord.Interaction, labels: dict[int, str]
    ) -> None:
        guild = interaction.guild
        if guild is None or self.message_id is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="Не удалось сохранить названия",
                    description="Проверь сервер и ID Embed.",
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        registered = {int(item["id"]) for item in self.registered_roles}
        updated_roles = [dict(item) for item in self.registered_roles]
        pending: dict[int, str] = {}
        for role_id, raw_label in labels.items():
            role = guild.get_role(role_id)
            if role is None:
                continue
            label = raw_label.strip()[:100] or role.name
            if role_id in registered:
                for item in updated_roles:
                    if int(item["id"]) == role_id:
                        item["label"] = label
                        break
            else:
                pending[role_id] = label

        if updated_roles != self.registered_roles:
            channel, message = await _find_message_channel(guild, self.message_id)
            if message is None or channel is None:
                self.panel_status = (
                    "Embed не найден",
                    "Проверь ID сообщения. Названия не изменены.",
                )
                await self._refresh_admin_panel(interaction)
                return
            if (
                self.bot.user is None
                or message.author.id != self.bot.user.id
                or len(message.embeds) != 1
            ):
                self.panel_status = (
                    "Неподходящее сообщение",
                    "Можно изменить названия только у Embed Jersey.",
                )
                await self._refresh_admin_panel(interaction)
                return

            try:
                await message.edit(view=GameRoleView(self.bot, updated_roles))
                async with get_session() as session:
                    panel = (
                        await session.exec(
                            select(GameRolePanel).where(
                                GameRolePanel.guild_id == guild.id,
                                GameRolePanel.message_id == message.id,
                            )
                        )
                    ).first()
                    if panel is None:
                        raise RuntimeError("Role panel record disappeared during label update")
                    panel.roles_json = json.dumps(updated_roles, ensure_ascii=False)
                    session.add(panel)
                    await session.commit()
            except discord.NotFound:
                self.panel_status = (
                    "Embed не найден",
                    "Сообщение было удалено. Названия не изменены.",
                )
                await self._refresh_admin_panel(interaction)
                return
            except (discord.Forbidden, discord.HTTPException):
                log.exception("Could not update role labels on message %s", message.id)
                self.panel_status = (
                    "Ошибка Discord",
                    "Не удалось обновить публичную панель.",
                )
                await self._refresh_admin_panel(interaction)
                return
            except Exception:
                log.exception("Could not persist role labels for message %s", message.id)
                self.panel_status = (
                    "Ошибка сохранения",
                    "Не удалось сохранить названия в базе данных.",
                )
                await self._refresh_admin_panel(interaction)
                return

            self.registered_roles = updated_roles
            self.bot.add_view(GameRoleView(self.bot, updated_roles), message_id=message.id)

        self.custom_labels.update(pending)
        self.rename_offset += len(labels)
        remaining = max(0, len(self.selected_role_ids) - self.rename_offset)
        if remaining == 0:
            self.rename_offset = 0
        self.panel_status = (
            "Названия сохранены",
            f"Обработано ролей: **{len(labels)}**."
            + (
                f" Следующая группа: ещё **{remaining}** ролей. "
                "Нажми «Переименовать выбранные» ещё раз."
                if remaining
                else ""
            ),
        )
        await self._refresh_admin_panel(interaction)

    async def _refresh_admin_panel(self, interaction: discord.Interaction) -> None:
        self._build_items()
        try:
            if self.panel_interaction is None:
                raise RuntimeError("Original /roles interaction is not attached to the panel")
            await self.panel_interaction.edit_original_response(embed=self.build_embed(), view=self)
        except discord.NotFound:
            log.info("Ephemeral roles configuration panel %s expired", self.owner_id)
        except discord.HTTPException:
            log.exception("Could not refresh ephemeral roles configuration panel")

    async def _change_selected(self, interaction: discord.Interaction, *, add: bool) -> None:
        if not await self._authorized(interaction):
            return
        guild = interaction.guild
        await interaction.response.defer()
        if guild is None:
            self.panel_status = ("Ошибка", "Команда доступна только на сервере.")
            await self._refresh_admin_panel(interaction)
            return
        if self.message_id is None:
            self.panel_status = ("Не указан Embed", "Сначала укажи ID сообщения.")
            await self._refresh_admin_panel(interaction)
            return
        if not self.selected_role_ids:
            self.panel_status = ("Нет выбранных ролей", "Выбери хотя бы одну роль в списке.")
            await self._refresh_admin_panel(interaction)
            return

        channel, message = await _find_message_channel(guild, self.message_id)
        if message is None or channel is None:
            self.panel_status = (
                "Embed не найден",
                "Проверь ID сообщения и доступ бота к каналу. Панель настройки остаётся открытой.",
            )
            await self._refresh_admin_panel(interaction)
            return
        if (
            self.bot.user is None
            or message.author.id != self.bot.user.id
            or len(message.embeds) != 1
        ):
            self.panel_status = (
                "Неподходящее сообщение",
                "Можно использовать только одно Embed-сообщение, опубликованное Jersey.",
            )
            await self._refresh_admin_panel(interaction)
            return

        async with get_session() as session:
            panel = (
                await session.exec(
                    select(GameRolePanel).where(
                        GameRolePanel.guild_id == guild.id,
                        GameRolePanel.message_id == message.id,
                    )
                )
            ).first()
        old_roles = _role_options(panel.roles_json) if panel else []
        new_roles = list(old_roles)
        selected_roles = [guild.get_role(role_id) for role_id in self.selected_role_ids]
        bot_member = guild.me
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            self.panel_status = (
                "Недостаточно прав",
                "Боту необходимо разрешение **Manage Roles**.",
            )
            await self._refresh_admin_panel(interaction)
            return

        added: list[str] = []
        removed: list[str] = []
        skipped: list[str] = []
        if add:
            for role in selected_roles:
                if role is None or not _safe_self_assignable(role, bot_member):
                    if role is not None:
                        skipped.append(f"{role.mention} — роль защищена или выше бота")
                    continue
                if any(int(item["id"]) == role.id for item in new_roles):
                    skipped.append(f"{role.mention} — уже в панели")
                    continue
                if len(new_roles) >= 25:
                    skipped.append(f"{role.mention} — достигнут лимит 25 ролей")
                    continue
                new_roles.append(
                    {"id": role.id, "label": self.custom_labels.get(role.id, role.name)[:100]}
                )
                self.custom_labels.pop(role.id, None)
                added.append(role.mention)
        else:
            selected_ids = set(self.selected_role_ids)
            removed = [
                f"<@&{int(item['id'])}>" for item in new_roles if int(item["id"]) in selected_ids
            ]
            new_roles = [item for item in new_roles if int(item["id"]) not in selected_ids]
            if not removed:
                self.panel_status = (
                    "Нечего удалять",
                    "Среди выбранных ролей нет ролей из этой панели.",
                )
                await self._refresh_admin_panel(interaction)
                return

        if add and not added:
            self.panel_status = (
                "Роли не добавлены",
                "\n".join(skipped) or "Нет доступных ролей для добавления.",
            )
            await self._refresh_admin_panel(interaction)
            return

        try:
            await message.edit(view=GameRoleView(self.bot, new_roles) if new_roles else None)
        except discord.NotFound:
            self.panel_status = ("Embed не найден", "Сообщение было удалено. Проверь ID.")
            await self._refresh_admin_panel(interaction)
            return
        except discord.Forbidden:
            self.panel_status = ("Нет доступа", "Discord запретил изменение Embed.")
            await self._refresh_admin_panel(interaction)
            return
        except discord.HTTPException:
            log.exception("Could not update role components on message %s", message.id)
            self.panel_status = ("Ошибка Discord", "Не удалось обновить публичную панель ролей.")
            await self._refresh_admin_panel(interaction)
            return

        try:
            async with get_session() as session:
                stored = (
                    await session.exec(
                        select(GameRolePanel).where(GameRolePanel.message_id == message.id)
                    )
                ).first()
                if stored is None:
                    stored = GameRolePanel(
                        guild_id=guild.id,
                        channel_id=channel.id,
                        message_id=message.id,
                        roles_json="[]",
                    )
                stored.roles_json = json.dumps(new_roles, ensure_ascii=False)
                session.add(stored)
                await session.commit()
        except Exception:
            log.exception("Could not persist role panel %s", message.id)
            try:
                await message.edit(view=GameRoleView(self.bot, old_roles) if old_roles else None)
            except discord.HTTPException:
                log.exception("Could not roll back Discord role panel %s", message.id)
            self.panel_status = (
                "Не удалось сохранить",
                "Изменение отменено: база данных не подтвердила сохранение.",
            )
            await self._refresh_admin_panel(interaction)
            return

        if new_roles:
            self.bot.add_view(GameRoleView(self.bot, new_roles), message_id=message.id)
        self.registered_roles = new_roles
        summary: list[str] = []
        if added:
            summary.append("**Добавлены:** " + ", ".join(added))
        if removed:
            summary.append("**Удалены:** " + ", ".join(removed))
        if skipped:
            summary.append("**Пропущены:** " + "; ".join(skipped))
        self.panel_status = ("Панель ролей обновлена", "\n".join(summary) or "Изменения применены.")
        await self._refresh_admin_panel(interaction)


class RolesMessageModal(discord.ui.Modal, title="Выбор Embed-сообщения"):
    message_id = discord.ui.TextInput(
        label="ID сообщения, опубликованного Jersey",
        placeholder="Например, 123456789012345678",
        min_length=17,
        max_length=20,
    )

    def __init__(self, panel_view: RolesPanelView) -> None:
        super().__init__()
        self.panel_view = panel_view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        view = self.panel_view
        if (
            interaction.user.id != view.owner_id
            or interaction.guild_id != view.guild_id
            or not can_manage_roles(interaction)
        ):
            await send_embed(interaction, view.bot, "Эта панель доступна только её администратору.")
            return
        raw_id = str(self.message_id).strip()
        if not raw_id.isdigit() or not 17 <= len(raw_id) <= 20:
            await send_embed(interaction, view.bot, "Укажи корректный ID сообщения Discord.")
            return
        view.message_id = int(raw_id)
        view.selected_role_ids.clear()
        await view._refresh_registered_roles()
        view._build_items()
        await interaction.response.edit_message(embed=view.build_embed(), view=view)


class RoleLabelsModal(discord.ui.Modal, title="Названия выбранных ролей"):
    def __init__(self, panel_view: RolesPanelView, roles: list[discord.Role]) -> None:
        super().__init__(timeout=300)
        self.panel_view = panel_view
        self.role_inputs: list[tuple[int, discord.ui.TextInput]] = []
        for role in roles:
            current = next(
                (
                    str(item["label"])
                    for item in panel_view.registered_roles
                    if int(item["id"]) == role.id
                ),
                panel_view.custom_labels.get(role.id, role.name),
            )
            field = discord.ui.TextInput(
                label=role.name[:45],
                placeholder="Оставь пустым, чтобы использовать название Discord-роли",
                default=current[:100],
                required=False,
                max_length=100,
            )
            self.add_item(field)
            self.role_inputs.append((role.id, field))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        view = self.panel_view
        if (
            interaction.user.id != view.owner_id
            or interaction.guild_id != view.guild_id
            or not can_manage_roles(interaction)
        ):
            await send_embed(interaction, view.bot, "Эта панель доступна только её администратору.")
            return
        labels = {role_id: str(field) for role_id, field in self.role_inputs}
        await view._save_role_labels(interaction, labels)


class RolesCommandsCog(commands.Cog):
    embeds = app_commands.Group(name="embeds", description="Создать и изменить Embed-сообщения")

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="roles", description="Открыть панель настройки ролей для Embed")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(can_manage_roles)
    async def roles_panel(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await send_embed(interaction, self.bot, "Команда доступна только на сервере.")
            return
        view = RolesPanelView(self, interaction.user.id, guild.id)
        view.panel_interaction = interaction
        await interaction.response.send_message(embed=view.build_embed(), view=view, ephemeral=True)

    @embeds.command(name="create", description="Создать и опубликовать настраиваемый Embed")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(can_manage_roles)
    @app_commands.describe(
        channel="Канал публикации",
        title="Заголовок (до 256 символов)",
        description="Описание (до 4096 символов)",
        url="Ссылка заголовка",
        color="HEX-цвет; подсказки содержат палитру Jersey, можно указать свой HEX",
        author="Подпись автора",
        author_url="Ссылка автора",
        author_icon_url="URL, если выбран собственный источник иконки автора",
        author_icon_source="Источник иконки автора",
        footer="Текст нижней подписи",
        footer_icon_url="URL, если выбран собственный источник иконки футера",
        footer_icon_source="Источник иконки футера",
        image_url="URL основного изображения",
        thumbnail_url="URL миниатюры",
        fields_json="JSON-массив полей Embed",
        content="Текст вне Embed (до 2000 символов)",
        timestamp="Добавить текущую временную отметку",
    )
    @app_commands.autocomplete(
        color=_embed_color_autocomplete,
        author_icon_source=_icon_source_autocomplete,
        footer_icon_source=_icon_source_autocomplete,
    )
    async def create_embed_message(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        title: str,
        description: str,
        url: str = "",
        color: str = f"#{JERSEY_RED:06X}",
        author: str = "",
        author_url: str = "",
        author_icon_url: str = "",
        author_icon_source: str | None = None,
        footer: str = SYSTEMS_FOOTER,
        footer_icon_url: str = "",
        footer_icon_source: str | None = "server_if_available",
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
        try:
            resolved_author_icon = _resolve_embed_icon_url(
                interaction, author_icon_source, author_icon_url
            )
            resolved_footer_icon = _resolve_embed_icon_url(
                interaction, footer_icon_source, footer_icon_url
            )
        except ValueError as exc:
            await send_embed(interaction, self.bot, str(exc))
            return
        if resolved_author_icon and not author.strip():
            await send_embed(
                interaction, self.bot, "Сначала укажи подпись автора, затем её иконку."
            )
            return
        if resolved_footer_icon and not footer.strip():
            await send_embed(interaction, self.bot, "Сначала укажи текст футера, затем его иконку.")
            return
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
                icon_url=resolved_author_icon,
            )
        if footer.strip():
            embed.set_footer(
                text=footer.strip()[:2048],
                icon_url=resolved_footer_icon,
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

    @embeds.command(name="image", description="Опубликовать изображение от лица бота без Embed")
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

    @embeds.command(name="edit", description="Изменить Embed бота, сохранив остальные настройки")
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
        author_icon_url="Новый URL, если выбран собственный источник иконки автора",
        author_icon_source="Источник новой иконки автора; не выбрано — сохранить текущую",
        footer="Новый футер; пустая строка удалит футер",
        footer_icon_url="Новый URL, если выбран собственный источник иконки футера",
        footer_icon_source="Источник новой иконки футера; не выбрано — сохранить текущую",
        image_url="Новый URL изображения; пустая строка удалит изображение",
        thumbnail_url="Новый URL миниатюры; пустая строка удалит миниатюру",
        fields_json="Новый JSON-массив полей, заменяющий текущие",
        timestamp="Добавить или убрать временную отметку",
    )
    @app_commands.autocomplete(
        author_icon_source=_icon_source_autocomplete,
        footer_icon_source=_icon_source_autocomplete,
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
        author_icon_source: str | None = None,
        footer: str | None = None,
        footer_icon_url: str | None = None,
        footer_icon_source: str | None = None,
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
        if (
            author is not None
            or author_url is not None
            or author_icon_url is not None
            or author_icon_source is not None
        ):
            old_author = embed.author
            author_name = author.strip() if author is not None else getattr(old_author, "name", "")
            if not author_name:
                if author_icon_source is not None or author_icon_url is not None:
                    await send_embed(
                        interaction, self.bot, "Укажи имя автора, чтобы изменить его иконку."
                    )
                    return
                embed.remove_author()
            else:
                try:
                    resolved_author_icon = (
                        _resolve_embed_icon_url(interaction, author_icon_source, author_icon_url)
                        if author_icon_source is not None or author_icon_url is not None
                        else getattr(old_author, "icon_url", None)
                    )
                except ValueError as exc:
                    await send_embed(interaction, self.bot, str(exc))
                    return
                embed.set_author(
                    name=author_name[:256],
                    url=(
                        author_url.strip() or None
                        if author_url is not None
                        else getattr(old_author, "url", None)
                    ),
                    icon_url=resolved_author_icon,
                )
        if footer is not None or footer_icon_url is not None or footer_icon_source is not None:
            old_footer = embed.footer
            footer_text = footer.strip() if footer is not None else getattr(old_footer, "text", "")
            if not footer_text:
                if footer_icon_source is not None or footer_icon_url is not None:
                    await send_embed(
                        interaction, self.bot, "Укажи текст футера, чтобы изменить его иконку."
                    )
                    return
                embed.remove_footer()
            else:
                try:
                    resolved_footer_icon = (
                        _resolve_embed_icon_url(interaction, footer_icon_source, footer_icon_url)
                        if footer_icon_source is not None or footer_icon_url is not None
                        else getattr(old_footer, "icon_url", None)
                    )
                except ValueError as exc:
                    await send_embed(interaction, self.bot, str(exc))
                    return
                embed.set_footer(
                    text=footer_text[:2048],
                    icon_url=resolved_footer_icon,
                )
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

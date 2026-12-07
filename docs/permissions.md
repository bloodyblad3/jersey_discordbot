# Discord command and interaction permissions

Authorization is enforced in Python, not solely by Discord's command visibility metadata. The centralized guild policy lives in `src/jersey/permissions.py`:

- `is_guild_owner`: compares the actor ID with `interaction.guild.owner_id`.
- `is_guild_admin`: Guild Owner or a member with Discord's `Administrator` permission.
- `can_manage_roles`, `can_manage_reddit`, `can_manage_voice`: explicit server-scoped management policies (Guild Owner or Administrator).
- `can_manage_bot`: Guild Owner only for settings scoped to that guild.

`bot.is_owner()` is reserved for whole-application operations and never substitutes for Guild Owner checks.

## Command matrix

| Command | Required actor | Scope / notes |
|---|---|---|
| `/help` | Any user | Shows only the operations appropriate to the actor |
| `/bot ping` | Guild Owner | Current guild only |
| `/bot status` | Guild Owner | Current guild-scoped status; does not disclose other guilds' counts |
| `/bot restart` | Discord Application Owner | Whole process; callable from a guild or DM; never granted to Guild Owners or Guild Administrators |
| `/bot shutdown` | Discord Application Owner | Whole process; callable from a guild or DM; never granted to Guild Owners or Guild Administrators |
| `/voice setup` | Guild Owner or Guild Administrator | Configures the guild lobby/category |
| `/voice panel` | Any guild member | Personal room controls; callbacks validate the room owner |
| `/reddit add/list/remove/status` | Guild Owner or Guild Administrator | Only the current guild's feeds |
| `/create embed` | Guild Owner or Guild Administrator | Creates and publishes an Embed |
| `/roles game add/remove` | Guild Owner or Guild Administrator | Current guild role configuration |
| `/roles join set/clear` | Guild Owner or Guild Administrator | Current guild join-role configuration |
| `/roles give` | Guild Owner or Guild Administrator | Subject to Discord role hierarchy and bot permissions |
| `/poll panel`, `/poll create` | Any guild member | Creates a poll; personal panel includes an admin button only for admins |
| `/poll results` | Any guild member | Read results for a poll in the current guild |
| `/poll list` | Guild Owner or Guild Administrator | Browse current guild polls |
| `/poll close` | Poll creator or Guild Administrator | Guild Owner also qualifies through Administrator |
| Admin controls in `/poll panel` | Guild Owner or Guild Administrator | Select any current-guild poll, inspect results, close early; the button is disabled for other users |
| `/remind panel` | Any guild member | Private planner for own notes, timers, reminders and events |
| `/remind planner_edit` | Entry owner or Guild Administrator | Edit title, schedule, recurrence or details |
| `/remind planner_toggle` | Entry owner or Guild Administrator | Pause or resume an active recurring entry |
| `/remind planner_cancel` | Entry owner or Guild Administrator | Cancel an active planner entry |
| `/remind planner_delete` | Entry owner or Guild Administrator | Permanently delete a planner entry |
| `/remind create/list` | Any guild member | Legacy reminder workflow; timezone is selected from choices |
| `/remind cancel` | Reminder owner or Guild Administrator | Guild Owner also qualifies through Administrator |

No prefix-command or context-menu administration surface is registered in the current command tree. Legacy `/remind create` entries remain separate from the new `planner_items` records; the planner commands operate only on planner entries. User-facing poll voting and role-panel selections remain available to ordinary members by design; the role dropdown toggles only values selected in the current interaction and leaves every other configured role unchanged.

## Interactive component policy

| Surface | Enforcement |
|---|---|
| Temporary voice home/settings buttons | View `interaction_check` validates the room owner |
| Temporary voice user-select menu | Its own view check and callback validate the same owner |
| Rename/limit modals | `on_submit` validates the room owner again |
| Temporary voice channel mutations | `owned_channel` revalidates owner identity and channel existence |
| Poll voting controls | Any guild member may vote; poll state and guild association are checked. The upsert stores one current vote per user and permits changing it before close. Poll embeds show creator and schedule; closed polls include the winner or a tie |
| Role-panel selects | Any member can select one or more configured roles; each selected role is toggled (added if absent, removed if present). Unselected roles are untouched. Discord hierarchy and bot permissions still apply |

A view-level check is not assumed to protect a separate view or modal. Each independently invokable callback checks authorization before doing work.

## Global operations

Application Owner authorization is deliberately separate. Restart and shutdown can affect every guild and therefore must never be exposed to a server owner as a local management privilege. A future guild-scoped "restart my integration" operation would need to be implemented as a separate, non-process operation rather than weakening the global check.

The permission unit tests use actor IDs 100 (Guild Owner), 200 (Application Owner), 300 (Guild Administrator), and 400 (ordinary member), and cover missing guild context and the temporary voice interactive surfaces.

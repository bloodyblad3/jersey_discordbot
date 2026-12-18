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
| `/admin` | Guild Owner or Guild Administrator | Private settings panel for Reminders, Polls, Audit Logs, Voice and Roles; actions recheck section-specific permissions |
| `/bot ping` | Guild Owner | Current guild only |
| `/bot status` | Guild Owner | Current guild-scoped status; does not disclose other guilds' counts |
| `/bot restart` | Discord Application Owner | Whole process; callable from a guild or DM; never granted to Guild Owners or Guild Administrators |
| `/bot shutdown` | Discord Application Owner | Whole process; callable from a guild or DM; never granted to Guild Owners or Guild Administrators |
| `/voice panel` | Any guild member | Personal room controls; callbacks validate the room owner |
| `/reddit` | Guild Owner or Guild Administrator | Manage Reddit feeds and filters for the current guild |
| `/embeds create` | Guild Owner or Guild Administrator | Creates and publishes an Embed |
| `/embeds edit` | Guild Owner or Guild Administrator | Edits an Embed published by this bot |
| `/embeds image` | Guild Owner or Guild Administrator | Publishes an image without an Embed |
| `/news` | Guild Owner or Guild Administrator | Manage official Game News sources for the current guild |
| `/roles` | Guild Owner or Guild Administrator | Manage game-role panels for the current guild |
| `/poll` | Any guild member | Opens the private poll panel; server management controls are enabled only for administrators |
| `/remind` | Any guild member | Opens the private planner for personal notes, timers, reminders and events |

No prefix-command or context-menu administration surface is registered in the current command tree. The slash-command tree exposes `/admin`, `/poll` and `/remind` as panel entry points; poll and planner management actions are available inside their respective private panels. Voice setup and join-role/manual role assignment are available only through `/admin`. Legacy reminder records remain separate from `planner_items`. User-facing poll voting and role-panel selections remain available to ordinary members by design; the role dropdown toggles only values selected in the current interaction and leaves every other configured role unchanged.

## Interactive component policy

| Surface | Enforcement |
|---|---|
| Admin panel controls | View `interaction_check` validates the invoking Guild Owner/Administrator and applies Voice/Roles policy checks before administrative actions |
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

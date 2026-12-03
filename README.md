# Jersey Discord Bot

Jersey публикует отфильтрованные новости из выбранных subreddit’ов, оформляет
сообщения в фирменном стиле и помогает управлять ролями и каналами Discord.
В проекте сохранены исходные возможности: Reddit-ленты, красные embed-карточки,
роли за реакции, приватные каналы и мини-админ-команды.

## Возможности

- Получение новых публикаций из настроенных subreddit’ов через существующий
  Redlisten RSS/Atom bridge.
- Фильтрация по исходному набору ключевых слов в заголовке (`patch`, `update`,
  `hotfix`, `version`, `announcement`, `notes`, `balance`, `nerf`,
  `buff`, `dlc` и др.).
- Публикация в назначенный канал сервера с красной embed-палитрой Jersey.
- Настраиваемые embed-сообщения, роли за реакции и ручная выдача ролей.
- Создание приватных текстовых каналов для выбранной роли.
- Команды владельца `/status`, `/shutdown` и `/restart`.
- Независимый RSS/Atom parser, очередь Reddit-публикаций и постоянное состояние.

## Архитектура

```text
src/jersey/
├── bot.py                 # Discord client, setup_hook, extensions, app commands
├── main.py                # application entry point
├── config.py              # environment settings and validation
├── database.py            # async SQLModel session lifecycle
├── models.py              # feed, reaction-role and delivery records
├── cogs/                  # admin, reaction roles, slash commands, Reddit scheduler
├── parsers/rss.py         # transport-independent RSS/Atom normalization + async HTTP
├── reddit_parser/         # standalone CLI; no Discord imports
│   ├── client.py          # Redlisten combined RSS request and keyword filtering
│   ├── state.py           # SQLite queue, cursor, HTTP cache and leases
│   └── cli.py             # JSON stdin/stdout contract
├── services/process.py    # safe async child-process adapter
├── logging_config.py      # centralized logging and optional Sentry
└── utils/embeds.py        # Jersey Embed presentation
```

Discord code is isolated from the parser. The bot launches
`python -m jersey.reddit_parser` with `asyncio.create_subprocess_exec`,
validates the exit code and JSON response, and handles stdout/stderr separately.
The parser does not import `discord.py`, create embeds or send messages.

See [docs/architecture.md](docs/architecture.md) for the process protocol,
queue states, persistence and failure recovery.

## Requirements

- Python 3.12 or newer.
- [uv](https://docs.astral.sh/uv/) for the virtual environment and dependencies.
- A Discord application and bot token.
- A free Redlisten key for the Reddit RSS bridge.

## Installation

```bash
git clone https://github.com/bloodyblad3/jersey_discordbot.git
cd jersey_discordbot
git switch dev

# Install uv using the official instructions for your platform:
# https://docs.astral.sh/uv/getting-started/installation/

uv sync --locked --all-groups
cp .env.example .env
```

Edit `.env` and set at least `DISCORD_TOKEN` and `REDLISTEN_KEY`.
The committed `uv.lock` pins the full dependency graph. `uv sync --locked`
installs that exact resolution and fails rather than silently changing it.
When dependencies change, run `uv lock`, review the resulting diff, and commit
both `pyproject.toml` and `uv.lock` together.

## Configuration

| Variable | Required | Description |
| --- | --- | --- |
| `DISCORD_TOKEN` | Yes | Bot token from Discord Developer Portal |
| `DISCORD_GUILD_ID` | No | Guild for fast guild-scoped slash-command sync and initial feed seeding |
| `REDLISTEN_KEY` | Yes for Reddit | Key for the Redlisten RSS/Atom bridge |
| `REDDIT_FEEDS_JSON` | No | Initial feed definitions inserted if they do not exist in the database |
| `DATABASE_URL` | No | SQLModel database URL; defaults to local SQLite |
| `REDDIT_STATE_DB` | No | Standalone parser's persistent SQLite state file |
| `SENTRY_DSN` | No | Enables Sentry telemetry when configured |
| `LOG_LEVEL` | No | Standard Python log level; defaults to `INFO` |

Example initial feeds:

```dotenv
REDDIT_FEEDS_JSON='[
  {"subreddit":"DotA2","channel_id":111111111111111111}
]'
```

The bot retains feeds already stored in `jersey.db`. The JSON setting is used
to seed missing feed records and does not overwrite existing destinations.
Do not commit `.env` or paste credentials into issue reports.

### Discord setup and permissions

1. Create an application and bot in the Discord Developer Portal.
2. Invite it with the `bot` and `applications.commands` OAuth scopes.
3. Grant the permissions required by configured features: View Channels,
   Send Messages, Embed Links, Read Message History, Add Reactions, Manage
   Roles and Manage Channels. Keep the bot's highest role above roles it assigns.
4. Set `DISCORD_TOKEN` in `.env`. Configure the Reddit channel using
   `/setup_reddit` or `REDDIT_FEEDS_JSON`.

Only the non-privileged Guilds and Guild Reactions Gateway intents are enabled.
Message Content and the privileged Members intent are not requested.

## Running the bot

```bash
uv run python -m jersey
```

The existing commands are available as slash commands:

| Command | Purpose |
| --- | --- |
| `/setup_reddit` | Add or change a subreddit destination |
| `/list_reddit_feeds` | Show configured feeds |
| `/remove_reddit` | Remove a feed |
| `/create_reaction_roles` | Create a role-reaction message |
| `/add_reaction_role` | Map an emoji to a role |
| `/list_reaction_roles` | Show mappings for a message |
| `/remove_reaction_role` | Remove an emoji-role mapping |
| `/create_private_channel` | Create a role-restricted text channel |
| `/give_role` | Assign a role manually |
| `/status` | Owner-only bot and host status |
| `/shutdown` | Owner-only graceful shutdown |
| `/restart` | Owner-only process restart |
| `/ping` | Owner-only Discord latency check |
| `/help` | Owner-only command reference |
| `/reddit_status` | Local RSS usage and queue dashboard; makes no provider request |
| `/reaction_roles` | Overview of configured reaction-role messages |
| `/remove_reaction_role_message` | Remove a message configuration without deleting the Discord message |\n| `/edit_reaction_role` | Change the role mapped to an existing emoji |

## Reddit RSS parser and monthly quota

The Reddit Cog starts its task after Discord is ready and polls every **47
minutes**. All configured communities are combined into one RSS request per
cycle. The free Redlisten tier currently allows 1,000 requests per calendar
month; the parser enforces a hard cap of 950 requests per UTC month, preserving
a 50-request reserve. The counter is persisted in the parser SQLite database
and resets automatically by UTC calendar month. On each cycle:

1. The bot serializes configured feed IDs and channels as JSON.
2. A separate Python process fetches one combined Redlisten RSS endpoint for all configured subreddits.
3. The parser normalizes records, applies the original title keyword filter and
   stores new posts in its SQLite queue.
4. The parser returns only leased, structured post records over stdout.
5. The bot builds Jersey embeds and sends them to configured channels.
6. Successful and already-recorded deliveries are acknowledged; temporary
   Discord failures are released for retry.

The parser has its own CLI and can be invoked manually with JSON on stdin:

```bash
echo '{"feeds":[]}' | uv run python -m jersey.reddit_parser fetch
```

Operations are `fetch`, `ack` and `release`. The protocol is documented in
[docs/architecture.md](docs/architecture.md). Parser diagnostics go to stderr;
stdout is reserved for machine-readable JSON.

## RSS/Atom parser

`jersey.parsers.rss` accepts RSS and Atom, normalizes missing fields and image
metadata, and is independent of Discord. Its async HTTP helper supports request
timeouts, bounded response sizes and concurrency, exponential retry, ETag and
Last-Modified conditional requests. The current application consumes a combined Redlisten RSS/Atom endpoint. The
provider key is never written to logs. No Reddit Developer API app or Reddit
OAuth credentials are required.

## Storage and upgrades

The existing `jersey.db` database and its `reddit_feeds` and
`reaction_role_messages` tables remain in use. The refactor creates an
additional `reddit_deliveries` table without rewriting existing rows. Parser
cursors, HTTP validators and its pending/sent queue are stored separately in
`data/reddit_state.sqlite3`.

Back up `jersey.db` and `data/` before upgrading. Do not delete either file
to reset the bot unless you intentionally want to discard delivery history.

## Docker

```bash
cp .env.example .env
# Edit .env first
docker compose up --build -d
docker compose logs -f bot
```

The compose file persists the application database and parser state directory
on the host. Keep both mounts (`./jersey.db` and `./data`) when deploying or
recreating the container; losing either database can discard feed/role settings
or parser cursors, delivery history and monthly request accounting. Keep `.env`
outside version control. The bot is intended for a single owner; owner-only
operational commands validate the configured Discord application owner at runtime.
Administrative server commands also perform runtime permission checks because
Discord command visibility settings can be overridden by server administrators.
Role assignment additionally checks the bot and invoking member role hierarchy.

## Tests and developer workflow

```bash
uv sync --locked --all-groups
uv run pytest --cov=jersey --cov-report=term-missing
uv run ruff check .
uv run ruff format --check .
uv run basedpyright
uv run pip-audit
uv run bandit -r src/jersey
uv run pre-commit install
uv run pre-commit run --all-files
```

Tests use local fixtures and stub child processes. They do not require Discord
tokens, Reddit credentials or real Discord message sends.

Changes are developed on `dev`. GitHub Actions runs lint, formatting, static
typing, tests, dependency auditing and Bandit on pushes and pull requests to
that branch. Dependabot checks uv and GitHub Actions dependencies weekly.

## Extending the project

- Add Discord-facing features as a Cog under `src/jersey/cogs/`.
- Put application orchestration and integrations in `services/`.
- Add transport-independent feed normalization to `parsers/`.
- Keep Reddit acquisition and filtering in `reddit_parser/`; do not import
  Discord modules there.
- Put durable schema changes in `models.py` and include migration/backward
  compatibility coverage when changing existing tables.
- Add fixture-based tests under `tests/` for every new independent component.

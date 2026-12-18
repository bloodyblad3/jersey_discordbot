# Jersey Discord Bot

[🇷🇺 Русский](README.md) | [🇬🇧 English](README.en.md)

> **Gaming news without the noise. Community tools in one Discord bot.**

Jersey is a Discord bot for gaming communities. It collects Reddit posts and official game news from Steam and Epic Games, provides self-service game-role panels, runs polls, schedules reminders and timers, creates temporary voice rooms, and offers an interactive server administration panel.

The project is built with Python and discord.py. The Discord Gateway, user interfaces, and message delivery are separated from the news parsers: Reddit and Game News run as independent child processes. Settings and user data are stored in SQLite, and the main database schema is managed with Alembic.

## How Jersey looks in Discord

The preview below demonstrates the visual style used for news posts, polls, and self-service game-role panels.

![](docs/images/jersey-discord-preview.png)

## Contents

- [Features](#features)
- [Discord commands and permissions](#discord-commands-and-permissions)
- [How the subsystems work](#how-the-subsystems-work)
- [Project architecture](#project-architecture)
- [Requirements](#requirements)
- [Discord application setup](#discord-application-setup)
- [Environment configuration](#environment-configuration)
- [Installation and startup](#installation-and-startup)
- [Databases and migrations](#databases-and-migrations)
- [Backup and restore](#backup-and-restore)
- [Updating](#updating)
- [Development and checks](#development-and-checks)
- [Documentation](#documentation)
- [Limitations and known behavior](#limitations-and-known-behavior)
- [Support](#support)

## Features

| Subsystem | Capabilities |
| --- | --- |
| **Reddit News** | Multiple subreddits per server, semantic and flair-based filtering, delivery queue, statistics, decision log, and configuration panel |
| **Game News** | Steam News by AppID and Fortnite News through Epic Games; independent parser, scheduling, deduplication, embeds, pinning, and role mentions as replies |
| **Roles** | Self-service game-role panels; select multiple roles; selecting an already assigned role removes it without changing other roles |
| **Embed builder** | Create, edit, and publish embeds; publish images without embeds; branded colors and configurable icon sources |
| **Polls** | 2–10 options, single or multiple choice, vote changes, result viewing, early close, and automatic close |
| **Planner** | Private notes, countdown timers, reminders and events, recurrence, advance notifications, and delivery by DM and/or a configured channel |
| **Temporary voice rooms** | Create a personal room, rename it, set a user limit, lock it, manage member access, transfer ownership, and delete it automatically |
| **/admin** | One panel for reminder, poll, and audit-log channels, temporary voice rooms, join roles, and manual role assignment |
| **Operations** | Local backups of both SQLite databases, Discord audit events in a configured channel, healthcheck, logging, optional Sentry integration, graceful shutdown, and status commands |

## Discord commands and permissions

Commands are registered as slash commands. Actual authorization is checked in Python; Discord's `default_permissions` is only an additional interface hint.

| Command | Purpose | Access |
| --- | --- | --- |
| **/help** | Help tailored to the current user's permissions | All members |
| **/admin** | Reminders, Polls, Audit Logs, Voice, and Roles administration panel | Server owner or administrator |
| **/reddit** | Reddit sources, filters, flair, statistics, and diagnostics | Server owner or administrator |
| **/news** | Official game-news configuration panel | Server owner or administrator |
| **/roles** | Create and manage game-role embed panels | Server owner or administrator |
| **/embeds create** | Create an embed and publish it to a selected channel | Server owner or administrator |
| **/embeds edit** | Edit an embed message published by the bot | Server owner or administrator |
| **/embeds image** | Publish an image as the bot without an embed | Server owner or administrator |
| **/poll** | Open the member poll panel | All members; channel is configured in /admin |
| **/remind** | Open the private planner | All members; channel is configured in /admin |
| **/voice panel** | Open the member's temporary voice-room panel | All members |
| **/bot ping** | Check Discord latency | Server owner |
| **/bot status** | View subsystem and local-storage status for the current server | Server owner |
| **/bot restart** | Restart the entire Jersey process | Discord application owner |
| **/bot shutdown** | Stop the entire Jersey process | Discord application owner |

**Two different owners:** the owner of a Discord server and the owner of the Discord application are different people. A server owner and members with the Administrator permission can manage settings only for their own server. Restart and shutdown affect the entire bot process, so they are restricted to the Discord application owner.

Detailed permission matrix: [docs/permissions.md](docs/permissions.md).

## How the subsystems work

### 1. Reddit News

**Data source.** Jersey retrieves Reddit RSS through Redlisten. The parser requires `REDLISTEN_KEY`; a Reddit OAuth application is not needed.

**Processing flow:**

1. The Discord Cog collects enabled Reddit sources and sends a job to the separate process `python -m jersey.parsers.reddit`.
2. The parser builds a combined RSS request for multiple subreddits, then downloads and parses RSS/Atom.
3. New posts are normalized and classified with local heuristics based on their title, description, gaming context, author, and categories.
4. Two independent admission rules are evaluated: semantic classification and the source's allowed flair. A post may enter the queue when either route accepts it.
5. Posts are stored in a separate SQLite queue. Queue items receive a lease so concurrent attempts cannot deliver the same item at the same time.
6. The Discord bot builds an embed and publishes the post to the source channel. After successful delivery it acknowledges the parser (`ack`); on a temporary error it releases the item for another attempt (`release`).
7. The main database also stores a Discord delivery ledger to reduce duplicate posts if a queue acknowledgement is lost.

The classifier distinguishes news, announcements, updates, patch notes, leaks, datamines, in-game discoveries, future content, and other post types. A keyword or RSS tag alone is not enough for semantic admission: the actual details are evaluated. Memes, questions, fan art, and other posts without informational value are usually filtered out. This is text-based heuristic classification, not visual image recognition.

**The `/reddit` panel provides:**

- Add, enable, disable, and remove subreddits.
- Select a destination channel for each source.
- Configure categories and flair separately for each source.
- Review and bulk-toggle flair, or restore recommended settings.
- View statistics, decision history, and RSS diagnostics.
- Force a check, test classification, and test delivery.

The classification test does not publish a post. The delivery test checks whether a message can be sent to Discord. Queue state, cursors, HTTP cache, and monthly request usage are stored in `REDDIT_STATE_DB`. The active queue is limited by `REDDIT_QUEUE_MAX_PENDING`; when the limit is reached, new RSS requests pause while already queued items continue processing. The parser has a built-in monthly limit of 950 requests.

Daily maintenance removes old sent/failed queue items according to parser rules and limits the `reddit_deliveries` ledger to the latest 500 deliveries per subreddit and server. This helps control local storage growth but does not replace backups.

### 2. Game News — Steam and Epic Games

Game News does not use Reddit, Redlisten, or the Reddit classifier. Its parser runs separately with `python -m jersey.parsers.game_news fetch`.

**Supported sources:**

- **Steam:** Steam News API; the game is identified by its numeric AppID.
- **Epic Games / Fortnite:** public data from the Fortnite News page. The locale is configured with `FORTNITE_NEWS_LOCALE`. If the main endpoint is unavailable, the parser can use the fallback RSS feed configured through `FORTNITE_NEWS_RSS_URL`.

**Publishing flow:**

1. An administrator adds a source through `/news`, selects a channel, and optionally chooses a notification role.
2. The scheduler checks every minute whether a source is due. Regular checks are scheduled every 4 hours; an additional daily check runs at 03:15 Moscow time.
3. The parser retrieves articles and normalizes them into a common format: ID, title, description, timestamp, URL, category, and the article's image.
4. The Discord Cog compares articles with the delivery ledger and skips already published items.
5. The bot publishes an embed to the configured channel and attempts to pin the message.
6. If a notification role is configured and pinning succeeds, the bot sends a separate role mention as a reply to the news message. No reply is sent when no role is configured or pinning fails.

For a new Steam source, the initial import is limited to the latest available historical article rather than the entire history. An error in one source should not stop the others from being processed.

**The `/news` panel** supports adding and removing sources, enabling/disabling them, changing the channel and role, browsing the source list, diagnostics, and forced checks. For Fortnite, select the Epic provider; a Steam AppID is not required. The supported game name is Fortnite.

**Fortnite limitation:** the Epic website endpoint is not a documented public API with a stability guarantee. The default fallback feed is maintained by a third-party Fortnite News site, not Epic Games. If both sources are unavailable, Steam continues operating independently.

### 3. Game roles and Embed builder

The `/roles` command opens a panel for creating and configuring game-role messages. Role lists and published panels are stored in `game_role_panels`, so persistent UI is restored after a restart.

**Role selection behavior:** a member can select multiple entries in one action. Each selected role is toggled independently: an already assigned role is removed, and a missing role is added. Roles not selected in the current action are left unchanged. Before making a change, Jersey checks that the role is available, the bot has permission, and Discord's role hierarchy allows the operation.

The management panel can add and remove roles, rename the labels shown to members, and update a published panel. The automatic role assigned when a member joins is stored separately in `guild_join_roles` and configured in the Roles section of `/admin`. Manual role assignment to a member is also available in `/admin`.

**Embed commands:**

- `/embeds create` — publish a new embed with a title, description, URL, color, author, icons, footer, image, thumbnail, JSON fields, timestamp, and additional message text outside the embed.
- `/embeds edit` — edit a bot message; omitted parameters are preserved, while an empty description can clear the existing description.
- `/embeds image` — publish an image without an embed.

The color autocomplete includes Jersey brand presets and Discord Blurple; a custom HEX value is also supported. For author and footer icons, choose the bot avatar, server icon, a custom URL, or no icon. If the server has no icon, it is simply omitted. Custom URLs must be full HTTP(S) URLs.

### 4. Polls — /poll

A poll is created through the private, step-by-step `/poll` panel: enter the question and options, configure settings, preview, and publish. The poll channel is set by an administrator in `/admin`; the command is intended to be used in that channel.

- 2 to 10 unique options.
- Single-choice or multiple-choice voting.
- Members can change their vote until the poll closes.
- Duration: 1 to 720 hours; in the administrative workflow, 0 means no automatic deadline.
- The embed displays results, participant and vote counts, creator, creation time, closing time, and status.
- After closing, the embed displays the winner or a tie.
- The poll creator or a server administrator can close it early.
- Automatic closing is checked every 30 seconds.

Votes are stored with user IDs in the `poll_votes` table. Each user has one current vote record per poll; voting again updates that record. Therefore, strict anonymity is not claimed. The member panel shows the user's own polls. The administrative section lets an administrator select server polls, view results, and close them.

### 5. Planner — /remind

The `/remind` command opens a private panel with three options:

- **Reminder / event:** a one-time or recurring notification at a specified date and time, optionally with an advance notification.
- **Timer:** a countdown for a specified duration; a notification is sent when it ends. It can automatically restart.
- **Note:** a private entry without scheduled automatic delivery.

Time is entered with a selected time zone. The planner supports relative expressions and explicit dates/times. Recurrence can be one-time, interval-based, or calendar-based. A reminder can include an advance notification before its main due time.

**Delivery methods:** DM, the configured server channel, or both. The server reminder channel is set in `/admin`; users cannot choose an arbitrary channel when server delivery is selected. The `planner_items` table tracks channel and DM delivery separately so a retry does not resend the part that was already delivered.

The planner checks due items every 30 seconds. A lease with a token and expiration time prevents concurrent delivery. After a temporary error, a task receives a limited retry with a delay; expired leases can be recovered after a restart. One-time completed entries are marked as completed, while recurring entries calculate their next occurrence.

The personal list supports viewing, editing, enabling/disabling, stopping/restarting a timer, and deleting entries. The preview shows the final notification embed rather than the settings screen. For an actual ping, the user mention is placed in the Discord message content; Discord displays regular message content before the embed, not after it.

Legacy commands and the `reminders` table are also retained for compatibility with older reminders. The new planner stores its entries separately in `planner_items`.

### 6. Temporary voice rooms

An administrator configures the category and default member limit in the Voice section of `/admin`. A member uses `/voice panel` to create a room and manage their own room.

The room owner can:

- Rename the room.
- Change the member limit.
- Lock or unlock access.
- Allow or deny access to a specific member.
- Review the list of members with individual access.

User preferences are stored in `voice_preferences`. Created-room details and ownership are stored in `temporary_voice_rooms`. If the owner leaves, management permissions are transferred to a remaining member. Empty rooms are deleted after approximately one minute; the background check runs every 60 seconds. Room creation operations are serialized so concurrent events do not create multiple rooms for the same member.

### 7. Administration panel — /admin

`/admin` is a unified server panel for the server owner and members with the Administrator permission. Its main sections are:

- **Reminders:** set or clear the server reminder channel.
- **Polls:** set or clear the poll channel.
- **Voice:** select the temporary-room category and default member limit.
- **Roles:** configure the automatic join role, add/remove it, and assign a role to a selected member.

Settings are saved automatically after each action. The panel displays the current server configuration. Permissions are checked both when the panel is opened and inside interactive component handlers.

## Project architecture

~~~text
jersey_discordbot/
├── .github/
│   └── workflows/              # CI, integration checks, uv lock
├── docs/                       # Architecture, permissions, backup/restore, secrets
├── migrations/
│   └── versions/               # Alembic revisions 0001–0014
├── scripts/                    # Integration smoke checks
├── src/jersey/
│   ├── cogs/                   # Discord UI, slash commands, and Gateway events
│   │   └── commands/           # Owner, Reddit, and Roles/Embeds commands
│   ├── parsers/
│   │   ├── reddit/             # Independent Reddit RSS parser
│   │   ├── game_news/          # Independent Steam/Epic parser
│   │   └── rss.py              # Shared RSS/Atom HTTP and parsing utilities
│   ├── services/               # Child-process management and background services
│   ├── utils/                  # Embed, JSON, and subreddit helpers
│   ├── backup.py               # SQLite backup and restore
│   ├── bot.py                  # Discord Bot, extensions, startup/shutdown
│   ├── config.py               # Pydantic Settings and environment variables
│   ├── database.py             # SQLAlchemy engine, sessions, Alembic startup
│   ├── healthcheck.py          # Process and database health checks
│   ├── models.py               # SQLModel models
│   └── main.py                 # Entry point
├── tests/                      # Unit, DB, parser, UI, and integration preflight tests
├── .env.example
├── alembic.ini
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── requirements.txt
└── uv.lock
~~~

**Process boundaries:**

- The Discord process handles the Gateway, slash commands, interactive components, server events, and publishing.
- The Reddit parser retrieves RSS and maintains its own queue/cursor in a separate SQLite database.
- The Game News parser retrieves and normalizes Steam/Epic articles; its delivery state is stored in the main database.
- Child processes exchange structured JSON with the bot over stdin/stdout; diagnostics are written to stderr. Parsers do not import discord.py.

## Requirements

- Python **3.12+**.
- [uv](https://docs.astral.sh/uv/) — recommended environment and dependency manager.
- A Discord Application and Bot from the [Discord Developer Portal](https://discord.com/developers/applications).
- A Redlisten API key — Reddit News only.
- Docker Engine and Docker Compose — container deployment only.

Main dependencies are defined in `pyproject.toml`: discord.py `>=2.7.1,<3`, aiohttp, feedparser, SQLModel, SQLAlchemy asyncio, Alembic, aiosqlite, and pydantic-settings.

## Discord application setup

1. Create an application in the Discord Developer Portal and add a Bot.
2. Copy the token to `DISCORD_TOKEN`.
3. Enable **Server Members Intent** (Bot → Privileged Gateway Intents), because the bot handles member joins and automatic join roles.
4. Invite the bot with the `bot` and `applications.commands` scopes.
5. Grant only the permissions the bot needs:

| Permission | Purpose |
| --- | --- |
| View Channels | View channels and the temporary-room category |
| Send Messages | Publish news, polls, and replies |
| Embed Links | Send embeds |
| Attach Files | Send files/attachments when needed |
| Read Message History | Retrieve messages by ID and update published messages |
| Manage Messages | Pin Game News posts |
| Manage Roles | Assign and remove roles |
| Manage Channels | Create, rename, and delete temporary rooms |
| Move Members | Move a user into a created room |
| Connect / View Channel | Work with voice channels |

The bot's highest role must be above the roles Jersey manages. For temporary rooms, also verify that the bot can access the selected category and voice channels.

## Environment configuration

Copy the example file:

~~~bash
cp .env.example .env
~~~

The full template is shown below. Only `DISCORD_TOKEN` is required to start the bot; `REDLISTEN_KEY` is required when Reddit News is enabled. Other parameters have defaults.

~~~dotenv
# Discord
DISCORD_TOKEN=YOUR_DISCORD_BOT_TOKEN
DISCORD_GUILD_ID=

# Reddit / Redlisten
REDLISTEN_KEY=YOUR_REDLISTEN_KEY
REDDIT_FEEDS_JSON=[]
REDDIT_POLL_INTERVAL_MINUTES=46
REDDIT_QUEUE_MAX_PENDING=5000
REDDIT_PARSER_TIMEOUT_SECONDS=120

# Databases
DATABASE_URL=sqlite+aiosqlite:///./data/jersey.db
REDDIT_STATE_DB=./data/reddit_state.sqlite3

# Local backups (both SQLite databases; no cloud storage)
BACKUP_DIRECTORY=./backups
BACKUP_INTERVAL_HOURS=24
BACKUP_RETENTION_COUNT=14
BACKUP_MAX_SIZE_MB=64

# Game News
GAME_NEWS_PARSER_TIMEOUT_SECONDS=90
FORTNITE_NEWS_LOCALE=en-US
# FORTNITE_NEWS_RSS_URL=https://fortnitenews.com/rss/

# Optional monitoring and logs
SENTRY_DSN=
LOG_LEVEL=INFO
~~~

### Environment variables

| Variable | Default | Required / purpose |
| --- | --- | --- |
| `DISCORD_TOKEN` | — | **Required.** Discord bot token |
| `DISCORD_GUILD_ID` | empty | Optional. Server ID for fast guild-scoped command sync and initial Reddit feed import |
| `REDLISTEN_KEY` | empty | Required only for the Reddit RSS parser |
| `REDDIT_FEEDS_JSON` | `[]` | JSON array of initial subreddits and Discord channel IDs; used when `DISCORD_GUILD_ID` is set |
| `DATABASE_URL` | `sqlite+aiosqlite:///./data/jersey.db` | Main database URL. The backup utility supports file-backed SQLite |
| `REDDIT_STATE_DB` | `data/reddit_state.sqlite3` | Path to the separate Reddit state database |
| `REDDIT_POLL_INTERVAL_MINUTES` | `46` | Scheduled Reddit polling interval, in minutes |
| `REDDIT_QUEUE_MAX_PENDING` | `5000` | Maximum active queue items before new RSS requests are paused |
| `REDDIT_PARSER_TIMEOUT_SECONDS` | `120` | Timeout for the Reddit child process |
| `GAME_NEWS_PARSER_TIMEOUT_SECONDS` | `90` | Timeout for the Game News child process |
| `FORTNITE_NEWS_LOCALE` | `en-US` | Fortnite News locale |
| `FORTNITE_NEWS_RSS_URL` | Built-in fallback URL | Optional alternative Fortnite RSS feed |
| `BACKUP_DIRECTORY` | `backups` | Directory for local backup sets |
| `BACKUP_INTERVAL_HOURS` | `24` | Automatic backup interval |
| `BACKUP_RETENTION_COUNT` | `14` | Maximum number of full backup sets to retain |
| `BACKUP_MAX_SIZE_MB` | `64` | Total backup-set size limit |
| `SENTRY_DSN` | empty | Optional Sentry DSN |
| `LOG_LEVEL` | `INFO` | Logging level |

**Example initial Reddit feeds** (the JSON must be a single line in `.env`):

~~~dotenv
DISCORD_GUILD_ID=111111111111111111
REDDIT_FEEDS_JSON='[{"subreddit":"DotA2","channel_id":111111111111111111},{"subreddit":"DeadlockTheGame","channel_id":222222222222222222}]'
~~~

After the initial import, Reddit sources can be managed through `/reddit`; the database remains the persistent configuration store. If `DISCORD_GUILD_ID` is not set, feeds from `REDDIT_FEEDS_JSON` are not imported.

**Important:** never commit a real `.env` file, tokens, keys, or private URLs. The `.env` file should already be excluded through `.gitignore`.

## Installation and startup

### Locally with uv

~~~bash
git clone https://github.com/bloodyblad3/jersey_discordbot.git
cd jersey_discordbot
# Install uv: https://docs.astral.sh/uv/getting-started/installation/
cp .env.example .env
# Set DISCORD_TOKEN and the integrations you need
uv sync --locked --all-groups
uv run python -m jersey
~~~

### With Docker Compose

~~~bash
cp .env.example .env
# Edit .env
docker compose up --build -d
docker compose logs -f bot
~~~

To stop:

~~~bash
docker compose down
~~~

Compose stores data in the host directories `./data` and `./backups`. Do not delete these directories when updating or recreating the container. The container runs as an unprivileged user, has a healthcheck, and rotates logs. The healthcheck verifies the Jersey process and SQLite state, but does not guarantee Discord Gateway availability.

## Databases and migrations

Jersey uses two local SQLite databases:

| Database | Contents |
| --- | --- |
| `data/jersey.db` | Server settings, channels, Reddit delivery ledger, roles, panels, polls and votes, legacy reminders, planner items, temporary rooms, Game News sources and delivery ledger |
| `data/reddit_state.sqlite3` | RSS cursors/cache, Reddit queue, leases, monthly request usage, and separate parser state |

The main database is managed by Alembic. Startup runs `alembic upgrade head`; the current migration sequence is `0001`–`0014`. If an unknown or partially modified legacy schema is detected, the application stops the migration instead of automatically deleting or recreating user data. SQLite foreign keys are enabled; WAL is enabled for the file-backed database.

Do not manually delete `alembic_version`, tables, or the `-wal` / `-shm` files of a running process. Back up both databases before a schema update.

## Backup and restore

Backups are stored **locally on the same hosting machine**. Google Drive and other cloud storage are not used.

After the databases are initialized, the bot creates a backup set immediately and repeats the operation every 24 hours (values can be changed in `.env`). A set contains both databases and `manifest.json`. Backups use the SQLite Online Backup API, then run `PRAGMA integrity_check`. A set is published atomically; older complete sets are removed according to the count and total-size limits. By default, up to 14 sets and 64 MB in total are retained. If a new backup would exceed the limit, it is not created and existing verified sets are not deleted.

To manually back up both databases:

~~~bash
uv run python -m jersey.backup backup-all
~~~

Restore only after the bot has been fully stopped. Example for the main database:

~~~bash
uv run python -m jersey.backup restore backups/jersey-YYYYMMDDTHHMMSSffffffZ/jersey.db --target data/jersey.db --pre-restore-directory backups/pre-restore --offline-confirmed
~~~

To restore Reddit state, provide the `reddit_state.sqlite3` file and target path `data/reddit_state.sqlite3`. Before replacing an existing database, the utility creates a verified pre-restore copy of the current database. Never run a restore while the bot is running.

Detailed guide: [docs/backup-restore.md](docs/backup-restore.md).

**Limitation:** a local backup protects against logical errors and failed updates, but not the loss of the entire disk or hosting account. Monitor available hosting storage; the default 64 MB backup limit does not remove the need to monitor total disk usage.

## Updating

Before updating:

1. Verify that the expected branch and commit are selected.
2. Create a fresh backup of both databases.
3. Stop the bot before restoring or performing manual database operations.
4. Update the code and dependencies.
5. Rebuild the container or restart the process.
6. Check logs, migrations, channels, news delivery, and scheduled entries.

With Docker Compose:

~~~bash
git pull
docker compose up -d --build bot
docker compose logs --tail=200 bot
~~~

Do not delete `data/` or `backups/` during an update.

## Development and checks

The project targets Python 3.12. Install all dependency groups with:

~~~bash
uv sync --locked --all-groups
~~~

Checks used by CI:

~~~bash
uv run ruff check .
uv run ruff format --check .
uv run basedpyright
uv run pytest --cov=jersey --cov-report=term-missing
uv run pip-audit
uv run bandit -r src/jersey -q
~~~

GitHub Actions runs CI on pushes and pull requests to `dev` and `main`. The workflow includes:

- Ruff linting and formatting checks.
- basedpyright.
- Unit and database tests.
- pip-audit and Bandit.
- Gitleaks against the current tree and repository history.
- Docker image build and Docker Compose validation.

Regular CI does not require a Discord token or Redlisten key. A separate integration smoke workflow is started manually and uses dedicated credentials; do not use the production bot for it. Details: [docs/github-secrets.md](docs/github-secrets.md).

Useful test areas: `tests/test_reddit_*`, `tests/test_game_news_*`, `tests/test_reminders.py`, `tests/test_polls.py`, `tests/test_admin.py`, `tests/test_temporary_voice.py`, `tests/test_database_migrations.py`, `tests/test_backup.py`, `tests/test_audit.py`, and `tests/test_keyed_lock.py`.

## Documentation

| File | Contents |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Discord application, parser architecture, JSON protocol, and queues |
| [docs/permissions.md](docs/permissions.md) | Server-owner, administrator, and application-owner permission checks |
| [docs/backup-restore.md](docs/backup-restore.md) | Local backup sets, limits, restore, and pre-restore workflow |
| [docs/audit-logs.md](docs/audit-logs.md) | Audit events, data-collection limits, Discord Intents, and channel setup |
| [docs/hosting-operations.md](docs/hosting-operations.md) | Verified Free-tier limits, backup checkpoints, restarts, and manual extensions |
| [docs/github-secrets.md](docs/github-secrets.md) | GitHub Secrets and manual integration smoke tests |
| [.env.example](.env.example) | Full configuration example |
| [CHANGELOG.md](CHANGELOG.md) | Release history and release notes (English only) |
| [pyproject.toml](pyproject.toml) | Dependencies, quality tools, and test configuration |

## Limitations and known behavior

- The Reddit classifier uses heuristics and text metadata; it is not an ML model and does not visually evaluate image contents.
- Redlisten availability depends on an external RSS bridge and its plan limits.
- Fortnite News uses an Epic website endpoint without a public stability guarantee; the fallback RSS feed is a third-party source.
- There is a small failure window between a successful Discord message send and recording the result in SQLite. Queues, leases, and the delivery ledger reduce duplicate-delivery risk, but distributed exactly-once delivery through the Discord API is not guaranteed.
- Poll votes are associated with user IDs in the database; cryptographic or administrator-proof anonymity is not promised.
- A Discord user mention must be placed in the normal message content. Discord displays content before the embed; the API does not allow a working ping after an embed in the same message.
- Backups are stored on the same disk as the application and do not protect against total hosting loss.

## Support

Report a bug or suggest an improvement through [GitHub Issues](https://github.com/bloodyblad3/jersey_discordbot/issues).

---

**Jersey — less noise, more important gaming news.**

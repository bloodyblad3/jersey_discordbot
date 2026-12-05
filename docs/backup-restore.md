# SQLite backup and restore

Jersey stores the main application database in SQLite and Reddit parser state in a separate SQLite file. Back up both databases before upgrades. The backup utility uses SQLite's online Backup API, so committed WAL pages are included in a consistent snapshot.

## Create a verified backup

From the repository root with the project's environment installed:

```bash
uv run python -m jersey.backup backup --source ./jersey.db --directory ./backups --retention-days 14
uv run python -m jersey.backup backup --source ./data/reddit_state.sqlite3 --directory ./backups/reddit --retention-days 14
```

The utility:
- creates a private backup directory (best-effort mode 0700) and files with mode 0600;
- writes to a temporary file and atomically installs the completed backup;
- runs `PRAGMA integrity_check` before accepting the backup;
- prunes old matching backups only after the new backup is verified;
- never deletes the source database.

Schedule these commands with host cron or systemd timers. For example, a daily host cron entry (adjust paths and user):

```cron
15 3 * * * cd /opt/jersey && /opt/jersey/.venv/bin/python -m jersey.backup backup --source /opt/jersey/jersey.db --directory /opt/jersey/backups
20 3 * * * cd /opt/jersey && /opt/jersey/.venv/bin/python -m jersey.backup backup --source /opt/jersey/data/reddit_state.sqlite3 --directory /opt/jersey/backups/reddit
```

Do not put backups in a public web root or commit them. Compose persists `./backups` on the host at `/app/backups` inside the container.

## Restore (offline only)

1. Stop the bot and every process that can open either SQLite database: `docker compose stop bot`.
2. Verify the selected backup exists and is from the intended timestamp.
3. Restore the main DB, explicitly confirming offline operation:

```bash
uv run python -m jersey.backup restore ./backups/jersey-YYYYMMDDTHHMMSSZ.sqlite3 --target ./jersey.db --pre-restore-directory ./backups/pre-restore --offline-confirmed
```

4. Restore the Reddit state database separately if needed, using its backup and target path.
5. Verify integrity and ownership, then start the bot: `docker compose up -d bot`.
6. Inspect logs and confirm the expected feeds, reminders, polls, and configuration are present.

When the target exists, restore first creates and verifies a pre-restore backup. It then verifies the supplied backup, checkpoints the old target WAL, and atomically replaces the database file. Restore refuses to run without `--offline-confirmed`. Never restore over a live production database.

## Deployment upgrade procedure

Before the first run with the non-root container, prepare the existing host bind mounts without deleting or replacing their contents. Confirm `jersey.db` is a regular file, then grant the container UID/GID 10001 access:

```bash
mkdir -p data backups
test -f jersey.db || touch jersey.db
sudo chown 10001:10001 jersey.db
sudo chown -R 10001:10001 data backups
chmod 600 jersey.db
chmod 700 data backups
```

Apply ownership changes only to the dedicated Jersey data paths; do not recursively change ownership of the repository. If the database file is elsewhere, adapt the Compose bind mount and commands consistently.

1. Take verified backups of both `jersey.db` and `data/reddit_state.sqlite3`.
2. Pull the intended revision and inspect the release notes.
3. Rebuild and restart: `docker compose up -d --build bot`.
4. Alembic migrations run during application startup before Cogs load. If schema preflight fails, do not delete `alembic_version` or manually stamp the database; stop and investigate using a copy.
5. Check `docker compose logs --tail=200 bot`, confirm migrations completed, then verify the bot's read-only status commands.
6. Preserve host bind mounts `./jersey.db`, `./data/`, and `./backups/` across container replacement.

Migrations are not run by this backup utility. This procedure does not authorize production migrations or restoration by an automated workflow.

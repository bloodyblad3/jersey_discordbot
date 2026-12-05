# SQLite backup and restore

Jersey stores the main application database in SQLite and Reddit parser state in a separate SQLite file. Back up both databases before upgrades. The backup utility uses SQLite's online Backup API, so committed WAL pages are included in a consistent snapshot.

## Create a verified backup

From the repository root with the project's environment installed:

```bash
docker compose exec -T bot uv run --no-sync python -m jersey.backup backup --directory /app/backups --retention-days 14
docker compose exec -T bot uv run --no-sync python -m jersey.backup backup --source /app/data/reddit_state.sqlite3 --directory /app/backups/reddit --retention-days 14
```

The utility:
- creates a private backup directory (best-effort mode 0700) and files with mode 0600;
- writes to a temporary file and atomically installs the completed backup;
- runs `PRAGMA integrity_check` before accepting the backup;
- prunes old matching backups only after the new backup is verified;
- never deletes the source database.

Schedule these commands with host cron or systemd timers. For example, a daily host cron entry (adjust paths and user):

```cron
15 3 * * * cd /opt/jersey && docker compose exec -T bot uv run --no-sync python -m jersey.backup backup --directory /app/backups
20 3 * * * cd /opt/jersey && docker compose exec -T bot uv run --no-sync python -m jersey.backup backup --source /app/data/reddit_state.sqlite3 --directory /app/backups/reddit
```

Do not put backups in a public web root or commit them. Compose persists `./backups` on the host at `/app/backups` inside the container.

## Restore (offline only)

1. Stop the bot and every process that can open either SQLite database: `docker compose stop bot`.
2. Verify the selected backup exists and is from the intended timestamp.
3. Restore the main DB, explicitly confirming offline operation:

```bash
docker compose run --rm --no-deps bot uv run --no-sync python -m jersey.backup restore /app/backups/jersey-YYYYMMDDTHHMMSSffffffZ.sqlite3 --target /app/data/jersey.db --pre-restore-directory /app/backups/pre-restore --offline-confirmed
```

4. Restore the Reddit state database separately if needed, using its backup and target path.
5. Verify integrity and ownership, then start the bot: `docker compose up -d bot`.
6. Inspect logs and confirm the expected feeds, reminders, polls, and configuration are present.

When the target exists, restore first creates and verifies a pre-restore backup. It then verifies the supplied backup, checkpoints the old target WAL, and atomically replaces the database file. Restore refuses to run without `--offline-confirmed`. Never restore over a live production database.

## Deployment upgrade procedure

Compose stores the main database at `./data/jersey.db` and the Reddit parser state at `./data/reddit_state.sqlite3`. Both live in the same host-mounted directory, so SQLite WAL and SHM sidecars persist across container replacement. Compose sets `DATABASE_URL=sqlite+aiosqlite:////app/data/jersey.db` explicitly; this overrides any `DATABASE_URL` value in `.env` for the Compose service.

For an existing installation that used the previous root-level `./jersey.db` bind mount, stop the bot and take a verified backup first. If `data/jersey.db` does not already exist, copy (do not move) the old file:

```bash
docker compose stop bot
mkdir -p data backups
test -f data/jersey.db || cp -p jersey.db data/jersey.db
sqlite3 data/jersey.db 'PRAGMA integrity_check;'
sudo chown -R 10001:10001 data backups
chmod 700 data backups
chmod 600 data/jersey.db
```

Do not overwrite an existing `data/jersey.db` automatically. If it exists, inspect both databases and decide which is authoritative before deployment. Keep the old `jersey.db` until the new deployment has been validated and a separate backup is verified.

Apply ownership changes only to the dedicated Jersey data paths; do not recursively change ownership of the repository. If you intentionally use a custom database URL, update the Compose `DATABASE_URL` and bind-mounted directory together so the SQLite WAL/SHM files remain persistent.

1. Take verified backups of both `data/jersey.db` and `data/reddit_state.sqlite3`.
2. Pull the intended revision and inspect the release notes.
3. Rebuild and restart: `docker compose up -d --build bot`.
4. Alembic migrations run during application startup before Cogs load. If schema preflight fails, do not delete `alembic_version` or manually stamp the database; stop and investigate using a copy.
5. Check `docker compose logs --tail=200 bot`, confirm migrations completed, then verify the bot's read-only status commands.
6. Preserve host bind mounts `./data/` and `./backups/` across container replacement. The container runs as UID/GID 10001, forwards termination signals, and uses `on-failure:5`: a clean `/bot shutdown` remains stopped, while a non-zero process failure is restarted up to five times. Its healthcheck verifies that the Jersey process is present and the configured SQLite database has an Alembic version row; it does not prove Discord Gateway connectivity.

Migrations are not run by this backup utility. This procedure does not authorize production migrations or restoration by an automated workflow.

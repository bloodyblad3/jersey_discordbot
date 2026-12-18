# Changelog

All notable changes to Jersey are documented in this file.

## [1.0.0] - 2026-12-18

The first stable release of Jersey Discord Bot.

### Core features

- Reddit News: multiple sources per server, semantic and flair-based filtering, delivery queue, deduplication, statistics, and diagnostics.
- Game News: independent Steam and Fortnite/Epic Games news collection, scheduling, fallback RSS feed, embed publishing, and reply-based role mentions.
- Game roles: interactive self-service panels, multi-select, individual role toggles, and editable labels.
- Embed builder: create, edit, and publish embeds; branded colors, images, thumbnails, fields, and configurable icon sources.
- Polls: single-choice and multiple-choice voting, vote changes, results, early close, and automatic close.
- Planner: private notes, timers, reminders and events, time zones, recurrence, advance notifications, and delivery by DM/configured channel.
- Temporary voice rooms: create a personal room and manage its settings and members.
- Unified administration panel: channel, role, voice-room, and Discord audit-log settings.

### Reliability and operations

- SQLite with Alembic migrations, integrity constraints, WAL, and safeguards against unsafe automatic recreation of user data.
- Bounded local backups of both databases, integrity verification, and controlled restore procedures.
- Isolated Reddit and Game News processes, timeout handling, retries, and delivery deduplication.
- Healthcheck, structured logging, graceful shutdown, and optional Sentry telemetry.

### Security and permissions

- Centralized authorization for Discord server owners and administrators.
- Global restart/shutdown commands restricted to the Discord application owner.
- Permission checks in interactive components and revalidation before sensitive operations.
- Protected integration smoke tests that keep production credentials out of regular CI.

### Release checks

- All 453 automated tests passed.
- Ruff lint and format, basedpyright, pip-audit, Bandit, and Gitleaks completed successfully.
- Docker image built successfully and Docker Compose configuration validated.
- The project owner confirmed that the bot's Discord features work correctly.

Automated test coverage at release time: 42%. This is code coverage, not the percentage of passing tests.

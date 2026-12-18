# GitHub Actions secrets and integration credentials

This repository currently uses **Discord bot authentication** and the **Redlisten RSS bridge**. It does not use Reddit OAuth: do not create Reddit client ID/secret, username, or password secrets for this codebase.

## Runtime environment inventory

| Name | Purpose / consumer | Required? | Classification / fallback |
|---|---|---:|---|
| `DISCORD_TOKEN` | Discord bot login; `jersey.config.Settings.discord_token` | Yes to run the bot | Secret; no safe runtime fallback |
| `REDLISTEN_KEY` | Redlisten RSS requests; `jersey.config.Settings.redlisten_key`, Reddit parser | Required for Reddit RSS only | Secret; empty disables RSS fetch with a clear error |
| `DISCORD_GUILD_ID` | Optional fast slash-command sync and initial feed seeding | No | Ordinary numeric configuration |
| `REDDIT_FEEDS_JSON` | Initial Reddit feed definitions; `Settings.feeds` | No | Ordinary JSON; defaults to `[]` |
| `DATABASE_URL` | Main SQLModel/SQLAlchemy database | No | Ordinary configuration; defaults to local SQLite |
| `REDDIT_STATE_DB` | Standalone Reddit queue database | No | Ordinary path; defaults to `./data/reddit_state.sqlite3` |
| `REDDIT_POLL_INTERVAL_MINUTES` | Reddit polling cadence | No | Integer; defaults to 46, validated 1–1440 |
| `REDDIT_PARSER_TIMEOUT_SECONDS` | Reddit parser subprocess timeout | No | Integer; defaults to 120, validated 5–600 |
| `SENTRY_DSN` | Optional Sentry telemetry | No | Treat as secret; unset disables Sentry |
| `LOG_LEVEL` | Application logging verbosity | No | Ordinary configuration; defaults to `INFO` |
| `DISCORD_TEST_GUILD_ID` | Protected Discord integration smoke test target | Only when Discord integration is requested | Environment variable, not a secret |
| `INTEGRATION_REDDIT_SUBREDDIT` | Protected read-only Reddit RSS smoke test target | Only when Reddit integration is requested | Environment variable, not a secret |

The runtime variables above are read from Pydantic Settings in `src/jersey/config.py`. `DISCORD_TEST_GUILD_ID` and `INTEGRATION_REDDIT_SUBREDDIT` are used only by the manually dispatched integration workflow.

## Secrets to add

Create a GitHub Environment named **integration** in Repository → Settings → Environments. Configure required reviewers if available. Add only dedicated test credentials to this environment:

| Secret | Where to obtain it | Used by | Required for |
|---|---|---|---|
| `DISCORD_TOKEN` | Discord Developer Portal → dedicated test Application → Bot → Reset Token | `Protected integration smoke tests` workflow | Discord auth and read-only test-guild lookup |
| `REDLISTEN_KEY` | Redlisten account / API dashboard | `Protected integration smoke tests` workflow | Read-only RSS fetch and parse |

Add these ordinary Environment variables (not Secrets):

| Variable | Value |
|---|---|
| `DISCORD_TEST_GUILD_ID` | ID of a dedicated test Discord server where the test bot is installed |
| `INTEGRATION_REDDIT_SUBREDDIT` | A public subreddit name used for a read-only RSS request |

To add an environment secret: **GitHub Repository → Settings → Environments → integration → Add secret**. Add ordinary environment variables in the same Environment's Variables section.

The repository-level path requested for general repository secrets is **GitHub Repository → Settings → Secrets and variables → Actions → New repository secret**. This integration workflow intentionally reads environment-level secrets instead, so test credentials are not exposed to unrelated workflows. Do not duplicate them at repository level.

For a production deployment, use host-side environment configuration or a separate protected `production` Environment. Never reuse production credentials in the `integration` Environment. Repository-level secrets are available to every eligible workflow in the repository; environment-level secrets are narrower and can require reviewer approval. This repository's normal CI does not receive either secret.

## Test levels

- **Unit/database tests:** `uv run pytest`; no network, Discord token, Redlisten key, or other secrets required. These run on push and pull requests to `dev` and `main`.
- **Integration smoke tests:** manually dispatch `Protected integration smoke tests` and select Discord, Reddit, or both. The workflow checks requested credentials before running. Missing requested credentials fail the job rather than being reported as passed.
- **E2E:** not currently implemented. No workflow claims to test full multi-component production-like behavior.

The Discord smoke test authenticates the dedicated test bot and performs a read-only guild lookup. It does not create, edit, or delete Discord resources. The Reddit smoke test performs a Redlisten RSS GET and parses the response using a temporary local SQLite state database; it does not post, comment, vote, or send messages.

Do not enable privileged secrets on pull-request workflows. The integration workflow is `workflow_dispatch` only, uses a protected Environment, and is not triggered by fork pull requests. Never add `pull_request_target` for execution of untrusted code with secrets.

## Secret handling

- Never commit `.env`, tokens, or credential files. The repository ignores `.env` and database/state files; keep local credentials outside source control.
- Do not echo secrets, enable shell tracing (`set -x`), or place secrets in command-line arguments.
- The integration script deliberately suppresses exception text for external calls because request URLs can contain the Redlisten key.
- Rotate any credential found in repository history; deleting it from the latest tree does not revoke it. History rewriting is intentionally not automated.

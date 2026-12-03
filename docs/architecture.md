# Jersey architecture

## Runtime boundaries

The Discord application is an adapter and orchestrator. It owns Discord gateway
events, slash commands, embed presentation, permissions and message delivery.
It does not parse RSS documents or make Reddit HTTP requests.

The standalone Reddit component is launched as a child process:

```text
Discord bot (discord.py Cog)
    | JSON stdin
    v
python -m jersey.reddit_parser fetch
    | aiohttp + feedparser
    v
one combined Redlisten RSS endpoint
    |
    v
SQLite parser queue (pending -> leased -> sent)
    | JSON stdout
    v
Discord bot -> Jersey Embed -> configured channel
    |
    +-- ack: successful or already-recorded delivery
    +-- release: temporary Discord delivery failure
```

The parser package imports neither `discord` nor `nextcord`. It can be run
independently of the gateway process. Its state database is separate from the
SQLModel application database and is persisted at `REDDIT_STATE_DB`.

The bot passes an explicit environment allow-list to the child process:
Python runtime/path and certificate settings, `REDLISTEN_KEY`,
`REDDIT_STATE_DB` and `LOG_LEVEL`. It does not pass `DISCORD_TOKEN`,
`DATABASE_URL` or `SENTRY_DSN`. When the CLI is run directly, it reads only
those three parser-specific values from `.env`; unrelated secrets are not
loaded into the parser process.

## JSON process contract

The child process accepts one JSON object on stdin and emits exactly one JSON
object on stdout. Diagnostic logs are written to stderr.

- `fetch`: input `{"feeds":[...]}`; output
  `{"schema_version":1,"posts":[...]}`.
- `ack`: input `{"items":[{"feed_key":"...","post_id":"...","claim_token":"..."}]}`;
  marks successfully delivered items as sent.
- `release`: same input shape; returns failed deliveries to the pending queue.

A fetch stores newly discovered records before returning them. Queue rows are
unique by feed key and Reddit post ID. On a feed's first run, the parser retains
the original three-post bootstrap behavior. After a cursor exists, it collects
all relevant posts newer than that cursor instead of imposing a ten-post cap;
this avoids silently skipping a burst of posts during the 15-minute polling
interval. Results are returned oldest-first.

Claims use a short SQLite transaction and a 12-minute lease, preventing another
bot instance from concurrently claiming the same records. An unacknowledged
lease becomes eligible again after expiry.

The Discord application also writes a delivery ledger to the main database.
This protects the normal retry case where Discord accepted a message but the
parser acknowledgement failed. As with any external message API plus local
database, a process crash in the very small interval between Discord accepting
a message and the delivery ledger commit cannot be made mathematically
exactly-once without an idempotency primitive from Discord. The persistent
queue, lease and delivery ledger minimize that window and prevent repeats
during ordinary parser or bot restarts.

## RSS/Atom layer

`jersey.parsers.rss` is transport- and Discord-independent. It normalizes RSS
and Atom records into `FeedEntry` values. The async HTTP helper reuses the
caller-owned `aiohttp.ClientSession`, applies a request timeout, limits
response size and concurrency, retries transient failures with exponential
backoff and supports ETag / Last-Modified conditional requests. HTTP validators
are stored in the parser state database. Feedparser parsing is moved to a
worker thread.

The production source is the Redlisten RSS/Atom bridge. Configured subreddit
names are combined into one endpoint (/r/a+b+c/new.rss), and each returned entry
is routed to its destination using the subreddit in its Reddit permalink. The
parser reserves a request in a persistent UTC-month counter before making the
HTTP call. Its hard limit is 950 requests per month, preserving 50 requests
from the provider's 1,000-request free quota. HTTP retries are disabled so a
transient failure cannot silently multiply the metered request count. The
counter automatically uses a new key for each UTC calendar month. There were no separate general-purpose RSS subscriptions
in the original application schema; the normalized RSS parser is ready to be
reused by a future feed source without adding Discord dependencies.

## Discord application

- `JerseyBot.setup_hook` initializes storage, seeds configured feeds, loads
  extensions and synchronizes application commands.
- Cogs are isolated by responsibility: admin, reaction roles, slash commands,
  and Reddit delivery orchestration.
- `discord.py` application commands preserve the existing command names.
- The application-command tree routes uncaught slash-command errors to the
  central handler, which logs the original exception and returns an ephemeral
  user-facing message.
- Reaction-role setup attaches the repository's Phoenix image as a Discord
  message attachment, avoiding an expiring external asset URL.
- Gateway intents are limited to guilds and guild reactions. Message content
  and the privileged members intent are not requested.
- Application and parser logs use the standard `logging` package. Secrets are
  not included in parser request logs or forwarded to the child process.

## Persistence and compatibility

The existing `reddit_feeds` and `reaction_role_messages` tables are retained.
The application creates one additional `reddit_deliveries` table; existing
rows are not rewritten. The independent parser creates its own SQLite tables
for feed cursors, HTTP validators and the delivery queue.

Do not delete `jersey.db` or the `data/` directory during an upgrade. Back up
both before deploying the refactor.

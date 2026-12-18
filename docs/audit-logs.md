# Discord audit logs

Jersey can send a minimal audit trail to one text channel per server. Logging is **off by default** and starts only after a server owner or administrator selects a destination in `/admin` → `Аудит-логи`.

## Events collected

- A member joins or leaves the server.
- A member receives or loses roles. Other member profile changes are ignored.
- A slash command is invoked: command name, user, server, channel and Discord event time. Command option values are never inspected or logged.
- A non-bot message is created: author, channel and Discord event time.

The message listener intentionally does not read message text, attachments or embeds. Voice-state changes and voice activity are not logged. Jersey does not infer or report who invited a member. Discord does not provide a universally reliable inviter for ordinary member join events.

## Storage and delivery

- Audit events are sent only to the configured Discord text channel.
- Audit event records are not written to SQLite, files, analytics or external services.
- A bounded in-memory queue (up to 500 events) smooths short bursts. It is lost on process exit. If it fills, new events are dropped and a warning is written to the normal application log.
- Each event gets one delivery attempt through discord.py. Missing channels, missing permissions and HTTP errors are logged locally and are not retried indefinitely.
- Changing or disabling the destination also discards queued events addressed to the previous channel.
- The channel ID setting itself is stored in the existing per-guild `guild_channel_configs` table; this is configuration, not an audit-event archive.

## Discord setup

1. In Discord Developer Portal → Application → Bot → Privileged Gateway Intents, enable **Server Members Intent**. Jersey already requests this intent for existing member-related features and uses it for join, leave and role-change events.
2. Jersey also requests the non-privileged **Guild Messages** intent to receive message-created metadata. **Message Content Intent is not required and remains disabled.**
3. Create a private text channel for audit logs. Restrict channel visibility to people who are allowed to review these records.
4. Give Jersey only the channel permissions it needs: View Channel, Send Messages and Embed Links. Jersey does not change server or channel permissions automatically.
5. Run `/admin`, open `Аудит-логи`, and select the text channel. Use `Отключить логирование` to turn it off.

The selected channel must belong to the same server. Jersey checks the channel type and the bot's send/embed permissions before saving the setting. The bot checks the destination again when delivering events.

## Limitations

Gateway events are not a tamper-proof or complete security ledger. They can be missed while the bot is offline, while the Members intent is disabled, or during Discord/network outages. Discord rate limits and permission changes can delay or prevent delivery. Queue overflow intentionally drops events rather than consuming unbounded memory. Do not use this feature as the only record for compliance or incident response.

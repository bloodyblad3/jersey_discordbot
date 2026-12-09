from __future__ import annotations

import inspect

from jersey.bot import JerseyBot
from jersey.services.audit import AuditLogService


class FakeBot:
    def __init__(self) -> None:
        self.channel_lookups = 0

    def get_guild(self, _guild_id: int):
        return None

    @property
    def user(self):
        return None

    def get_channel(self, _channel_id: int):
        self.channel_lookups += 1
        return None


def test_audit_events_are_disabled_until_a_channel_is_configured() -> None:
    bot = FakeBot()
    service = AuditLogService(bot)  # type: ignore[arg-type]

    assert service.log_event(10, "Event", "metadata") is False
    assert service._queue.empty()


def test_audit_queue_is_bounded_and_channel_can_be_disabled() -> None:
    service = AuditLogService(FakeBot(), queue_size=1)  # type: ignore[arg-type]
    service.set_channel(10, 20)

    assert service.log_event(10, "First", "metadata") is True
    assert service.log_event(10, "Second", "metadata") is False
    assert service._queue.qsize() == 1

    service.set_channel(10, None)
    assert service.log_event(10, "After disable", "metadata") is False


async def test_disabling_channel_discards_already_queued_events() -> None:
    bot = FakeBot()
    service = AuditLogService(bot)  # type: ignore[arg-type]
    service.set_channel(10, 20)
    assert service.log_event(10, "Queued", "metadata")

    service.set_channel(10, None)
    await service.start()
    await service._queue.join()
    await service.close()

    assert bot.channel_lookups == 0


def test_message_audit_never_reads_message_content_or_attachments() -> None:
    source = inspect.getsource(JerseyBot.on_message)

    assert "message.content" not in source
    assert "message.attachments" not in source
    assert "message.embeds" not in source
    assert "message.author.id" in source
    assert "message.channel.id" in source


def test_audit_events_do_not_use_message_content_intent() -> None:
    bot = JerseyBot()
    assert bot.intents.guild_messages
    assert bot.intents.members
    assert not bot.intents.message_content


def test_stale_delivery_failure_does_not_disable_new_destination() -> None:
    service = AuditLogService(FakeBot())  # type: ignore[arg-type]
    service.set_channel(10, 20)

    service.set_channel(10, 30)

    assert service._disable_channel_if_current(10, 20) is False
    assert service._channels[10] == 30


def test_current_broken_destination_can_be_disabled() -> None:
    service = AuditLogService(FakeBot())  # type: ignore[arg-type]
    service.set_channel(10, 20)

    assert service._disable_channel_if_current(10, 20) is True
    assert 10 not in service._channels

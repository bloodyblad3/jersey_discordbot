from __future__ import annotations

import itertools
import logging
import sys

from jersey.config import settings


class _SequenceFilter(logging.Filter):
    """Attach a monotonically increasing number to every emitted log record."""

    def __init__(self) -> None:
        super().__init__()
        self._counter = itertools.count(1)

    def filter(self, record: logging.LogRecord) -> bool:
        record.sequence = next(self._counter)
        return True


def setup_logging() -> None:
    """Configure readable, ordered application-wide logs."""
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_SequenceFilter())
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(levelname)-8s | #%(sequence)04d | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logging.basicConfig(level=level, handlers=[handler], force=True)
    logging.getLogger("discord.http").setLevel(max(level, logging.WARNING))
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


def setup_sentry() -> None:
    """Enable Sentry only when an explicit DSN is configured."""
    if not settings.sentry_dsn:
        return
    try:
        import sentry_sdk
        from sentry_sdk.integrations.asyncio import AsyncioIntegration
        from sentry_sdk.integrations.logging import LoggingIntegration
    except ImportError:
        logging.getLogger(__name__).warning("Sentry DSN is set but sentry-sdk is unavailable")
        return

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        integrations=[
            AsyncioIntegration(),
            LoggingIntegration(level=logging.INFO, event_level=logging.ERROR),
        ],
        traces_sample_rate=0.1,
        environment="production",
    )

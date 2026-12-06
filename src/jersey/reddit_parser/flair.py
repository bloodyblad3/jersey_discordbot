from __future__ import annotations

import json
import re
from collections.abc import Iterable

_SPACE_RE = re.compile(r"\s+")
_SUBREDDIT_TAG_RE = re.compile(r"^(?:https?://(?:www\.)?reddit\.com)?/?r/[^/]+/?$", re.I)


def normalize_flair(value: str) -> str:
    """Normalize flair text for stable, case-insensitive policy matching."""
    return _SPACE_RE.sub(" ", value.casefold().replace("_", " ").replace("-", " ")).strip()


def extract_flair_tags(values: Iterable[str]) -> tuple[str, ...]:
    """Return RSS category terms that represent tags, excluding subreddit routing terms."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in values:
        value = str(raw).strip()
        if not value or _SUBREDDIT_TAG_RE.fullmatch(value):
            continue
        normalized = normalize_flair(value)
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(value)
    return tuple(result)


def disabled_flairs_from_json(value: str | None) -> frozenset[str]:
    """Read the current deny-list format; fail open for legacy or malformed settings.

    Legacy versions stored an allow-list. It is intentionally not interpreted as a
    deny-list: until a user saves the new explicit policy, no posts are dropped by flair.
    """
    if not value:
        return frozenset()
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return frozenset()
    if not isinstance(parsed, dict):
        return frozenset()
    disabled = parsed.get("disabled", [])
    if not isinstance(disabled, list):
        return frozenset()
    return frozenset(
        normalized
        for item in disabled
        if isinstance(item, str) and (normalized := normalize_flair(item))
    )


def passes_flair_policy(tags: Iterable[str], disabled: frozenset[str]) -> bool:
    """Unknown and missing flair pass; only explicitly disabled tags are rejected."""
    return not any(normalize_flair(tag) in disabled for tag in tags)


def disabled_flairs_for_editor(
    value: str | None,
    observed_tags: Iterable[str],
) -> frozenset[str]:
    """Convert the legacy allow-list to a deny-list for tags observed in the feed."""
    if not value:
        return frozenset()
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return frozenset()
    if isinstance(parsed, dict):
        return disabled_flairs_from_json(value)
    if not isinstance(parsed, list) or not parsed:
        return frozenset()
    allowed = {
        normalize_flair(item)
        for item in parsed
        if isinstance(item, str) and normalize_flair(item)
    }
    return frozenset(
        normalized
        for tag in observed_tags
        if (normalized := normalize_flair(tag)) and normalized not in allowed
    )

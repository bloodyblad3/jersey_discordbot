from __future__ import annotations

import json


def load_json_object(raw: str | None) -> dict[str, object]:
    """Return a JSON object, or an empty mapping for malformed/non-object data."""
    try:
        value = json.loads(raw) if raw is not None else None
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def load_json_list(raw: str | None) -> list[object]:
    """Return a JSON list, or an empty list for malformed/non-list data."""
    try:
        value = json.loads(raw) if raw is not None else None
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def load_json_bool_map(raw: str | None) -> dict[str, bool]:
    """Load persisted Discord user permissions without coercing malformed values."""
    return {
        user_id: allowed
        for user_id, allowed in load_json_object(raw).items()
        if user_id.isdecimal() and type(allowed) is bool
    }

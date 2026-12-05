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



def load_json_string_list(
    raw: str | None,
    *,
    min_items: int = 0,
    max_items: int | None = None,
    max_item_length: int | None = None,
    unique: bool = False,
) -> list[str]:
    """Load a JSON string list only when every item satisfies its declared bounds."""
    value = load_json_list(raw)
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            return []
        result.append(item.strip())
    if len(result) < min_items or (max_items is not None and len(result) > max_items):
        return []
    if max_item_length is not None and any(len(item) > max_item_length for item in result):
        return []
    if unique and len({item.casefold() for item in result}) != len(result):
        return []
    return result


def load_json_int_list(
    raw: str | None,
    *,
    min_items: int = 0,
    max_items: int | None = None,
    min_value: int = 0,
    max_value: int | None = None,
    unique: bool = False,
) -> list[int]:
    """Load a JSON integer list without accepting booleans or out-of-range values."""
    value = load_json_list(raw)
    result: list[int] = []
    for item in value:
        if type(item) is not int:
            return []
        result.append(item)
    if len(result) < min_items or (max_items is not None and len(result) > max_items):
        return []
    if any(item < min_value or (max_value is not None and item > max_value) for item in result):
        return []
    if unique and len(set(result)) != len(result):
        return []
    return result

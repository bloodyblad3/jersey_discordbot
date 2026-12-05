from __future__ import annotations

from jersey.utils.json_data import load_json_bool_map, load_json_list, load_json_object


def test_json_object_rejects_invalid_and_non_object_values() -> None:
    assert load_json_object("{") == {}
    assert load_json_object('["not", "an object"]') == {}
    assert load_json_object('{"key": 1}') == {"key": 1}
    assert load_json_object(None) == {}


def test_json_list_rejects_invalid_and_non_list_values() -> None:
    assert load_json_list("{") == []
    assert load_json_list('{"key": 1}') == []
    assert load_json_list('["a", 2]') == ["a", 2]
    assert load_json_list(None) == []


def test_json_bool_map_only_accepts_decimal_user_ids_and_boolean_values() -> None:
    assert load_json_bool_map(
        '{"123": true, "456": false, "not-an-id": true, "789": 1, "321": "true"}'
    ) == {"123": True, "456": False}
    assert load_json_bool_map("{") == {}

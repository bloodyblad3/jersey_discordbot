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



def test_json_string_list_enforces_shape_bounds_and_casefold_uniqueness() -> None:
    from jersey.utils.json_data import load_json_string_list

    assert load_json_string_list('["one", "two"]', min_items=2, max_items=10, unique=True) == [
        "one",
        "two",
    ]
    assert load_json_string_list('["one", 2]', min_items=1) == []
    assert load_json_string_list('["one", "ONE"]', unique=True) == []
    assert load_json_string_list('["", "two"]') == []
    assert load_json_string_list('["toolong"]', max_item_length=3) == []


def test_json_int_list_rejects_booleans_duplicates_and_out_of_range_values() -> None:
    from jersey.utils.json_data import load_json_int_list

    assert load_json_int_list("[0, 1]", min_items=1, max_value=1, unique=True) == [0, 1]
    assert load_json_int_list("[true]", min_items=1) == []
    assert load_json_int_list("[1, 1]", unique=True) == []
    assert load_json_int_list("[-1]", min_value=0) == []
    assert load_json_int_list("[2]", max_value=1) == []

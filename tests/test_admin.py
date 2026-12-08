from __future__ import annotations

import pytest

from jersey.cogs.admin import _selected_component_id


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (None, None),
        ({}, None),
        ({"values": []}, None),
        ({"values": ["123456789"]}, 123456789),
        ({"values": ["not-a-snowflake"]}, None),
        ({"values": [None]}, None),
    ],
)
def test_selected_component_id_handles_missing_and_invalid_values(data, expected) -> None:
    assert _selected_component_id(data) == expected

from __future__ import annotations

import asyncio
import json

import pytest

import jersey.cogs.community as community


def test_role_options_validate_and_limit_stored_data() -> None:
    roles = [{"id": index, "label": f"Game {index}"} for index in range(30)]
    parsed = community._role_options(json.dumps(roles))
    assert len(parsed) == 25
    assert parsed[0] == {"id": 1, "label": "Game 1"}
    assert all(isinstance(item["id"], int) and item["id"] > 0 for item in parsed)


def test_role_options_reject_invalid_json_and_shapes() -> None:
    assert community._role_options("{") == []
    assert community._role_options(json.dumps({"id": 1, "label": "Dota"})) == []
    assert community._role_options(json.dumps([{"id": "1", "label": "Dota"}])) == []


def test_community_cog_only_registers_events_and_persistent_views() -> None:
    assert community.CommunityCog.__cog_app_commands__ == []


def test_game_role_view_is_persistent_and_uses_role_ids_as_values() -> None:
    roles = [{"id": 123, "label": "Dota 2"}, {"id": 456, "label": "Deadlock"}]
    view = community.GameRoleView(None, roles)  # type: ignore[arg-type]
    select = view.children[0]
    assert isinstance(select, community.GameRoleSelect)
    assert view.timeout is None
    assert select.custom_id == "jersey:game_roles"
    assert [option.value for option in select.options] == ["123", "456"]


@pytest.mark.asyncio
async def test_member_role_lock_serializes_same_member_without_blocking_others() -> None:
    pool = community._MEMBER_ROLE_LOCKS
    first_entered = asyncio.Event()
    second_entered = asyncio.Event()
    other_entered = asyncio.Event()
    release_first = asyncio.Event()

    async def hold(
        key: tuple[int, int], entered: asyncio.Event, release: asyncio.Event | None = None
    ) -> None:
        async with pool.hold(key):
            entered.set()
            if release is not None:
                await release.wait()

    first = asyncio.create_task(hold((100, 200), first_entered, release_first))
    await asyncio.wait_for(first_entered.wait(), timeout=1)
    second = asyncio.create_task(hold((100, 200), second_entered))
    other = asyncio.create_task(hold((100, 201), other_entered))

    await asyncio.wait_for(other_entered.wait(), timeout=1)
    assert not second_entered.is_set()

    release_first.set()
    await asyncio.wait_for(second_entered.wait(), timeout=1)
    await asyncio.gather(first, second, other)
    assert pool.active_key_count == 0


def test_panel_creation_summary_uses_real_line_breaks_and_clear_message_id() -> None:
    message = community._panel_creation_message(
        "https://discord.com/channels/1/2/3",
        123,
        "/add_game_role",
    )
    assert message.splitlines() == [
        "Панель создана: https://discord.com/channels/1/2/3",
        "Message ID: `123`",
        "Следующий шаг: /add_game_role.",
    ]
    assert "\\n" not in message


def test_selected_role_id_uses_each_interaction_payload() -> None:
    first_interaction = {"values": ["123"]}
    second_interaction = {"values": ["456"]}
    assert community._selected_role_id(first_interaction) == 123
    assert community._selected_role_id(second_interaction) == 456
    assert community._selected_role_id({}) is None
    assert community._selected_role_id({"values": []}) is None
    assert community._selected_role_id({"values": ["not-a-role"]}) is None


def test_game_role_select_toggles_only_interaction_selected_values() -> None:
    roles = [{"id": 123, "label": "Dota 2"}, {"id": 456, "label": "Deadlock"}]
    view = community.GameRoleView(None, roles)  # type: ignore[arg-type]
    select = view.children[0]
    assert isinstance(select, community.GameRoleSelect)
    assert select.min_values == 1
    assert select.max_values == 2
    assert select.custom_id == "jersey:game_roles"
    assert all(not option.default for option in select.options)


def test_role_selection_reads_multiple_values_from_interaction_payload() -> None:
    assert community._selected_role_ids({"values": ["123", "456"]}) == [123, 456]
    assert community._selected_role_ids({"values": []}) == []
    assert community._selected_role_ids({"values": ["123", "bad"]}) is None


def test_role_selection_toggles_only_roles_selected_by_the_member() -> None:
    current = {123}
    assert community._role_toggle_should_add(123, current) is False
    assert community._role_toggle_should_add(456, current) is True
    assert current == {123}

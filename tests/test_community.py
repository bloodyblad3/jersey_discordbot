from __future__ import annotations

import json

import discord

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


def test_member_role_lock_is_shared_per_member_but_isolated_between_members() -> None:
    first = community._member_role_lock(100, 200)
    assert first is community._member_role_lock(100, 200)
    assert first is not community._member_role_lock(100, 201)
    assert first is not community._member_role_lock(101, 200)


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


def test_game_role_select_supports_batch_selection_without_immediate_changes() -> None:
    roles = [{"id": 123, "label": "Dota 2"}, {"id": 456, "label": "Deadlock"}]
    view = community.GameRoleView(None, roles)  # type: ignore[arg-type]
    select = view.children[0]
    assert isinstance(select, community.GameRoleSelect)
    assert select.min_values == 0
    assert select.max_values == 2
    assert select.custom_id == "jersey:game_roles"


def test_role_selection_reads_multiple_values_from_interaction_payload() -> None:
    assert community._selected_role_ids({"values": ["123", "456"]}) == [123, 456]
    assert community._selected_role_ids({"values": []}) == []
    assert community._selected_role_ids({"values": ["123", "bad"]}) is None


def test_role_draft_is_user_scoped_and_limits_changes_to_panel_roles() -> None:
    roles = [{"id": 123, "label": "Dota 2"}, {"id": 456, "label": "Deadlock"}]
    view = community.RoleDraftView(
        None,  # type: ignore[arg-type]
        roles,
        owner_id=100,
        initial_ids={123},
        selected_ids={456},
    )
    assert view.owner_id == 100
    assert view.initial_ids == {123}
    assert view.selected_ids == {456}
    assert view.role_ids == {123, 456}
    assert view.timeout == 300
    labels = {
        item.label
        for item in view.children
        if isinstance(item, discord.ui.Button) and item.label is not None
    }
    assert any(label.endswith("Применить") for label in labels)
    assert any(label.endswith("Сбросить выбор") for label in labels)

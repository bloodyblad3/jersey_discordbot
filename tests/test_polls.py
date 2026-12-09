from __future__ import annotations

import pytest
from discord import app_commands

import jersey.cogs.polls


def test_poll_options_require_two_to_ten_distinct_choices() -> None:
    assert jersey.cogs.polls.parse_poll_options("Dota | Deadlock") == ["Dota", "Deadlock"]
    assert len(jersey.cogs.polls.parse_poll_options(" | ".join(str(i) for i in range(10)))) == 10
    with pytest.raises(ValueError):
        jersey.cogs.polls.parse_poll_options("Only one")
    with pytest.raises(ValueError):
        jersey.cogs.polls.parse_poll_options("Same | same")
    with pytest.raises(ValueError):
        jersey.cogs.polls.parse_poll_options("x" * 101 + " | Other")


def test_poll_exposes_only_one_root_slash_command() -> None:
    commands = jersey.cogs.polls.PollsCog.__cog_app_commands__
    assert [command.name for command in commands] == ["poll"]
    assert isinstance(commands[0], app_commands.Command)


def test_poll_view_is_persistent_and_respects_multiple_choice_setting() -> None:
    single = jersey.cogs.polls.PollView(None, 7, ["A", "B", "C"], False)  # type: ignore[arg-type]
    multi = jersey.cogs.polls.PollView(None, 8, ["A", "B", "C"], True)  # type: ignore[arg-type]
    single_select = single.children[0]
    multi_select = multi.children[0]
    assert isinstance(single_select, jersey.cogs.polls.PollSelect)
    assert isinstance(multi_select, jersey.cogs.polls.PollSelect)
    assert single.timeout is None
    assert multi.timeout is None
    assert single_select.custom_id == "jersey:poll:7"
    assert single_select.max_values == 1
    assert multi_select.max_values == 3


def test_poll_embed_contains_current_results_and_status() -> None:
    embed = jersey.cogs.polls.build_poll_embed(
        "Что играем?",
        ["Dota", "Deadlock"],
        [3, 1],
        ends_at=None,
        closed=False,
    )
    assert embed.title == "📊  Что играем?"
    assert "75%" in (embed.description or "")
    assert "25%" in (embed.description or "")
    assert embed.fields[0].name == "Участников"
    assert embed.footer.text is not None
    assert embed.footer.text.startswith("Jersey • Systems")
    assert "▰" in (embed.description or "")


def test_poll_model_defaults_to_timezone_aware_created_at() -> None:
    poll = jersey.cogs.polls.Poll(
        guild_id=1,
        channel_id=2,
        creator_id=3,
        title="Test",
        options_json='["A", "B"]',
    )
    assert poll.created_at.tzinfo is not None
    assert poll.created_at.utcoffset() is not None


def test_poll_browser_shows_five_entries_per_page_and_disables_edges() -> None:
    from datetime import UTC, datetime

    polls = [
        jersey.cogs.polls.Poll(
            guild_id=1,
            channel_id=2,
            creator_id=3,
            title=f"Poll {i}",
            options_json='["A","B"]',
            created_at=datetime.now(UTC),
            id=i,
        )
        for i in range(1, 12)
    ]
    view = jersey.cogs.polls.PollBrowserView(polls)
    assert "Poll 1" in (view.build_embed().description or "")
    assert "Poll 5" in (view.build_embed().description or "")
    assert "Poll 6" not in (view.build_embed().description or "")
    assert view.previous.disabled
    assert not view.next.disabled
    view.page = 2
    view._refresh_buttons()
    assert "Poll 11" in (view.build_embed().description or "")
    assert view.next.disabled


def test_poll_close_command_reports_already_closed_before_success_path() -> None:
    import inspect

    source = inspect.getsource(jersey.cogs.polls.PollsCog.close_poll)
    assert source.index("if poll.is_closed") < source.index("poll.is_closed = True")


@pytest.mark.asyncio
async def test_poll_vote_upsert_updates_existing_vote_without_duplicate() -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlmodel import SQLModel, select

    from jersey.models import PollVote

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(SQLModel.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            await session.execute(jersey.cogs.polls._poll_vote_upsert(7, 42, [0]))
            await session.commit()
            await session.execute(jersey.cogs.polls._poll_vote_upsert(7, 42, [1, 2]))
            await session.commit()
            result = await session.execute(
                select(PollVote).where(
                    PollVote.poll_id == 7,
                    PollVote.user_id == 42,
                )
            )
            votes = result.scalars().all()
        assert len(votes) == 1
        assert votes[0].choices_json == "[1, 2]"
    finally:
        await engine.dispose()


def test_poll_panel_uses_modal_and_styled_actions() -> None:
    view = jersey.cogs.polls.PollPanelView(None, 100, False)  # type: ignore[arg-type]
    assert view.timeout == 300
    assert len(view.children) == 3
    assert any(isinstance(child, jersey.cogs.polls.discord.ui.Button) for child in view.children)
    modal = jersey.cogs.polls.PollCreationModal(None)  # type: ignore[arg-type]
    assert len(modal.children) == 2
    assert modal.title == "Новое голосование"


def test_closed_poll_embed_shows_winner_author_and_schedule() -> None:
    from datetime import UTC, datetime, timedelta

    created = datetime(2027, 1, 1, tzinfo=UTC)
    ends = created + timedelta(hours=3)
    embed = jersey.cogs.polls.build_poll_embed(
        "Что запускаем?",
        ["Dota 2", "Deadlock"],
        [5, 2],
        ends_at=ends,
        closed=True,
        creator_id=123456,
        created_at=created,
        response_count=5,
    )
    field_map = {field.name: field.value for field in embed.fields}
    winner = field_map["🏆 Итог"] or ""
    author = field_map["Автор"] or ""
    created_at_value = field_map["Создано"] or ""
    ends_at_value = field_map["Завершение"] or ""
    assert "🏆" in winner
    assert "Dota 2" in winner
    assert author == "<@123456>"
    assert "<t:" in created_at_value
    assert "<t:" in ends_at_value


def test_poll_panel_disables_admin_controls_for_non_admins() -> None:
    member_view = jersey.cogs.polls.PollPanelView(None, 100, False)  # type: ignore[arg-type]
    admin_view = jersey.cogs.polls.PollPanelView(None, 100, True)  # type: ignore[arg-type]
    member_button = next(
        child
        for child in member_view.children
        if isinstance(child, jersey.cogs.polls.discord.ui.Button)
        and child.label == "🛠️ Управление сервером"
    )
    admin_button = next(
        child
        for child in admin_view.children
        if isinstance(child, jersey.cogs.polls.discord.ui.Button)
        and child.label == "🛠️ Управление сервером"
    )
    assert member_button.disabled
    assert not admin_button.disabled


def test_poll_preview_uses_real_line_breaks_for_options() -> None:
    from jersey.cogs.polls import PollSetupView

    view = PollSetupView(None, 100, "Question", ["Dota 2", "Wuthering Waves"], None)  # type: ignore[arg-type]
    description = view.build_embed(preview=True).description or ""
    assert "1️⃣ **Dota 2**\n" in description
    assert "2️⃣ **Wuthering Waves**" in description
    assert "▱" in description


def test_poll_preview_uses_a_separate_action_view() -> None:
    from jersey.cogs.polls import PollPreviewView, PollSetupView

    setup = PollSetupView(None, 100, "Question", ["A", "B"], None)  # type: ignore[arg-type]
    preview = PollPreviewView(setup)
    labels = {
        child.label
        for child in preview.children
        if isinstance(child, jersey.cogs.polls.discord.ui.Button)
    }
    assert labels == {"← Назад к настройкам", "🚀 Опубликовать"}


def test_poll_admin_select_tracks_selection_and_returns_to_root_panel() -> None:
    from datetime import UTC, datetime

    from jersey.cogs.polls import PollAdminView, PollPanelView

    root = PollPanelView(None, 100, True)  # type: ignore[arg-type]
    polls = [
        jersey.cogs.polls.Poll(
            id=1,
            guild_id=2,
            channel_id=3,
            creator_id=100,
            title="First",
            options_json='["A","B"]',
            created_at=datetime.now(UTC),
        ),
        jersey.cogs.polls.Poll(
            id=2,
            guild_id=2,
            channel_id=3,
            creator_id=100,
            title="Second",
            options_json='["A","B"]',
            created_at=datetime.now(UTC),
        ),
    ]
    view = PollAdminView(None, 100, 2, polls, back_view=root)  # type: ignore[arg-type]
    selector = next(
        child for child in view.children if isinstance(child, jersey.cogs.polls.PollAdminSelect)
    )
    selector.sync_selection(2)
    assert [option.default for option in selector.options] == [False, True]
    assert view.back_view is root
    labels = {
        child.label
        for child in view.children
        if isinstance(child, jersey.cogs.polls.discord.ui.Button)
    }
    assert "← Назад к опросам" in labels


def test_poll_creation_flow_has_back_buttons_to_settings_and_root() -> None:
    from jersey.cogs.polls import PollCreationModal, PollPanelView, PollPreviewView, PollSetupView

    root = PollPanelView(None, 100, False)  # type: ignore[arg-type]
    modal = PollCreationModal(None, root)  # type: ignore[arg-type]
    assert modal.back_view is root
    setup = PollSetupView(None, 100, "Question", ["A", "B"], None, root)  # type: ignore[arg-type]
    assert setup.back_view is root
    setup_labels = {
        child.label
        for child in setup.children
        if isinstance(child, jersey.cogs.polls.discord.ui.Button)
    }
    assert "← Назад к панели" in setup_labels
    preview = PollPreviewView(setup)
    preview_labels = {
        child.label
        for child in preview.children
        if isinstance(child, jersey.cogs.polls.discord.ui.Button)
    }
    assert "← Назад к настройкам" in preview_labels
    assert "🚀 Опубликовать" in preview_labels


def test_poll_panel_has_no_redundant_back_button() -> None:
    panel = jersey.cogs.polls.PollPanelView(None, 100, False)  # type: ignore[arg-type]
    labels = {
        child.label
        for child in panel.children
        if isinstance(child, jersey.cogs.polls.discord.ui.Button)
    }
    assert "← Назад" not in labels


def test_poll_preview_uses_the_published_poll_embed_layout() -> None:
    from jersey.cogs.polls import PollSetupView

    setup = PollSetupView(
        None,  # type: ignore[arg-type]
        100,
        "Какую игру выбрать?",
        ["Dota 2", "Deadlock", "Wuthering Waves"],
        None,
    )
    setup.duration_hours = 24
    setup.allow_multiple = True

    preview = setup.build_embed(preview=True)

    assert preview.title == "📊  Какую игру выбрать?"
    assert "Dota 2" in (preview.description or "")
    assert "Deadlock" in (preview.description or "")
    assert "Wuthering Waves" in (preview.description or "")
    assert "▱" in (preview.description or "")
    assert "Канал:" not in (preview.description or "")
    assert "Режим:" not in (preview.description or "")
    assert {field.name for field in preview.fields} >= {
        "Участников",
        "Выборов",
        "Автор",
        "Создано",
        "Завершение",
        "Статус",
    }
    assert preview.footer.text == "Jersey • Systems"

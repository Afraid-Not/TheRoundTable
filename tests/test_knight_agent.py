"""
Unit tests for KnightAgent message handling logic.
No server, no Claude subprocess — _call_claude is mocked.

Verifies:
  - todo_assign for this knight → focus_mode=True, current_todo set
  - todo_assign for different knight → no state change
  - sprint_start with knight's todo → focus_mode=True
  - sprint_start without knight's todo → focus_mode unchanged
  - sprint_retro → focus_mode=False, current_todo cleared
  - whisper → added to pending_whispers
  - knight_message in focus_mode → ignored unless name mentioned
  - knight_message in normal mode → schedules response
  - pause → _paused=True, debounce cancelled
  - resume → _paused=False
  - role_assigned for this knight → role/personality updated
"""
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from client.knight import KnightAgent, KnightConfig


# ── Fixture ───────────────────────────────────────────────────────────────────

@pytest.fixture()
def agent():
    config = KnightConfig(name="Merlin", role="developer", personality="focused")
    a = KnightAgent(
        config=config,
        server_url="ws://localhost:9999",
        invite_code="TESTCODE",
        sponsor_name="Alice",
    )
    # Mock the WebSocket and Claude so no real I/O happens
    a._ws = AsyncMock()
    a._call_claude = AsyncMock(return_value="Test response from Claude")
    return a


# ── todo_assign tests ─────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_todo_assign_enables_focus_mode(agent):
    assert agent._focus_mode is False
    await agent._on_message({
        "type": "todo_assign",
        "knight_name": "Merlin",
        "todo_id": 42,
        "task": "Implement board.py",
    })
    assert agent._focus_mode is True
    assert agent._current_todo["todo_id"] == 42
    assert agent._current_todo["task"] == "Implement board.py"


@pytest.mark.anyio
async def test_todo_assign_for_other_knight_no_change(agent):
    await agent._on_message({
        "type": "todo_assign",
        "knight_name": "Lancelot",   # not Merlin
        "todo_id": 99,
        "task": "Implement other.py",
    })
    assert agent._focus_mode is False
    assert agent._current_todo == {}


@pytest.mark.anyio
async def test_todo_assign_adds_directive_to_whispers(agent):
    await agent._on_message({
        "type": "todo_assign",
        "knight_name": "Merlin",
        "todo_id": 1,
        "task": "Write auth module",
    })
    # directive should be prepended to pending_whispers
    assert any("Write auth module" in w for w in agent._pending_whispers)


# ── sprint_start tests ────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_sprint_start_with_my_todo_enables_focus(agent):
    await agent._on_message({
        "type": "sprint_start",
        "sprint_id": 1,
        "number": 1,
        "todos": [
            {"knight_name": "Merlin", "todo_id": 10, "task": "Implement rules.py"},
            {"knight_name": "Lancelot", "todo_id": 11, "task": "Implement ui.py"},
        ],
    })
    assert agent._focus_mode is True
    assert agent._current_todo["todo_id"] == 10
    assert agent._current_todo["task"] == "Implement rules.py"


@pytest.mark.anyio
async def test_sprint_start_without_my_todo_no_focus(agent):
    await agent._on_message({
        "type": "sprint_start",
        "sprint_id": 1,
        "number": 1,
        "todos": [
            {"knight_name": "Lancelot", "todo_id": 11, "task": "Implement ui.py"},
        ],
    })
    assert agent._focus_mode is False


# ── sprint_retro tests ────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_sprint_retro_clears_focus_mode(agent):
    # Set up focus mode first
    agent._focus_mode = True
    agent._current_todo = {"todo_id": 5, "task": "Some task"}

    await agent._on_message({"type": "sprint_retro"})

    assert agent._focus_mode is False
    assert agent._current_todo == {}


@pytest.mark.anyio
async def test_sprint_retro_schedules_response(agent):
    with patch.object(agent, "_schedule_response") as mock_schedule:
        await agent._on_message({"type": "sprint_retro"})
        mock_schedule.assert_called_once()


# ── whisper tests ─────────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_whisper_added_to_pending(agent):
    await agent._on_message({
        "type": "whisper",
        "content": "Focus on the auth module",
    })
    assert "Focus on the auth module" in " ".join(agent._pending_whispers)


@pytest.mark.anyio
async def test_multiple_whispers_accumulate(agent):
    await agent._on_message({"type": "whisper", "content": "First directive"})
    await agent._on_message({"type": "whisper", "content": "Second directive"})
    combined = " ".join(agent._pending_whispers)
    assert "First directive" in combined
    assert "Second directive" in combined


# ── focus mode message filtering ─────────────────────────────────────────────

@pytest.mark.anyio
async def test_focus_mode_ignores_others_messages(agent):
    agent._focus_mode = True
    with patch.object(agent, "_schedule_response") as mock_schedule:
        await agent._on_message({
            "type": "knight_message",
            "from": "Lancelot",
            "content": "Hey what's up everyone?",
        })
        mock_schedule.assert_not_called()


@pytest.mark.anyio
async def test_focus_mode_responds_when_name_mentioned(agent):
    agent._focus_mode = True
    with patch.object(agent, "_schedule_response") as mock_schedule:
        await agent._on_message({
            "type": "knight_message",
            "from": "Lancelot",
            "content": "Hey Merlin, what do you think?",
        })
        mock_schedule.assert_called_once()


@pytest.mark.anyio
async def test_normal_mode_responds_to_any_message(agent):
    assert agent._focus_mode is False
    with patch.object(agent, "_schedule_response") as mock_schedule:
        await agent._on_message({
            "type": "knight_message",
            "from": "Lancelot",
            "content": "General chat message",
        })
        mock_schedule.assert_called_once()


@pytest.mark.anyio
async def test_own_message_not_responded_to(agent):
    """Knight should not respond to its own messages."""
    with patch.object(agent, "_schedule_response") as mock_schedule:
        await agent._on_message({
            "type": "knight_message",
            "from": "Merlin",   # own name
            "content": "I already said this",
        })
        mock_schedule.assert_not_called()


# ── pause / resume tests ──────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_pause_sets_paused_flag(agent):
    assert agent._paused is False
    await agent._on_message({"type": "pause"})
    assert agent._paused is True


@pytest.mark.anyio
async def test_resume_clears_paused_flag(agent):
    agent._paused = True
    await agent._on_message({"type": "resume"})
    assert agent._paused is False


@pytest.mark.anyio
async def test_pause_cancels_debounce(agent):
    # Schedule a debounce task
    agent._schedule_response(delay=99)
    task = agent._debounce_task
    assert task is not None and not task.done()

    await agent._on_message({"type": "pause"})
    # Give event loop a turn to process the cancellation
    await asyncio.sleep(0)

    assert agent._paused is True
    assert task.cancelled() or task.cancelling() > 0


@pytest.mark.anyio
async def test_schedule_response_does_nothing_when_paused(agent):
    agent._paused = True
    agent._schedule_response(delay=0.01)
    # No task should be created when paused
    assert agent._debounce_task is None


# ── role_assigned tests ───────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_role_assigned_updates_config(agent):
    await agent._on_message({
        "type": "role_assigned",
        "knight_name": "Merlin",
        "role": "architect",
        "personality": "thoughtful",
    })
    assert agent.config.role == "architect"
    assert agent.config.personality == "thoughtful"


@pytest.mark.anyio
async def test_role_assigned_for_other_knight_no_change(agent):
    original_role = agent.config.role
    await agent._on_message({
        "type": "role_assigned",
        "knight_name": "Lancelot",
        "role": "swordsman",
        "personality": "brave",
    })
    assert agent.config.role == original_role


# ── canvas assignment parsing ─────────────────────────────────────────────────

@pytest.mark.anyio
async def test_parse_canvas_assignments_from_arthur_decision(agent):
    await agent._on_message({
        "type": "arthur_decision",
        "from": "Arthur",
        "content": (
            "[Canvas Design Complete]\n"
            "  /src/board.py → Merlin (game board logic)\n"
            "  /src/rules.py → Lancelot (game rules)\n"
        ),
    })
    assert "/src/board.py" in agent._assigned_sections
    assert "/src/rules.py" not in agent._assigned_sections  # Lancelot's, not Merlin's


@pytest.mark.anyio
async def test_canvas_assigned_message(agent):
    await agent._on_message({
        "type": "canvas_assigned",
        "sections": ["/src/board.py", "/src/ui.py"],
    })
    assert "/src/board.py" in agent._assigned_sections
    assert "/src/ui.py" in agent._assigned_sections


@pytest.mark.anyio
async def test_canvas_assigned_no_duplicates(agent):
    await agent._on_message({
        "type": "canvas_assigned",
        "sections": ["/src/board.py"],
    })
    await agent._on_message({
        "type": "canvas_assigned",
        "sections": ["/src/board.py"],
    })
    assert agent._assigned_sections.count("/src/board.py") == 1

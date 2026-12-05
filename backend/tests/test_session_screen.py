"""The agent screens the backend renders, and dialog answers typed from the phone."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.models import TerminalSize
from backend.protocol import MessageType, SessionKey
from backend.terminal.attention import IDLE, NEEDS_INPUT, apply_attention
from backend.terminal.reply import answer_session, dialog_offers
from backend.terminal.screen import attach_screens
from backend.terminal.session_listing import describe_sessions
from backend.terminal.sessions import PTYSession, SessionRegistry, get_registry, set_registry
from backend.tests.test_multi_client_attach import attach_handler, make_pty

# A permission dialog as Claude Code 2.1 draws it, with the cursor parked
# on the first option; options wrap onto indented lines.
DIALOG = (
    "\x1b[2J\x1b[H"
    "● Creating empty file made.txt\r\n"
    " Bash command\r\n"
    " touch made.txt\r\n"
    " Do you want to proceed?\r\n"
    " \x1b[36m❯\x1b[0m 1. Yes\r\n"
    "   2. Yes, and always allow access to\r\n"
    "      work/ from this project\r\n"
    "   3. No\r\n"
    "\r\n"
    " Esc to cancel · Tab to amend"
)


def waiting_session(temp_dir: Path, session_id: str = "s", output: str = DIALOG) -> PTYSession:
    session = PTYSession(id=session_id, project_path=temp_dir)
    terminal = session.add_terminal(SessionKey.CLAUDE, make_pty())
    terminal.size = TerminalSize(cols=60, rows=20)
    terminal.publish(output)
    apply_attention(session, NEEDS_INPUT, "Claude needs your permission to use Bash")
    return session


class TestScreenModel:
    @pytest.mark.asyncio
    async def test_renders_what_the_agent_drew(self, temp_dir: Path):
        terminal = waiting_session(temp_dir).get_terminal(SessionKey.CLAUDE)
        lines = await terminal.screen.lines(terminal)
        assert lines[0] == "● Creating empty file made.txt"
        assert " ❯ 1. Yes" in lines
        assert lines[-1] == " Esc to cancel · Tab to amend"

    @pytest.mark.asyncio
    async def test_later_output_is_added_to_the_same_screen(self, temp_dir: Path):
        terminal = waiting_session(temp_dir).get_terminal(SessionKey.CLAUDE)
        await terminal.screen.lines(terminal)
        # Moves up over the dialog and rewrites one row, as a TUI redraw does.
        terminal.publish("\x1b[5;1H\x1b[2K   1. Yes")
        lines = await terminal.screen.lines(terminal)
        assert lines[4] == "   1. Yes"
        assert lines[0] == "● Creating empty file made.txt"

    @pytest.mark.asyncio
    async def test_starts_again_at_a_new_size(self, temp_dir: Path):
        terminal = waiting_session(temp_dir).get_terminal(SessionKey.CLAUDE)
        await terminal.screen.lines(terminal)
        terminal.size = TerminalSize(cols=20, rows=30)
        lines = await terminal.screen.lines(terminal)
        assert all(len(line) <= 20 for line in lines)
        assert " ❯ 1. Yes" in lines

    @pytest.mark.asyncio
    async def test_starts_again_when_unfed_output_was_dropped(self, temp_dir: Path):
        terminal = waiting_session(temp_dir).get_terminal(SessionKey.CLAUDE)
        await terminal.screen.lines(terminal)
        terminal.publish("\x1b[2J\x1b[Hlost")
        terminal.publish("\x1b[2J\x1b[Hkept")
        # The buffer overflowed: the chunk after the last render is gone.
        terminal.scrollback.popleft()
        terminal.scrollback.popleft()
        assert await terminal.screen.lines(terminal) == ["kept"]


class TestScreensInTheListing:
    @pytest.mark.asyncio
    async def test_only_waiting_sessions_carry_a_screen(self, temp_dir: Path):
        registry = SessionRegistry()
        waiting = waiting_session(temp_dir, "waiting")
        finished = waiting_session(temp_dir, "finished")
        apply_attention(finished, IDLE, "Done")
        registry._sessions = {"waiting": waiting, "finished": finished}
        listed = describe_sessions(registry, "claude-code")

        await attach_screens(registry, listed)

        by_id = {s["id"]: s for s in listed}
        assert " ❯ 1. Yes" in by_id["waiting"]["screen"]
        assert "screen" not in by_id["finished"]

    @pytest.mark.asyncio
    async def test_the_listing_carries_screens_only_when_asked(self, temp_dir: Path):
        previous = get_registry()
        registry = SessionRegistry()
        set_registry(registry)
        try:
            session = waiting_session(temp_dir)
            registry._sessions["s"] = session
            handler = attach_handler(session, temp_dir)

            await handler._handle_message({"type": MessageType.LIST_SESSIONS})
            plain = handler._ws.send_json.await_args.args[0]
            await handler._handle_message({"type": MessageType.LIST_SESSIONS, "screens": True})
            with_screens = handler._ws.send_json.await_args.args[0]

            assert "screen" not in plain["sessions"][0]
            assert " Do you want to proceed?" in with_screens["sessions"][0]["screen"]
        finally:
            set_registry(previous)


class TestDialogOffers:
    LINES = [
        "  1. Old question's answer",
        " Do you want to proceed?",
        " ❯ 1. Yes",
        "   2. Yes, and always allow access to",
        "      work/ from this project",
        "   3. No",
        " Esc to cancel · Tab to amend",
    ]

    def test_an_option_on_show_under_its_key(self):
        assert dialog_offers(self.LINES, "1", "Yes")
        assert dialog_offers(self.LINES, "2", "Yes, and always allow access to")
        assert dialog_offers(self.LINES, "3", "No")

    def test_the_same_key_meaning_something_else(self):
        assert not dialog_offers(self.LINES, "2", "No")

    def test_no_dialog_on_screen(self):
        assert not dialog_offers(self.LINES[:-1], "1", "Yes")
        assert not dialog_offers(["❯ fix the tests", "esc to interrupt"], "1", "Yes")


class TestAnswerSession:
    @pytest.mark.asyncio
    async def test_types_the_key_and_clears_the_wait(self, temp_dir: Path):
        session = waiting_session(temp_dir)
        terminal = session.get_terminal(SessionKey.CLAUDE)
        terminal.controller = "desktop"

        assert await answer_session(session, "3", "No") is None

        terminal.pty.write.assert_awaited_once_with("3")
        assert session.attention is None
        assert terminal.controller == "desktop"

    @pytest.mark.asyncio
    async def test_refuses_when_the_dialog_has_changed(self, temp_dir: Path):
        session = waiting_session(temp_dir)
        terminal = session.get_terminal(SessionKey.CLAUDE)
        terminal.publish(
            "\x1b[2J\x1b[H Do you want to proceed?\r\n ❯ 1. Yes\r\n   2. No\r\n Esc to cancel"
        )

        assert await answer_session(session, "3", "No") == "the prompt on the session has changed"
        terminal.pty.write.assert_not_awaited()
        assert session.attention == NEEDS_INPUT

    @pytest.mark.asyncio
    async def test_refuses_anything_but_an_option_key(self, temp_dir: Path):
        session = waiting_session(temp_dir)
        assert await answer_session(session, "\x1b", "Yes") is not None
        assert await answer_session(session, "1\r", "Yes") is not None
        session.get_terminal(SessionKey.CLAUDE).pty.write.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_nothing_to_answer(self, temp_dir: Path):
        assert await answer_session(None, "1", "Yes") == "the session has ended"
        bare = PTYSession(id="bare", project_path=temp_dir)
        assert await answer_session(bare, "1", "Yes") == "the session has no running agent terminal"


class TestAnswerMessage:
    @pytest.mark.asyncio
    async def test_answers_a_session_the_sender_is_not_attached_to(self, temp_dir: Path):
        previous = get_registry()
        registry = SessionRegistry()
        set_registry(registry)
        try:
            phone_tab = PTYSession(id="phone-tab", project_path=temp_dir)
            phone_tab.add_terminal(SessionKey.CLAUDE, make_pty())
            elsewhere = waiting_session(temp_dir, "elsewhere")
            registry._sessions["elsewhere"] = elsewhere
            handler = attach_handler(phone_tab, temp_dir)

            await handler._handle_message({
                "type": MessageType.ANSWER_SESSION, "sessionId": "elsewhere",
                "key": "1", "label": "Yes",
            })

            elsewhere.get_terminal(SessionKey.CLAUDE).pty.write.assert_awaited_once_with("1")
            handler._ws.send_json.assert_any_await({
                "type": MessageType.ANSWER_RESULT, "sessionId": "elsewhere", "key": "1",
                "ok": True, "reason": None,
            })
        finally:
            set_registry(previous)

    @pytest.mark.asyncio
    async def test_a_refusal_is_said_out_loud(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir)
        session.add_terminal(SessionKey.CLAUDE, make_pty())
        handler = attach_handler(session, temp_dir)
        await handler._handle_message(
            {"type": MessageType.ANSWER_SESSION, "sessionId": "gone", "key": "1", "label": "Yes"}
        )
        handler._ws.send_json.assert_any_await({
            "type": MessageType.ANSWER_RESULT, "sessionId": "gone", "key": "1",
            "ok": False, "reason": "the session has ended",
        })

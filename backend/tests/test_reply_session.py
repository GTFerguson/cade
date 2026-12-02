"""Replying to a session's agent from the phone's queue, with no tab on it."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.protocol import MessageType, SessionKey
from backend.terminal.attention import IDLE, NEEDS_INPUT, apply_attention
from backend.terminal.reply import BracketedPasteWatch, reply_input, reply_to_session
from backend.terminal.sessions import PTYSession, SessionRegistry, get_registry, set_registry
from backend.tests.test_multi_client_attach import attach_handler, make_pty


class TestBracketedPasteWatch:
    def test_assumes_bracketed_paste_until_told_otherwise(self):
        assert BracketedPasteWatch().enabled is True

    def test_follows_the_last_switch_in_the_output(self):
        watch = BracketedPasteWatch()
        watch.feed("prompt\x1b[?2004l more")
        assert watch.enabled is False
        watch.feed("\x1b[?2004l then \x1b[?2004h")
        assert watch.enabled is True

    def test_a_switch_split_across_reads_is_seen(self):
        watch = BracketedPasteWatch()
        watch.feed("output \x1b[?20")
        watch.feed("04l rest")
        assert watch.enabled is False


class TestReplyInput:
    def test_a_bracketed_paste_then_enter(self):
        assert reply_input("yes, go on", True) == "\x1b[200~yes, go on\x1b[201~\r"

    def test_newlines_become_returns_inside_the_paste(self):
        assert reply_input("one\ntwo\r\nthree", True) == "\x1b[200~one\rtwo\rthree\x1b[201~\r"

    def test_plain_when_the_program_did_not_ask_for_brackets(self):
        assert reply_input("ok", False) == "ok\r"


class TestReplyToSession:
    @pytest.mark.asyncio
    async def test_types_the_reply_and_clears_the_finished_turn(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir)
        terminal = session.add_terminal(SessionKey.CLAUDE, make_pty())
        apply_attention(session, IDLE, "Tests pass. Next?")

        assert await reply_to_session(session, "start on the map fog") is True

        terminal.pty.write.assert_awaited_once_with("\x1b[200~start on the map fog\x1b[201~\r")
        assert session.attention is None

    @pytest.mark.asyncio
    async def test_does_not_take_over_the_terminal_size(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir)
        terminal = session.add_terminal(SessionKey.CLAUDE, make_pty())
        terminal.controller = "desktop"
        await reply_to_session(session, "ok")
        assert terminal.controller == "desktop"

    @pytest.mark.asyncio
    async def test_nothing_to_reply_to(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir)
        assert await reply_to_session(session, "ok") is False
        terminal = session.add_terminal(SessionKey.CLAUDE, make_pty())
        assert await reply_to_session(session, "   ") is False
        terminal.exited = True
        assert await reply_to_session(session, "ok") is False
        terminal.pty.write.assert_not_awaited()


class TestReplyMessage:
    @pytest.mark.asyncio
    async def test_replies_to_a_session_the_sender_is_not_attached_to(self, temp_dir: Path):
        previous = get_registry()
        registry = SessionRegistry()
        set_registry(registry)
        try:
            phone_tab = PTYSession(id="phone-tab", project_path=temp_dir)
            phone_tab.add_terminal(SessionKey.CLAUDE, make_pty())
            elsewhere = PTYSession(id="elsewhere", project_path=temp_dir)
            target = elsewhere.add_terminal(SessionKey.CLAUDE, make_pty())
            apply_attention(elsewhere, NEEDS_INPUT, "Waiting")
            registry._sessions["elsewhere"] = elsewhere
            handler = attach_handler(phone_tab, temp_dir)

            await handler._handle_message(
                {"type": MessageType.REPLY_SESSION, "sessionId": "elsewhere", "text": "go ahead"}
            )

            target.pty.write.assert_awaited_once_with("\x1b[200~go ahead\x1b[201~\r")
            assert elsewhere.attention is None
            handler._ws.send_json.assert_any_await(
                {"type": MessageType.REPLY_RESULT, "sessionId": "elsewhere", "ok": True, "reason": None}
            )
        finally:
            set_registry(previous)

    @pytest.mark.asyncio
    async def test_an_unknown_session_is_refused_out_loud(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir)
        terminal = session.add_terminal(SessionKey.CLAUDE, make_pty())
        handler = attach_handler(session, temp_dir)
        await handler._handle_message({"type": MessageType.REPLY_SESSION, "sessionId": "nope", "text": "x"})
        terminal.pty.write.assert_not_awaited()
        handler._ws.send_json.assert_any_await({
            "type": MessageType.REPLY_RESULT, "sessionId": "nope", "ok": False,
            "reason": "the session has ended",
        })

    @pytest.mark.asyncio
    async def test_a_session_without_an_agent_terminal_is_refused_out_loud(self, temp_dir: Path):
        previous = get_registry()
        registry = SessionRegistry()
        set_registry(registry)
        try:
            phone_tab = PTYSession(id="phone-tab", project_path=temp_dir)
            phone_tab.add_terminal(SessionKey.CLAUDE, make_pty())
            registry._sessions["bare"] = PTYSession(id="bare", project_path=temp_dir)
            handler = attach_handler(phone_tab, temp_dir)

            await handler._handle_message({"type": MessageType.REPLY_SESSION, "sessionId": "bare", "text": "x"})

            handler._ws.send_json.assert_any_await({
                "type": MessageType.REPLY_RESULT, "sessionId": "bare", "ok": False,
                "reason": "the session has no running agent terminal",
            })
        finally:
            set_registry(previous)

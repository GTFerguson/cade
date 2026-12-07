"""Replying to a session's agent from the phone's queue, with no tab on it."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.protocol import SessionKey
from backend.terminal.attention import IDLE, apply_attention
from backend.terminal.reply import BracketedPasteWatch, reply_input, reply_to_session
from backend.terminal.sessions import PTYSession
from backend.tests.test_attention import api_client  # noqa: F401
from backend.tests.test_multi_client_attach import make_pty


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

        assert await reply_to_session(session, "start on the map fog") is None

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
        assert await reply_to_session(session, "ok") == "the session has no running agent terminal"
        terminal = session.add_terminal(SessionKey.CLAUDE, make_pty())
        assert await reply_to_session(session, "   ") == "the reply is empty"
        terminal.exited = True
        assert await reply_to_session(session, "ok") == "the session has no running agent terminal"
        terminal.pty.write.assert_not_awaited()


class TestReplyEndpoint:
    def test_replies_to_any_session_over_http(self, api_client, temp_dir: Path):
        client, registry = api_client
        elsewhere = PTYSession(id="elsewhere", project_path=temp_dir)
        target = elsewhere.add_terminal(SessionKey.CLAUDE, make_pty())
        apply_attention(elsewhere, IDLE, "Done")
        registry._sessions["elsewhere"] = elsewhere

        res = client.post("/api/sessions/elsewhere/reply", json={"text": "go ahead"})

        assert res.json() == {"ok": True, "reason": None}
        target.pty.write.assert_awaited_once_with("\x1b[200~go ahead\x1b[201~\r")
        assert elsewhere.attention is None

    def test_refusals_are_said_out_loud(self, api_client, temp_dir: Path):
        client, registry = api_client
        registry._sessions["bare"] = PTYSession(id="bare", project_path=temp_dir)
        assert client.post("/api/sessions/nope/reply", json={"text": "x"}).json() == {
            "ok": False, "reason": "the session has ended",
        }
        assert client.post("/api/sessions/bare/reply", json={"text": "x"}).json() == {
            "ok": False, "reason": "the session has no running agent terminal",
        }

"""Naming who typed what before an agent reports an interrupted turn."""

from __future__ import annotations

import logging

import pytest

from backend.protocol import SessionKey
from backend.terminal.input_trace import REPORT_WINDOW_S, InputTrace, client_kind, summarise
from backend.terminal.reply import reply_to_session
from backend.terminal.sessions import PTYSession
from backend.tests.test_multi_client_attach import make_pty

CODEX_NOTICE = "\r\n■ Conversation interrupted - use /feedback if something went wrong\r\n"
CLAUDE_NOTICE = "\r\n  ⎿  Interrupted · What should Claude do instead?\r\n"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class TestSummarise:
    def test_names_the_keys_that_stop_a_turn(self):
        assert summarise("\x1b") == "ESC"
        assert summarise("\x03") == "^C"

    def test_typed_text_is_counted_not_kept(self):
        summary = summarise("\x1b[200~delete the branch\x1b[201~\r")
        assert summary == "paste(17) Enter"
        assert "delete" not in summarise("delete the branch\r")

    def test_what_the_terminal_sends_by_itself_is_told_apart_from_keys(self):
        assert summarise("\x1b[I") == "focus"
        assert summarise("\x1b[?1;2c") == "report"
        assert summarise("\x1b]11;rgb:0a0a/0a0a/0909\x1b\\") == "report"
        assert summarise("\x1b[<0;24;15M\x1b[<0;24;15m") == "mouse x2"
        assert summarise("\x1b[A") == "key [A"

    def test_an_escape_beside_a_report_still_shows(self):
        assert summarise("\x1b[?1;2c\x1b") == "report ESC"


class TestClientKind:
    def test_tells_a_phone_from_a_desktop(self):
        assert client_kind("Mozilla/5.0 (iPhone; CPU iPhone OS 19_0) Mobile/15E148 Safari") == "phone"
        assert client_kind("Mozilla/5.0 (X11; Linux x86_64) Chrome/140") == "desktop"
        assert client_kind(None) == "unknown"


class TestInputTrace:
    def test_an_interruption_is_logged_with_the_inputs_before_it(self, caplog):
        clock = Clock()
        trace = InputTrace(clock)
        trace.record("desktop tab aaaa", "hello\r")
        clock.now += 5
        trace.record("phone tab bbbb", "\x1b")
        clock.now += 0.2
        with caplog.at_level(logging.WARNING, logger="backend.terminal.input_trace"):
            assert trace.feed(CODEX_NOTICE, "session s1 (claude)") is True
        message = caplog.records[-1].getMessage()
        assert "session s1 (claude)" in message
        assert "phone tab bbbb: ESC" in message
        assert "desktop tab aaaa: text(5) Enter" in message

    def test_claude_codes_notice_counts_too(self):
        assert InputTrace(Clock()).feed(CLAUDE_NOTICE, "t") is True

    def test_ordinary_output_is_not_an_interruption(self):
        assert InputTrace(Clock()).feed("the run was not interrupted\r\n", "t") is False

    def test_a_notice_split_across_reads_is_seen(self):
        trace = InputTrace(Clock())
        assert trace.feed("■ Conversation inter", "t") is False
        assert trace.feed("rupted - use /feedback", "t") is True

    def test_an_interruption_nobody_typed_says_so(self, caplog):
        clock = Clock()
        trace = InputTrace(clock)
        trace.record("desktop tab aaaa", "\x1b")
        clock.now += REPORT_WINDOW_S + 1
        with caplog.at_level(logging.WARNING, logger="backend.terminal.input_trace"):
            trace.feed(CODEX_NOTICE, "t")
        assert "no input" in caplog.records[-1].getMessage()

    def test_a_repainted_notice_is_not_reported_twice(self):
        clock = Clock()
        trace = InputTrace(clock)
        trace.record("phone tab bbbb", "\x1b")
        assert trace.feed(CODEX_NOTICE, "t") is True
        clock.now += 2
        assert trace.feed(CODEX_NOTICE, "t") is False

    def test_a_second_interruption_after_new_input_is_reported(self):
        clock = Clock()
        trace = InputTrace(clock)
        trace.record("phone tab bbbb", "\x1b")
        assert trace.feed(CODEX_NOTICE, "t") is True
        clock.now += 2
        trace.record("phone tab bbbb", "\x1b")
        assert trace.feed(CODEX_NOTICE, "t") is True


class TestSessionWiring:
    @pytest.mark.asyncio
    async def test_a_queue_reply_is_recorded_on_the_agents_terminal(self, tmp_path):
        session = PTYSession(id="s1", project_path=tmp_path)
        terminal = session.add_terminal(SessionKey.CLAUDE, make_pty())
        assert await reply_to_session(session, "carry on") is None
        assert [(source, keys) for _, source, keys in terminal.input_trace.recent()] == [
            ("queue reply", "paste(8) Enter")
        ]
        assert "s1" in terminal.trace_label

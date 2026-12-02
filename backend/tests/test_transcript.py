"""Reading an agent's recent messages from its transcript, for the phone's queue."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.protocol import MessageType, SessionKey
from backend.terminal.sessions import PTYSession, SessionRegistry, get_registry, set_registry
from backend.terminal.transcript import (
    MAX_MESSAGE_TEXT,
    find_codex_rollout,
    page,
    parse_claude,
    parse_codex,
    read_messages,
    session_transcript,
)
from backend.tests.test_multi_client_attach import attach_handler, make_pty, sent


def jl(*entries: dict) -> list[str]:
    return [json.dumps(e) for e in entries]


# Shapes as Claude Code 2.1 writes them (content invented).
CLAUDE = jl(
    {"type": "user", "message": {"role": "user", "content": "fix the flaky reconnect test"}},
    {"type": "user", "isMeta": True, "message": {"role": "user", "content": "meta caveat"}},
    {"type": "user", "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
    {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": "hmm"}]}},
    {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "I'll read the test first."}]}},
    {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": "npx vitest run ws-client"}}]}},
    {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}},
    {"type": "assistant", "isSidechain": True, "message": {"role": "assistant", "content": [{"type": "text", "text": "subagent"}]}},
    {"type": "attachment"},
    {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "name": "AskUserQuestion", "input": {"questions": [{"question": "Red or blue?"}]}}]}},
    "not json",
)

# Shapes as Codex 0.172 writes them (content invented).
CODEX = jl(
    {"type": "session_meta", "payload": {"id": "t1", "cwd": "/p"}},
    {"type": "response_item", "payload": {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "rules"}]}},
    {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>x</environment_context>"}]}},
    {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "make notes.txt"}]}},
    {"type": "response_item", "payload": {"type": "reasoning", "summary": []}},
    {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command", "arguments": json.dumps({"cmd": "printf hello > notes.txt"})}},
    {"type": "response_item", "payload": {"type": "function_call_output", "output": "done"}},
    {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "apply_patch", "input": "*** Begin"}},
    {"type": "event_msg", "payload": {"type": "token_count"}},
    {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Created notes.txt."}]}},
)


class TestParse:
    def test_claude_code_prompts_replies_and_tool_calls_in_order(self):
        assert [(m.role, m.text) for m in parse_claude(CLAUDE)] == [
            ("user", "fix the flaky reconnect test"),
            ("assistant", "I'll read the test first."),
            ("tool", "Bash: npx vitest run ws-client"),
            ("tool", "Red or blue?"),
        ]

    def test_codex_prompts_replies_and_tool_calls_in_order(self):
        assert [(m.role, m.text) for m in parse_codex(CODEX)] == [
            ("user", "make notes.txt"),
            ("tool", "exec_command: printf hello > notes.txt"),
            ("tool", "apply_patch"),
            ("assistant", "Created notes.txt."),
        ]

    def test_a_long_message_is_cut_short(self):
        lines = jl({"type": "assistant", "message": {"content": [{"type": "text", "text": "x" * 10_000}]}})
        assert len(parse_claude(lines)[0].text) <= MAX_MESSAGE_TEXT + 2


class TestPage:
    msgs = list(range(50))

    def test_the_latest_page_by_default(self):
        assert page(self.msgs, None, 20) == (30, list(range(30, 50)))

    def test_the_page_before_a_given_index(self):
        assert page(self.msgs, 30, 20) == (10, list(range(10, 30)))
        assert page(self.msgs, 10, 20) == (0, list(range(0, 10)))
        assert page(self.msgs, 0, 20) == (0, [])


class TestRead:
    def test_reads_a_file_and_rereads_only_when_it_changes(self, tmp_path: Path):
        f = tmp_path / "t.jsonl"
        f.write_text("\n".join(CLAUDE) + "\n")
        assert len(read_messages(f, "claude-code")) == 4
        with patch("backend.terminal.transcript.parse_claude") as parse:
            read_messages(f, "claude-code")
        parse.assert_not_called()

    def test_a_missing_file_reads_as_empty(self, tmp_path: Path):
        assert read_messages(tmp_path / "gone.jsonl", "claude-code") == []

    def test_finds_a_codex_rollout_by_its_thread(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("CODEX_HOME", str(tmp_path))
        day = tmp_path / "sessions" / "2026" / "12" / "02"
        day.mkdir(parents=True)
        rollout = day / "rollout-2026-12-02T09-37-39-abc-123.jsonl"
        rollout.write_text("")
        assert find_codex_rollout("abc-123") == rollout
        assert find_codex_rollout("nope") is None
        assert find_codex_rollout("../x") is None

    def test_a_session_knows_its_transcript_from_its_hooks(self, tmp_path: Path):
        s = PTYSession(id="s", project_path=tmp_path)
        assert session_transcript(s) is None
        s.transcript_path = str(tmp_path / "t.jsonl")
        assert session_transcript(s) == (tmp_path / "t.jsonl", "claude-code")


class TestMessages:
    @pytest.mark.asyncio
    async def test_sends_the_latest_page_of_a_sessions_messages(self, temp_dir: Path):
        previous = get_registry()
        registry = SessionRegistry()
        set_registry(registry)
        try:
            f = temp_dir / "t.jsonl"
            f.write_text("\n".join(CLAUDE) + "\n")
            other = PTYSession(id="other", project_path=temp_dir)
            other.transcript_path = str(f)
            registry._sessions["other"] = other
            mine = PTYSession(id="mine", project_path=temp_dir)
            mine.add_terminal(SessionKey.CLAUDE, make_pty())
            handler = attach_handler(mine, temp_dir)

            await handler._handle_message(
                {"type": MessageType.GET_SESSION_MESSAGES, "sessionId": "other", "limit": 2}
            )

            reply = sent(handler._ws, MessageType.SESSION_MESSAGES)[-1]
            assert reply["sessionId"] == "other"
            assert reply["total"] == 4 and reply["start"] == 2
            assert [m["text"] for m in reply["messages"]] == ["Bash: npx vitest run ws-client", "Red or blue?"]
        finally:
            set_registry(previous)

    @pytest.mark.asyncio
    async def test_a_session_without_a_known_transcript_has_no_messages(self, temp_dir: Path):
        previous = get_registry()
        registry = SessionRegistry()
        set_registry(registry)
        try:
            s = PTYSession(id="s", project_path=temp_dir)
            s.add_terminal(SessionKey.CLAUDE, make_pty())
            registry._sessions["s"] = s
            handler = attach_handler(s, temp_dir)
            await handler._handle_message({"type": MessageType.GET_SESSION_MESSAGES, "sessionId": "s"})
            reply = sent(handler._ws, MessageType.SESSION_MESSAGES)[-1]
            assert reply["messages"] == [] and reply["total"] == 0
        finally:
            set_registry(previous)

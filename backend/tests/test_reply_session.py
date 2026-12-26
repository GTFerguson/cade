"""Replying to a session's agent from the phone's queue, with no tab on it."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.protocol import SessionKey
from backend.terminal.attention import IDLE, apply_attention
from backend.terminal import reply as reply_module
from backend.terminal.reply import (
    ANSWERING,
    QUEUED,
    BracketedPasteWatch,
    QueuedQuestion,
    answerer_options,
    question_state,
    reply_input,
    reply_to_session,
)
from backend.terminal.sessions import PTYSession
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


# Codex 0.179 with a question queued while it works, and its answerer once
# shift+← opens it: drawn in a scratch session on 19 Dec 2026.
CODEX_QUEUED = [
    "? Which colour do you prefer?",
    "",
    "  • Red",
    "  • Green",
    "",
    "◦ Working (23s • esc to interrupt) · 1 background terminal running",
    "",
    "• Queued follow-up inputs",
    "  ? 1 question · 12s",
    "    shift+← to answer",
    "",
    "› Ask Codex to do anything",
    "  ← for agents · ? for shortcuts",
]
CODEX_ANSWERER = [
    "◦ Working (23s • esc to interrupt) · 1 background terminal running",
    "",
    "• Queued follow-up inputs",
    "",
    "  Which colour do you prefer?",
    "",
    "  › 1. Red",
    "    2. Green, the one in the middle of the",
    "       spectrum",
    "    3. Other",
    "",
    "  enter submit   ^] skip   shift+→ main prompt",
]
CODEX_TYPED_ANSWERER = [
    "• Queued follow-up inputs",
    "",
    "  What name should the file have?",
    "",
    "  Type your answer",
    "",
    "  enter submit   ^] skip   shift+→ main prompt",
]


def draw(terminal, lines: list[str]) -> None:
    terminal.publish("\x1b[2J\x1b[H" + "\r\n".join(lines))


def codex_session(temp_dir: Path, answerer: list[str] | None = CODEX_ANSWERER):
    """A session whose Codex has a question queued; shift+← draws `answerer`."""
    session = PTYSession(id="s", project_path=temp_dir)
    terminal = session.add_terminal(SessionKey.CLAUDE, make_pty())
    draw(terminal, CODEX_QUEUED)

    async def typed(data: str) -> None:
        if data == "\x1b[1;2D" and answerer is not None:
            draw(terminal, answerer)

    terminal.pty.write.side_effect = typed
    return session, terminal


def written(terminal) -> list[str]:
    return [call.args[0] for call in terminal.pty.write.await_args_list]


class TestQueuedQuestionScreens:
    def test_tells_a_queued_question_from_an_open_answerer(self):
        assert question_state(CODEX_QUEUED) == QUEUED
        assert question_state(CODEX_ANSWERER) == ANSWERING
        assert question_state(CODEX_TYPED_ANSWERER) == ANSWERING
        assert question_state(["› Ask Codex to do anything", "  ← for agents"]) is None

    def test_reads_the_answerers_choices_with_a_wrapped_one_whole(self):
        assert answerer_options(CODEX_ANSWERER) == [
            ("1", "Red"),
            ("2", "Green, the one in the middle of the spectrum"),
            ("3", "Other"),
        ]
        assert answerer_options(CODEX_TYPED_ANSWERER) == []


class TestReplyToQueuedQuestion:
    @pytest.mark.asyncio
    async def test_a_choice_is_picked_by_its_number_in_the_answerer(self, temp_dir: Path):
        session, terminal = codex_session(temp_dir)
        assert await reply_to_session(session, "green, the one in the middle of the spectrum") is None
        assert written(terminal) == ["\x1b[1;2D", "2"]

    @pytest.mark.asyncio
    async def test_same_choices_on_a_different_question_do_not_accept_the_old_tap(self, temp_dir: Path):
        session, terminal = codex_session(temp_dir)
        draw(terminal, ["• Queued follow-up inputs", "  2 of 2", "", "  Delete the backup?", "",
                        "  › 1. Yes", "    2. No", "    3. Other", "", CODEX_ANSWERER[-1]])
        assert await reply_to_session(session, "Yes", QueuedQuestion("Run tests?", ["Yes", "No"]))
        assert written(terminal) == []

    @pytest.mark.asyncio
    async def test_button_uses_the_exact_choice_even_when_labels_differ_only_by_case(self, temp_dir: Path):
        session, terminal = codex_session(temp_dir)
        draw(terminal, ["• Queued follow-up inputs", "  Which folder?", "",
                        "  › 1. us", "    2. US", "    3. Other", "", CODEX_ANSWERER[-1]])
        assert await reply_to_session(session, "US", QueuedQuestion("Which folder?", ["us", "US"])) is None
        assert written(terminal) == ["2"]
        assert await reply_to_session(session, "US", QueuedQuestion("Which folder?", ["US", "us"]))
        assert written(terminal) == ["2"]

    @pytest.mark.asyncio
    async def test_a_stale_button_cannot_become_a_prompt_or_freeform_answer(self, temp_dir: Path):
        session, terminal = codex_session(temp_dir)
        draw(terminal, CODEX_ANSWERER)
        assert await reply_to_session(session, "S", QueuedQuestion("Which colour do you prefer?", ["S", "L"]))
        assert await reply_to_session(session, "Red", QueuedQuestion("Which colour do you prefer?", ["Red", "Blue"]))
        draw(terminal, ["› Ask anything"])
        assert await reply_to_session(session, "Red", QueuedQuestion("Which colour do you prefer?", ["Red", "Blue"]))
        assert written(terminal) == []
        draw(terminal, CODEX_ANSWERER)
        question = QueuedQuestion("Which colour do you prefer?", ["Red", "Green, the one in the middle of the spectrum"])
        assert await reply_to_session(session, "Red", question) is None
        assert written(terminal) == ["1"]

    @pytest.mark.asyncio
    async def test_anything_else_is_typed_under_other(self, temp_dir: Path):
        session, terminal = codex_session(temp_dir)
        assert await reply_to_session(session, "purple, please") is None
        assert written(terminal) == ["\x1b[1;2D", "3\x1b[200~purple, please\x1b[201~\r"]

    @pytest.mark.asyncio
    async def test_a_question_without_choices_takes_the_text(self, temp_dir: Path):
        session, terminal = codex_session(temp_dir, CODEX_TYPED_ANSWERER)
        assert await reply_to_session(session, "notes.txt") is None
        assert written(terminal) == ["\x1b[1;2D", "\x1b[200~notes.txt\x1b[201~\r"]

    @pytest.mark.asyncio
    async def test_an_answerer_already_open_is_not_opened_again(self, temp_dir: Path):
        session, terminal = codex_session(temp_dir)
        draw(terminal, CODEX_ANSWERER)
        assert await reply_to_session(session, "Red") is None
        assert written(terminal) == ["1"]

    @pytest.mark.asyncio
    async def test_says_so_when_the_answerer_does_not_open(self, temp_dir: Path, monkeypatch):
        monkeypatch.setattr(reply_module, "ANSWERER_WAIT_SECONDS", 0.05)
        session, terminal = codex_session(temp_dir, answerer=None)
        apply_attention(session, "input", "Waiting for approval")
        assert await reply_to_session(session, "Red") == "Codex did not open its question"
        assert written(terminal) == ["\x1b[1;2D"]
        assert session.attention == "input"


class TestReplyEndpoint:
    def test_queued_tap_checks_the_wrapped_question_and_options(self, api_client, temp_dir: Path):
        client, registry = api_client
        session, terminal = codex_session(temp_dir)
        registry._sessions["s"] = session
        draw(terminal, ["• Queued follow-up inputs", "  1 of 2", "", "  Run the", "  tests?", "",
                        "  › 1. Yes", "    2. No", "    3. Other", "", CODEX_ANSWERER[-1]])
        question = {"title": "Run the tests?", "options": ["Yes", "No"]}
        response = client.post("/api/sessions/s/reply", json={"text": "Yes", "question": question})
        assert response.json() == {"ok": True, "reason": None}
        assert written(terminal) == ["1"]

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

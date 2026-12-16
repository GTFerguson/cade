"""Tests for agent attention state: hook mapping, session resolution,
clearing on input, and the HTTP route that hooks post to."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.protocol import MessageType, SessionKey
from backend.terminal.attention import (
    IDLE,
    NEEDS_INPUT,
    PERMISSION,
    QUESTION,
    WORKING,
    AttentionEvent,
    TitleScanner,
    apply_attention,
    attention_after_keystroke,
    attention_from_event,
    attention_kind,
    attention_message,
    attention_text,
    ensure_working_watch,
    prompt_text,
    is_user_typing,
    next_attention,
    resolve_session,
    session_name,
    session_title,
    title_in_output,
    title_names_thread,
    bind_codex_thread,
    title_transition,
)
from backend.terminal.sessions import PTYSession
from backend.tests.test_multi_client_attach import attach_handler, make_pty, sent


class TestMapping:
    @pytest.mark.parametrize(
        "event,kind,expected",
        [
            ("Notification", "permission_prompt", NEEDS_INPUT),
            ("Notification", "elicitation_dialog", NEEDS_INPUT),
            ("Notification", "idle_prompt", IDLE),
            ("Notification", "auth_success", False),
            ("Stop", None, IDLE),
            ("UserPromptSubmit", None, WORKING),
            ("PostToolUse", None, WORKING),
            ("agent-turn-complete", None, IDLE),
            ("SomethingElse", None, False),
        ],
    )
    def test_hook_events_map_to_states(self, event, kind, expected):
        e = AttentionEvent(session_id="s", cwd=None, event=event, notification_type=kind)
        assert attention_from_event(e) == expected


class TestKind:
    @pytest.mark.parametrize(
        "event,kind,expected",
        [
            ("Notification", "permission_prompt", PERMISSION),
            ("Notification", "elicitation_dialog", QUESTION),
            ("Notification", "idle_prompt", None),
            ("Stop", None, None),
            ("input", None, None),
        ],
    )
    def test_hook_events_say_what_a_waiting_agent_wants(self, event, kind, expected):
        e = AttentionEvent(session_id="s", cwd=None, event=event, notification_type=kind)
        assert attention_kind(e) == expected

    def test_a_permission_request_names_the_kind_by_its_tool(self):
        # Claude Code's questions arrive as permission prompts too; only the
        # tool tells them apart.
        ask = AttentionEvent(session_id="s", cwd=None, event="PermissionRequest", tool_name="AskUserQuestion")
        bash = AttentionEvent(session_id="s", cwd=None, event="PermissionRequest", tool_name="Bash")
        assert attention_kind(ask) == QUESTION
        assert attention_kind(bash) == PERMISSION
        assert attention_from_event(bash) == NEEDS_INPUT


class TestPromptText:
    def test_names_the_tool_and_what_it_would_do(self):
        assert prompt_text("Bash", {"command": "touch a.txt", "description": "Create a"}) == "Bash: touch a.txt"
        assert prompt_text("Edit", {"file_path": "/p/x.py", "old_string": "a"}) == "Edit: /p/x.py"
        assert prompt_text("mcp__srv__do", {"n": 1}) == "mcp__srv__do"

    def test_a_question_is_its_first_question(self):
        tool_input = {"questions": [{"question": "Red or blue?", "options": []}]}
        assert prompt_text("AskUserQuestion", tool_input) == "Red or blue?"
        assert prompt_text("AskUserQuestion", {}) == "Claude has a question"

    def test_a_long_command_is_cut_short(self):
        assert len(prompt_text("Bash", {"command": "x" * 1000})) == 160

    def test_a_long_closing_reply_is_kept_but_bounded(self):
        stop = AttentionEvent(session_id="s", cwd=None, event="Stop", message="x" * 10_000)
        assert len(attention_text(stop)) == 4000

    def test_only_a_permission_request_replaces_the_message(self):
        note = AttentionEvent(session_id="s", cwd=None, event="Notification", message="hi")
        req = AttentionEvent(session_id="s", cwd=None, event="PermissionRequest", tool_name="Bash", tool_input={"command": "ls"})
        assert attention_text(note) == "hi"
        assert attention_text(req) == "Bash: ls"


class TestTransitions:
    def _event(self, name: str) -> AttentionEvent:
        return AttentionEvent(session_id="s", cwd=None, event=name)

    def test_finished_tool_call_resumes_working(self):
        assert next_attention(None, self._event("PostToolUse")) == WORKING

    def test_finished_tool_call_does_not_hide_a_pending_prompt(self):
        assert next_attention(NEEDS_INPUT, self._event("PostToolUse")) is False

    def test_stop_ends_a_working_turn(self):
        assert next_attention(WORKING, self._event("Stop")) == IDLE

    def _idle_reminder(self) -> AttentionEvent:
        return AttentionEvent(
            session_id="s", cwd=None, event="Notification", notification_type="idle_prompt"
        )

    @pytest.mark.parametrize("current", [IDLE, NEEDS_INPUT, None])
    def test_idle_reminder_says_nothing_new(self, current):
        """Claude Code sends it a minute after every turn that ends unanswered.

        It is not a question: a finished tab stays finished, a real prompt
        stays a prompt, and a tab the user has already looked at stays clear.
        """
        assert next_attention(current, self._idle_reminder()) is False

    def test_idle_reminder_ends_a_turn_whose_stop_was_missed(self):
        assert next_attention(WORKING, self._idle_reminder()) == IDLE

    @pytest.mark.parametrize(
        "current,expected",
        [(NEEDS_INPUT, None), (IDLE, None), (None, None), (WORKING, WORKING)],
    )
    def test_keystroke_clears_waiting_states_but_not_a_running_turn(self, current, expected):
        assert attention_after_keystroke(current) == expected


class TestWorkingWatch:
    @pytest.mark.asyncio
    async def test_working_is_dropped_once_the_terminal_goes_quiet(self, temp_dir: Path):
        session = PTYSession(id="quiet", project_path=temp_dir)
        session.add_terminal(SessionKey.CLAUDE, make_pty())
        apply_attention(session, WORKING, None)
        with (
            patch("backend.terminal.attention.WORKING_POLL_SECONDS", 0.01),
            patch("backend.terminal.attention.WORKING_SILENCE_SECONDS", 0.03),
        ):
            ensure_working_watch(session)
            await asyncio.sleep(0.2)
        assert session.attention is None

    @pytest.mark.asyncio
    async def test_working_survives_while_output_keeps_coming(self, temp_dir: Path):
        session = PTYSession(id="busy", project_path=temp_dir)
        terminal = session.add_terminal(SessionKey.CLAUDE, make_pty())
        apply_attention(session, WORKING, None)
        with (
            patch("backend.terminal.attention.WORKING_POLL_SECONDS", 0.01),
            patch("backend.terminal.attention.WORKING_SILENCE_SECONDS", 0.05),
        ):
            ensure_working_watch(session)
            for _ in range(15):
                terminal.publish("spinner frame")
                await asyncio.sleep(0.01)
            assert session.attention == WORKING
            # Let the watcher finish so it does not outlive the test.
            await asyncio.sleep(0.2)
        assert session.attention is None


class TestTitleScanner:
    def test_reads_bel_and_st_terminated_titles(self):
        scanner = TitleScanner()
        assert scanner.feed("a\x1b]0;first\x07b\x1b]2;second\x1b\\c") == ["first", "second"]

    def test_title_split_across_chunks_is_reassembled(self):
        scanner = TitleScanner()
        assert scanner.feed("output\x1b]0;[ ! ] Action") == []
        assert scanner.feed(" Required\x07more") == ["[ ! ] Action Required"]

    def test_escape_split_from_its_introducer(self):
        scanner = TitleScanner()
        assert scanner.feed("output\x1b") == []
        assert scanner.feed("]0;late\x07") == ["late"]

    def test_other_osc_sequences_are_not_titles(self):
        scanner = TitleScanner()
        assert scanner.feed("\x1b]8;;http://x\x07link\x1b]8;;\x07") == []

    def test_an_unterminated_sequence_does_not_grow_without_bound(self):
        scanner = TitleScanner()
        scanner.feed("\x1b]0;" + "x" * 10_000)
        assert scanner.feed("\x1b]0;ok\x07") == ["ok"]


class TestTitleTransition:
    @pytest.mark.parametrize("title", ["[ ! ] Action Required", "[ . ] Action Required"])
    def test_codex_prompt_title_means_needs_input(self, title):
        assert title_transition(False, title, None) == (True, NEEDS_INPUT)
        assert title_transition(False, title, WORKING) == (True, NEEDS_INPUT)

    def test_prompt_title_followed_by_the_thread_name_means_needs_input(self):
        # Codex joins its title items, so the prompt marker is followed by
        # the thread name.
        title = "[ ! ] Action Required | Review maker checklist"
        assert title_transition(False, title, None) == (True, NEEDS_INPUT)

    def test_a_thread_merely_named_like_the_prompt_is_a_session_name(self):
        assert title_transition(False, "Action required fields in the form", None) == (False, False)

    def test_prompt_title_is_reasserted_after_a_keystroke_cleared_it(self):
        # Arrow keys inside the prompt clear the state; the blinking title
        # arrives again and must put it back.
        assert title_transition(True, "[ . ] Action Required", None) == (True, NEEDS_INPUT)

    def test_leaving_the_prompt_resumes_the_turn(self):
        assert title_transition(True, "⠋ fix the tabs", NEEDS_INPUT) == (False, WORKING)
        assert title_transition(True, "⠋ fix the tabs", None) == (False, WORKING)

    def test_leaving_the_prompt_does_not_undo_a_finished_turn(self):
        assert title_transition(True, "fix the tabs", IDLE) == (False, False)

    def test_ordinary_titles_leave_a_hook_set_prompt_alone(self):
        # Claude Code keeps retitling while its own permission prompt is open.
        assert title_transition(False, "✳ fix the tabs", NEEDS_INPUT) == (False, False)
        assert title_transition(False, "✳ fix the tabs", WORKING) == (False, False)


class TestTitleDrivenAttention:
    @staticmethod
    def pty_emitting(chunks: list[str]) -> AsyncMock:
        pty = make_pty()

        async def read():
            for chunk in chunks:
                yield chunk
                await asyncio.sleep(0)
            await asyncio.sleep(3600)

        pty.read = read
        return pty

    @pytest.mark.asyncio
    async def test_agent_terminal_title_sets_needs_input_and_pushes_once(self, temp_dir: Path):
        session = PTYSession(id="codex", project_path=temp_dir, label="cade")
        pty = self.pty_emitting([
            "\x1b]0;[ ! ] Action Required\x07",
            "\x1b]0;[ . ] Action Required\x07",
            "\x1b]0;[ ! ] Action Required\x07",
        ])
        with patch("backend.push.PushService.send", new_callable=AsyncMock) as send:
            terminal = session.add_terminal(SessionKey.CLAUDE, pty)
            terminal.ensure_reader()
            await asyncio.sleep(0.05)
            terminal.output_task.cancel()
        assert session.attention == NEEDS_INPUT
        assert session.attention_kind == PERMISSION
        assert send.await_count == 1
        assert send.await_args.args[0]["title"] == "cade: needs you"

    @pytest.mark.asyncio
    async def test_title_moving_on_marks_the_session_working(self, temp_dir: Path):
        session = PTYSession(id="codex", project_path=temp_dir)
        pty = self.pty_emitting([
            "\x1b]0;[ ! ] Action Required\x07",
            "\x1b]0;⠋ fix the tabs\x07",
        ])
        with patch("backend.push.PushService.send", new_callable=AsyncMock):
            terminal = session.add_terminal(SessionKey.CLAUDE, pty)
            terminal.ensure_reader()
            await asyncio.sleep(0.05)
            terminal.output_task.cancel()
        assert session.attention == WORKING
        apply_attention(session, None, None)  # stop the silence watcher

    @pytest.mark.asyncio
    async def test_manual_shell_titles_are_ignored(self, temp_dir: Path):
        session = PTYSession(id="shell", project_path=temp_dir)
        pty = self.pty_emitting(["\x1b]0;Action Required\x07"])
        terminal = session.add_terminal(SessionKey.MANUAL, pty)
        terminal.ensure_reader()
        await asyncio.sleep(0.05)
        terminal.output_task.cancel()
        assert session.attention is None


class TestUserTyping:
    """Input reaches a session from the terminal emulator as well as the user."""

    @pytest.mark.parametrize(
        "data",
        [
            "\x1b[I",                    # terminal gained focus
            "\x1b[O",                    # terminal lost focus
            "\x1b[12;40R",               # cursor position report
            "\x1b[?1;2c",                # device attributes
            "\x1b[>0;276;0c",            # secondary device attributes
            "\x1b[0n",                   # device status
            "\x1b[?2026;2$y",            # mode report
            "\x1b[?1u",                  # keyboard protocol report
            "\x1b[8;24;80t",             # window size report
            "\x1b]11;rgb:0a0a/0a0a/0909\x1b\\",  # background colour reply
            "\x1b]10;rgb:f8f8/f6f6/f2f2\x07",    # foreground colour reply
            "\x1bP>|xterm.js(5.5.0)\x1b\\",      # terminal version reply
            "\x1b[<0;10;5M",             # mouse press
            "\x1b[<0;10;5m",             # mouse release
            "\x1b[<64;10;5M",            # wheel
            "\x1b[I\x1b[12;40R",         # several in one write
            "",
        ],
    )
    def test_terminal_reports_are_not_typing(self, data):
        assert is_user_typing(data) is False

    @pytest.mark.parametrize(
        "data",
        ["y", "\r", "hello", "\x1b", "\x1b[A", "\x1b[B", "\x03", "\t", "1", "\x1b[I y", "\x1b[13;2u"],
    )
    def test_keys_are_typing(self, data):
        assert is_user_typing(data) is True


class TestResolve:
    def test_prefers_session_id(self, temp_dir: Path):
        a = PTYSession(id="a", project_path=temp_dir)
        b = PTYSession(id="b", project_path=temp_dir)
        assert resolve_session([a, b], "b", str(temp_dir)) is b

    def test_falls_back_to_unique_cwd(self, temp_dir: Path):
        other = temp_dir / "other"
        other.mkdir()
        a = PTYSession(id="a", project_path=temp_dir)
        b = PTYSession(id="b", project_path=other)
        assert resolve_session([a, b], None, str(other)) is b

    def test_ambiguous_cwd_resolves_nothing(self, temp_dir: Path):
        a = PTYSession(id="a", project_path=temp_dir)
        b = PTYSession(id="b", project_path=temp_dir)
        assert resolve_session([a, b], None, str(temp_dir)) is None


class TestResolveCodexThread:
    """Codex can run every thread in one server, which runs the hook with the
    environment of the session that started it: the thread says which
    session, the injected id does not."""

    def sessions(self, temp_dir: Path):
        a = PTYSession(id="a", project_path=temp_dir, agent_title="Review box score | proj")
        b = PTYSession(id="b", project_path=temp_dir, agent_title="Fix shooter latency | proj")
        c = PTYSession(id="c", project_path=temp_dir)
        return a, b, c

    def test_the_session_titled_with_the_thread_wins_over_the_injected_id(self, temp_dir: Path):
        a, b, c = self.sessions(temp_dir)
        found = resolve_session([a, b, c], "a", str(temp_dir), "t-2", "Fix shooter latency")
        assert found is b

    def test_a_dead_injected_id_and_a_shared_folder_still_resolve(self, temp_dir: Path):
        a, b, c = self.sessions(temp_dir)
        assert resolve_session([a, b, c], "gone", str(temp_dir), "t-1", "Review box score") is a

    def test_a_session_known_to_run_the_thread_is_found_without_a_title(self, temp_dir: Path):
        a, b, c = self.sessions(temp_dir)
        c.codex_thread_id = "t-3"
        assert resolve_session([a, b, c], None, str(temp_dir), "t-3", None) is c

    def test_two_sessions_showing_the_thread_resolve_nothing(self, temp_dir: Path):
        a, b, c = self.sessions(temp_dir)
        b.agent_title = a.agent_title
        assert resolve_session([a, b, c], None, str(temp_dir), "t-1", "Review box score") is None

    def test_a_title_in_another_project_is_not_matched(self, temp_dir: Path):
        other = temp_dir / "other"
        other.mkdir()
        a = PTYSession(id="a", project_path=other, agent_title="Review box score | other")
        b = PTYSession(id="b", project_path=temp_dir)
        c = PTYSession(id="c", project_path=temp_dir)
        assert resolve_session([a, b, c], None, str(temp_dir), "t-1", "Review box score") is None

    def test_a_label_is_too_stale_to_place_a_thread_by(self, temp_dir: Path):
        a = PTYSession(id="a", project_path=temp_dir, label="Review box score | proj")
        b = PTYSession(id="b", project_path=temp_dir)
        assert resolve_session([a, b], None, str(temp_dir), "t-1", "Review box score") is None

    def test_binding_a_thread_takes_it_from_any_other_session(self, temp_dir: Path):
        a, b, _ = self.sessions(temp_dir)
        a.codex_thread_id = "t-1"
        bind_codex_thread([a, b], b, "t-1")
        assert (a.codex_thread_id, b.codex_thread_id) == (None, "t-1")


class TestSessionTitle:
    @pytest.mark.parametrize(
        ("raw", "name"),
        [
            ("\u2733 Fix the login bug", "Fix the login bug"),
            ("[ ! ] Action Required | Review maker shots | airplai", "Review maker shots | airplai"),
            ("Action Required: Review maker shots", "Review maker shots"),
            ("Action required items for launch", "Action required items for launch"),
            ("[ . ] Action Required", None),
            ("gary@box: ~/projects/cade", None),
            ("~/projects/cade", None),
            ("Claude Code", None),
            ("  ", None),
        ],
    )
    def test_reads_the_name_out_of_a_terminal_title(self, raw, name):
        assert session_title(raw) == name

    def test_a_cut_thread_name_still_matches_its_title(self):
        assert title_names_thread("Review maker shoo\u2026 | airplai", "Review maker shooter handoff")
        assert title_names_thread("Review maker shots | airplai", "review maker shots")
        assert not title_names_thread("Review maker shots | airplai", "Review maker")
        assert not title_names_thread("Review maker shots | airplai", "")

    def test_the_backend_follows_the_title_and_keeps_it_through_a_prompt(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir)
        terminal = session.add_terminal(SessionKey.CLAUDE, make_pty())
        with patch("backend.terminal.attention.announce_attention", new=MagicMock()), \
                patch("backend.terminal.attention.asyncio.create_task", new=MagicMock()):
            terminal.title_watch.feed("\x1b]0;Review maker shots | airplai\x07")
            assert session.agent_title == "Review maker shots | airplai"
            terminal.title_watch.feed("\x1b]0;[ ! ] Action Required\x07")
            assert session.agent_title == "Review maker shots | airplai"
            terminal.title_watch.feed("\x1b]0;[ ! ] Action Required | Fix latency | airplai\x07")
            assert session.agent_title == "Fix latency | airplai"

    def test_the_name_is_found_again_in_kept_output(self):
        chunks = ["text \x1b]0;First name\x07 more", "\x1b]0;Second", " name\x07", "\x1b]0;[ ! ] Action Required\x07"]
        assert title_in_output(chunks) == "Second name"
        assert title_in_output(["no titles here"]) is None

    def test_a_session_is_called_by_the_users_name_then_the_agents_then_the_folder(self, temp_dir: Path):
        s = PTYSession(id="s", project_path=temp_dir)
        assert session_name(s) == temp_dir.name
        s.label = "Action Required | Stale name"
        assert session_name(s) == "Stale name"
        s.agent_title = "Fresh name"
        assert session_name(s) == "Fresh name"
        s.label, s.label_custom = "mine", True
        assert session_name(s) == "mine"


class TestApply:
    def test_reports_change_only_when_state_moves(self, temp_dir: Path):
        s = PTYSession(id="a", project_path=temp_dir)
        assert apply_attention(s, NEEDS_INPUT, "Allow Bash?") is True
        assert apply_attention(s, NEEDS_INPUT, "Allow Bash?") is False
        assert apply_attention(s, None, None) is True
        assert s.attention_message is None


    def test_kind_is_kept_only_while_waiting(self, temp_dir: Path):
        s = PTYSession(id="a", project_path=temp_dir)
        apply_attention(s, NEEDS_INPUT, "Allow Bash?", PERMISSION)
        assert s.attention_kind == PERMISSION
        assert attention_message(s)["kind"] == PERMISSION
        apply_attention(s, IDLE, None, PERMISSION)
        assert s.attention_kind is None

    def test_a_new_kind_is_a_change(self, temp_dir: Path):
        s = PTYSession(id="a", project_path=temp_dir)
        apply_attention(s, NEEDS_INPUT, "Waiting", None)
        assert apply_attention(s, NEEDS_INPUT, "Waiting", QUESTION) is True

    def test_the_same_wait_keeps_its_place(self, temp_dir: Path):
        s = PTYSession(id="a", project_path=temp_dir)
        apply_attention(s, NEEDS_INPUT, "Allow Bash?", PERMISSION)
        since = s.attention_at
        apply_attention(s, NEEDS_INPUT, "Allow Edit?", PERMISSION)
        assert s.attention_at == since
        apply_attention(s, IDLE, None)
        assert s.attention_at >= since


class TestRename:
    def test_set_label_renames_the_session(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir)
        session.add_terminal(SessionKey.CLAUDE, make_pty())
        handler = attach_handler(session, temp_dir)
        handler._handle_set_label({"label": "  api server  "})
        assert session.label == "api server"

    def test_blank_label_clears_it(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir, label="old")
        session.add_terminal(SessionKey.CLAUDE, make_pty())
        handler = attach_handler(session, temp_dir)
        handler._handle_set_label({"label": "   "})
        assert session.label is None


    def test_a_typed_name_is_not_replaced_by_a_title_another_device_read(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir)
        session.add_terminal(SessionKey.CLAUDE, make_pty())
        handler = attach_handler(session, temp_dir)
        handler._handle_set_label({"label": "mine", "labelCustom": True})
        assert (session.label, session.label_custom) == ("mine", True)
        handler._handle_set_label({"label": "Review maker shots", "labelCustom": False})
        assert (session.label, session.label_custom) == ("mine", True)
        handler._handle_set_label({"label": "airplai"})
        assert (session.label, session.label_custom) == ("mine", True)
        handler._handle_set_label({"label": "renamed", "labelCustom": True})
        assert session.label == "renamed"


class TestHandler:
    @pytest.mark.asyncio
    async def test_input_clears_attention_and_tells_everyone(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir)
        session.add_terminal(SessionKey.CLAUDE, make_pty())
        apply_attention(session, NEEDS_INPUT, "Allow?")
        desktop = attach_handler(session, temp_dir)
        phone = attach_handler(session, temp_dir)

        await phone._handle_input({"type": MessageType.INPUT, "data": "y"})

        assert session.attention is None
        for h in (desktop, phone):
            frames = sent(h._ws, MessageType.SESSION_ATTENTION)
            assert frames[-1]["attention"] is None

    @pytest.mark.asyncio
    async def test_switching_to_a_tab_does_not_clear_its_status(self, temp_dir: Path):
        # The terminal reports gaining focus by writing to the session; that
        # is not the user answering anything.
        session = PTYSession(id="s", project_path=temp_dir)
        session.add_terminal(SessionKey.CLAUDE, make_pty())
        apply_attention(session, NEEDS_INPUT, "Allow?")
        h = attach_handler(session, temp_dir)
        await h._handle_input({"type": MessageType.INPUT, "data": "\x1b[I"})
        assert session.attention == NEEDS_INPUT
        apply_attention(session, IDLE, None)
        await h._handle_input({"type": MessageType.INPUT, "data": "\x1b[O\x1b[12;40R"})
        assert session.attention == IDLE

    async def test_input_does_not_end_a_running_turn(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir)
        session.add_terminal(SessionKey.CLAUDE, make_pty())
        apply_attention(session, WORKING, None)
        h = attach_handler(session, temp_dir)

        await h._handle_input({"type": MessageType.INPUT, "data": "queued follow-up"})

        assert session.attention == WORKING

    @pytest.mark.asyncio
    async def test_joining_client_learns_current_attention(self, temp_dir: Path):
        session = PTYSession(id="s", project_path=temp_dir)
        session.add_terminal(SessionKey.CLAUDE, make_pty())
        apply_attention(session, IDLE, "done")
        h = attach_handler(session, temp_dir)
        await h._attach_terminal(SessionKey.CLAUDE)
        frame = sent(h._ws, MessageType.SESSION_ATTENTION)[0]
        assert frame["attention"] == IDLE
        assert frame["message"] == "done"
        await h._cleanup()


class TestRoute:
    def test_unknown_session_is_404(self, api_client):
        client, _ = api_client
        res = client.post("/api/sessions/attention", json={"session_id": "nope", "event": "Stop"})
        assert res.status_code == 404

    def test_a_codex_turn_reaches_its_own_session_among_several_in_a_project(
        self, api_client, temp_dir: Path, monkeypatch
    ):
        # Codex ran the hook from its shared server: the injected id is a
        # session that has closed, and three sessions share the folder.
        client, registry = api_client
        codex = temp_dir / "codex-home"
        codex.mkdir()
        (codex / "session_index.jsonl").write_text(
            '{"id": "t-1", "thread_name": "Review box score"}\n'
            '{"id": "t-2", "thread_name": "Fix shooter latency"}\n'
        )
        monkeypatch.setenv("CODEX_HOME", str(codex))
        a = PTYSession(id="a", project_path=temp_dir, agent_title="Review box score | proj")
        b = PTYSession(id="b", project_path=temp_dir, agent_title="Fix shooter latency | proj")
        c = PTYSession(id="c", project_path=temp_dir)
        registry._sessions.update(a=a, b=b, c=c)

        with patch("backend.push.PushService.send", new_callable=AsyncMock):
            res = client.post("/api/sessions/attention", json={
                "session_id": "closed-long-ago", "cwd": str(temp_dir), "event": "agent-turn-complete",
                "thread_id": "t-2", "message": "Latency is fixed.",
            })
        assert res.status_code == 200
        assert (b.attention, b.attention_message, b.codex_thread_id) == (IDLE, "Latency is fixed.", "t-2")
        assert (a.attention, a.codex_thread_id, c.attention) == (None, None, None)

    def test_sets_state_and_pushes_for_needs_input(self, api_client, temp_dir: Path):
        client, registry = api_client
        session = PTYSession(id="live", project_path=temp_dir, label="cade")
        registry._sessions["live"] = session

        with patch("backend.push.PushService.send", new_callable=AsyncMock) as send:
            res = client.post("/api/sessions/attention", json={
                "session_id": "live", "event": "Notification",
                "notification_type": "permission_prompt", "message": "Allow Bash?",
            })
        assert res.json() == {"status": "ok", "attention": NEEDS_INPUT}
        assert session.attention == NEEDS_INPUT
        assert session.attention_kind == PERMISSION
        payload = send.await_args.args[0]
        assert payload["title"] == "cade: needs you"
        assert payload["sessionId"] == "live"

    def test_permission_request_waits_for_the_notification_to_push(self, api_client, temp_dir: Path):
        client, registry = api_client
        session = PTYSession(id="live", project_path=temp_dir, label="cade")
        registry._sessions["live"] = session

        with patch("backend.push.PushService.send", new_callable=AsyncMock) as send:
            res = client.post("/api/sessions/attention", json={
                "session_id": "live", "event": "PermissionRequest",
                "tool_name": "AskUserQuestion",
                "tool_input": {"questions": [{"question": "Red or blue?"}]},
            })
            assert res.json() == {"status": "ok", "attention": NEEDS_INPUT}
            assert session.attention_kind == QUESTION
            assert session.attention_message == "Red or blue?"
            # Answered at the desk within Claude Code's delay: no buzz.
            assert send.await_count == 0

            client.post("/api/sessions/attention", json={
                "session_id": "live", "event": "Notification",
                "notification_type": "permission_prompt", "message": "Claude needs your permission",
            })
        # Still waiting: now the phone hears, with the question kept.
        assert send.await_count == 1
        assert send.await_args.args[0]["body"] == "Red or blue?"
        assert session.attention_kind == QUESTION
        assert session.attention_message == "Red or blue?"

    def test_any_hook_records_where_the_transcript_is(self, api_client, temp_dir: Path):
        client, registry = api_client
        session = PTYSession(id="live", project_path=temp_dir)
        registry._sessions["live"] = session
        res = client.post("/api/sessions/attention", json={
            "session_id": "live", "event": "PreToolUse", "transcript_path": "/t/abc.jsonl",
        })
        assert res.json() == {"status": "ignored"}
        assert session.transcript_path == "/t/abc.jsonl"
        client.post("/api/sessions/attention", json={
            "session_id": "live", "event": "agent-turn-complete", "thread_id": "abc-123",
        })
        assert session.codex_thread_id == "abc-123"

    def test_irrelevant_event_is_ignored(self, api_client):
        client, _ = api_client
        res = client.post("/api/sessions/attention", json={"event": "PreToolUse"})
        assert res.json() == {"status": "ignored"}

    def test_listing_includes_attention(self, api_client, temp_dir: Path):
        client, registry = api_client
        session = PTYSession(id="live", project_path=temp_dir)
        session.add_terminal(SessionKey.CLAUDE, make_pty())
        apply_attention(session, IDLE, None)
        registry._sessions["live"] = session
        res = client.get("/api/sessions")
        listed = res.json()["sessions"][0]
        assert listed["attention"] == IDLE
        assert listed["attentionKind"] is None
        assert listed["attentionAt"] == session.attention_at

    def test_ending_a_session_nothing_is_attached_to(self, api_client, temp_dir: Path):
        client, registry = api_client
        session = PTYSession(id="left", project_path=temp_dir)
        session.add_terminal(SessionKey.CLAUDE, make_pty())
        registry._sessions["left"] = session
        assert client.delete("/api/sessions/left").json() == {"status": "ended"}
        assert registry.get("left") is None

    def test_ending_a_session_closes_the_tabs_attached_to_it(self, api_client, temp_dir: Path):
        """The phone ends sessions the desktop has open. A tab left on an
        ended session would make it again under the same id on its next
        reconnect, so each attached tab is told to close."""
        client, registry = api_client
        session = PTYSession(id="live", project_path=temp_dir)
        session.add_terminal(SessionKey.CLAUDE, make_pty())

        class Tab:
            def __init__(self) -> None:
                self.sent: list[dict] = []

            async def send_json(self, frame: dict) -> None:
                self.sent.append(frame)

        class DeadTab:
            async def send_json(self, frame: dict) -> None:
                raise RuntimeError("socket closed")

        tab = Tab()
        session.connected_clients.update({tab, DeadTab()})
        registry._sessions["live"] = session
        assert client.delete("/api/sessions/live").json() == {"status": "ended"}
        assert registry.get("live") is None
        assert tab.sent == [{"type": "session-ended", "sessionId": "live"}]

    def test_ending_an_unknown_session_is_404(self, api_client):
        client, _ = api_client
        assert client.delete("/api/sessions/nope").status_code == 404

    def test_push_subscribe_roundtrip(self, api_client):
        client, _ = api_client
        res = client.post("/api/push/subscribe", json={
            "subscription": {"endpoint": "https://push/x", "keys": {"p256dh": "a", "auth": "b"}},
            "device": "phone",
        })
        assert res.json()["subscriptions"] == 1
        assert client.get("/api/push/status").json()["subscriptions"] == 1
        res = client.post("/api/push/unsubscribe", json={"endpoint": "https://push/x"})
        assert res.json()["subscriptions"] == 0

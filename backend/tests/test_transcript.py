"""Reading an agent's recent messages from its transcript, for the phone's queue."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from backend.terminal.sessions import PTYSession
from backend.terminal.transcript import (
    MAX_MESSAGE_TEXT,
    MAX_OUTPUT_LINES,
    codex_thread_name,
    find_codex_rollout,
    page,
    parse_claude,
    parse_codex,
    read_messages,
    session_transcript,
)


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


def tool_of(messages, n=0):
    return [m for m in messages if m.role == "tool"][n].tool


class TestClaudeToolDetail:
    def call(self, name, tool_input, uid="t1"):
        return {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": uid, "name": name, "input": tool_input}]}}

    def result(self, content, uid="t1", error=False):
        return {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": uid, "content": content, "is_error": error}]}}

    def test_a_command_with_its_description_output_and_status(self):
        tool = tool_of(parse_claude(jl(
            self.call("Bash", {"command": "npm test\n  --silent", "description": "Run the tests"}),
            self.result("12 passed"),
        )))
        assert tool["name"] == "Bash"
        assert tool["title"] == "npm test"
        assert tool["detail"] == "Run the tests"
        assert tool["status"] == "ok"
        assert tool["output"] == "12 passed"
        assert tool["command"] == "npm test\n  --silent"

    def test_a_failed_call_and_one_still_running(self):
        failed = tool_of(parse_claude(jl(self.call("Bash", {"command": "false"}), self.result("boom", error=True))))
        assert failed["status"] == "error"
        running = tool_of(parse_claude(jl(self.call("Bash", {"command": "sleep 60"}))))
        assert running["status"] == "running"

    def test_output_given_as_text_blocks_keeps_only_its_last_lines(self):
        long = "\n".join(f"line {i}" for i in range(200))
        tool = tool_of(parse_claude(jl(
            self.call("Bash", {"command": "seq"}), self.result([{"type": "text", "text": long}]),
        )))
        lines = tool["output"].splitlines()
        assert len(lines) <= MAX_OUTPUT_LINES + 1
        assert lines[-1] == "line 199"

    def test_an_edit_carries_its_diff(self):
        tool = tool_of(parse_claude(jl(
            self.call("Edit", {"file_path": "/p/a.py", "old_string": "x = 1\ny = 2", "new_string": "x = 1\ny = 3"}),
            self.result("ok"),
        )))
        assert tool["title"] == "/p/a.py"
        assert "-y = 2" in tool["diff"] and "+y = 3" in tool["diff"]
        assert tool["output"] is None

    def test_a_new_file_shows_as_added_lines(self):
        tool = tool_of(parse_claude(jl(self.call("Write", {"file_path": "/p/n.md", "content": "# Notes\nhi"}))))
        assert "+# Notes" in tool["diff"] and "+hi" in tool["diff"]

    def test_a_todo_list(self):
        tool = tool_of(parse_claude(jl(self.call("TodoWrite", {"todos": [
            {"content": "Read the test", "status": "completed"},
            {"content": "Fix it", "status": "in_progress", "activeForm": "Fixing it"},
        ]}))))
        assert tool["todos"] == [
            {"text": "Read the test", "status": "completed"},
            {"text": "Fix it", "status": "in_progress"},
        ]

    def test_a_file_read_does_not_carry_the_file(self):
        tool = tool_of(parse_claude(jl(self.call("Read", {"file_path": "/p/big.ts"}), self.result("x" * 5000))))
        assert tool["title"] == "/p/big.ts"
        assert tool["output"] is None


def item(it: dict) -> dict:
    return {"type": "event_msg", "payload": {"type": "item_completed", "item": it}}


# Shapes as Codex 0.174 writes them (content invented): structured items
# beside the raw response items, which are then not read.
CODEX_ITEMS = jl(
    {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "make notes"}]}},
    item({"type": "UserMessage", "content": [{"type": "text", "text": "make notes"}]}),
    item({"type": "Reasoning", "summary_text": []}),
    item({"type": "AgentMessage", "phase": "commentary", "content": [{"type": "Text", "text": "Checking the folder."}]}),
    item({"type": "CommandExecution", "command": ["/bin/bash", "-lc", "ls\npwd"], "aggregated_output": "a\nb", "exit_code": 0, "status": "completed"}),
    item({"type": "CommandExecution", "command": ["/bin/bash", "-lc", "false"], "aggregated_output": "", "exit_code": 1, "status": "completed"}),
    item({"type": "FileChange", "status": "completed", "changes": {"/p/notes.md": {"type": "update", "unified_diff": "@@ -1 +1 @@\n-old\n+new"}}}),
    item({"type": "McpToolCall", "server": "linear", "tool": "get_issue", "arguments": {"id": "PLAI-1"}, "status": "completed",
          "result": {"content": [{"type": "text", "text": "{\"title\": \"Court\"}"}]}}),
    {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "input": "tools.exec_command(...)"}},
    item({"type": "AgentMessage", "phase": "final_answer", "content": [{"type": "Text", "text": "Done."}]}),
)


class TestCodexItems:
    def test_reads_the_structured_items_once_each(self):
        msgs = parse_codex(CODEX_ITEMS)
        assert [(m.role, m.text) for m in msgs] == [
            ("user", "make notes"),
            ("assistant", "Checking the folder."),
            ("tool", "ls"),
            ("tool", "false"),
            ("tool", "Edit: /p/notes.md"),
            ("tool", "linear · get_issue"),
            ("assistant", "Done."),
        ]
        assert msgs[1].phase == "commentary"

    def test_a_command_without_its_shell_wrapper_with_output_and_exit(self):
        ok, failed = tool_of(parse_codex(CODEX_ITEMS), 0), tool_of(parse_codex(CODEX_ITEMS), 1)
        assert ok["command"] == "ls\npwd" and ok["title"] == "ls" and ok["output"] == "a\nb" and ok["status"] == "ok"
        assert failed["status"] == "error"

    def test_a_file_change_carries_its_diff(self):
        tool = tool_of(parse_codex(CODEX_ITEMS), 2)
        assert tool["title"] == "/p/notes.md" and "+new" in tool["diff"]

    def test_a_tool_from_a_server(self):
        tool = tool_of(parse_codex(CODEX_ITEMS), 3)
        assert tool["name"] == "linear · get_issue" and "Court" in tool["output"]


class TestCodexQuestions:
    def test_a_question_codex_asks_carries_its_options(self):
        # As Codex 0.175 wrote it for request_user_input_async, 11 December 2026.
        asked = item({
            "type": "AgentMessage",
            "content": [{"type": "Text", "text": "Which colour?\n- Red\n- Green"}],
            "phase": "final_answer",
            "delivery": "async",
            "questions": [{"title": "Which colour?", "options": ["Red", "Green"]}, {"title": "Why?"}],
        })
        plain = item({"type": "AgentMessage", "content": [{"type": "Text", "text": "done"}], "phase": "final_answer"})
        messages = parse_codex(jl(asked, plain))
        assert messages[0].to_dict()["questions"] == [
            {"title": "Which colour?", "options": ["Red", "Green"]},
            {"title": "Why?", "options": []},
        ]
        assert "questions" not in messages[1].to_dict()

    def test_an_answer_given_in_the_answerer_names_the_question_it_answers(self):
        # As Codex 0.179 wrote it, 19 December 2026.
        reply = (
            "<send_user_message_question_reply>\n"
            '[{"answer":"Green","question":"Which colour?",'
            '"questionItemId":"[\\"request_user_input_async\\",\\"call_1\\",0]"}]\n'
            "</send_user_message_question_reply>"
        )
        answered = item({"type": "UserMessage", "content": [{"type": "text", "text": reply}]})
        prompt = item({"type": "UserMessage", "content": [{"type": "text", "text": "carry on"}]})
        messages = parse_codex(jl(answered, prompt))
        assert messages[0].to_dict() == {"role": "user", "text": "Green", "answers": ["Which colour?"]}
        assert "answers" not in messages[1].to_dict()

    def test_other_machine_written_prompts_stay_out(self):
        wrapped = item({"type": "UserMessage", "content": [{"type": "text", "text": "<turn_aborted>x</turn_aborted>"}]})
        broken = item({"type": "UserMessage", "content": [{"type": "text", "text": (
            "<send_user_message_question_reply>not json</send_user_message_question_reply>"
        )}]})
        assert parse_codex(jl(wrapped, broken)) == []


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


class TestCodexThreadFromTitle:
    """A Codex session whose hooks never reached it still shows its
    conversation: the thread named in its terminal title."""

    def home(self, tmp_path: Path, monkeypatch, threads: list[tuple[str, str, str]]) -> None:
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
        day = tmp_path / "codex" / "sessions" / "2026" / "12" / "10"
        day.mkdir(parents=True)
        index = []
        for thread, name, cwd in threads:
            meta = {"type": "session_meta", "payload": {"id": thread, "cwd": cwd}}
            (day / f"rollout-2026-12-10T10-00-00-{thread}.jsonl").write_text(json.dumps(meta) + "\n")
            index.append(json.dumps({"id": thread, "thread_name": "first name"}))
            index.append(json.dumps({"id": thread, "thread_name": name}))
        (tmp_path / "codex" / "session_index.jsonl").write_text("\n".join(index) + "\nnot json\n")

    def test_the_one_thread_of_that_name_in_the_project(self, tmp_path: Path, monkeypatch):
        self.home(tmp_path, monkeypatch, [("t-1", "Review box score", str(tmp_path)), ("t-2", "Other", str(tmp_path))])
        assert codex_thread_name("t-1") == "Review box score"
        s = PTYSession(id="s", project_path=tmp_path, agent_title="Review box score | proj")
        where = session_transcript(s, [s])
        assert where is not None and where[1] == "codex" and where[0].name.endswith("t-1.jsonl")
        assert s.codex_thread_id == "t-1"

    def test_two_threads_of_that_name_are_not_guessed_between(self, tmp_path: Path, monkeypatch):
        self.home(tmp_path, monkeypatch, [("t-1", "Review", str(tmp_path)), ("t-2", "Review", str(tmp_path))])
        s = PTYSession(id="s", project_path=tmp_path, agent_title="Review | proj")
        assert session_transcript(s, [s]) is None

    def test_a_thread_from_another_project_is_not_taken(self, tmp_path: Path, monkeypatch):
        self.home(tmp_path, monkeypatch, [("t-1", "Review", str(tmp_path / "elsewhere"))])
        s = PTYSession(id="s", project_path=tmp_path, agent_title="Review | proj")
        assert session_transcript(s, [s]) is None

    def test_a_thread_another_session_runs_is_not_taken(self, tmp_path: Path, monkeypatch):
        self.home(tmp_path, monkeypatch, [("t-1", "Review", str(tmp_path))])
        s = PTYSession(id="s", project_path=tmp_path, agent_title="Review | proj")
        other = PTYSession(id="o", project_path=tmp_path, codex_thread_id="t-1")
        assert session_transcript(s, [s, other]) is None


class TestSessionFile:
    def test_preview_uses_the_named_sessions_project(self, api_client, temp_dir: Path):
        client, registry = api_client
        root = temp_dir / "project"
        root.mkdir()
        registry._sessions["s"] = PTYSession(id="s", project_path=root)
        (root / "a b.html").write_text("<b>hello</b>")
        image = root / "shot.png"
        image.write_bytes(b"abc")
        url = "/api/sessions/s/file"
        assert client.get(url, params={"path": "a b.html"}).json()["fileType"] == "html"
        payload = client.get(url, params={"path": str(image)}).json()
        assert payload["mime"] == "image/png"
        assert payload["encoding"] == "base64"
        assert payload["content"] == "YWJj"

    def test_no_preview_outside_project_or_for_missing_session(self, api_client, temp_dir: Path):
        client, registry = api_client
        root = temp_dir / "project"
        root.mkdir()
        registry._sessions["s"] = PTYSession(id="s", project_path=root)
        sibling = temp_dir / "project-private"
        sibling.write_text("private")
        (root / "link").symlink_to(sibling)
        for path in ["missing", "../project-private", str(sibling), "link"]:
            assert client.get("/api/sessions/s/file", params={"path": path}).status_code == 404
        assert client.get("/api/sessions/missing/file?path=x").status_code == 404

    def test_preview_checks_auth_before_looking_up_the_session(self, api_client, monkeypatch):
        from backend.config import get_config

        client, _ = api_client
        monkeypatch.setattr(get_config(), "auth_enabled", True)
        assert client.get("/api/sessions/s/file?path=file.html").status_code == 401


class TestMessagesEndpoint:
    def test_the_latest_page_of_any_sessions_messages(self, api_client, temp_dir: Path):
        client, registry = api_client
        f = temp_dir / "t.jsonl"
        f.write_text("\n".join(CLAUDE) + "\n")
        other = PTYSession(id="other", project_path=temp_dir)
        other.transcript_path = str(f)
        registry._sessions["other"] = other

        reply = client.get("/api/sessions/other/messages?limit=2").json()

        assert reply["sessionId"] == "other"
        assert reply["total"] == 4 and reply["start"] == 2
        assert [m["text"] for m in reply["messages"]] == ["Bash: npx vitest run ws-client", "Red or blue?"]

    def test_the_page_before_an_index(self, api_client, temp_dir: Path):
        client, registry = api_client
        f = temp_dir / "t.jsonl"
        f.write_text("\n".join(CLAUDE) + "\n")
        s = PTYSession(id="s", project_path=temp_dir)
        s.transcript_path = str(f)
        registry._sessions["s"] = s
        reply = client.get("/api/sessions/s/messages?before=2&limit=2").json()
        assert reply["start"] == 0 and len(reply["messages"]) == 2

    def test_a_session_without_a_known_transcript_has_no_messages(self, api_client, temp_dir: Path):
        client, registry = api_client
        registry._sessions["s"] = PTYSession(id="s", project_path=temp_dir)
        reply = client.get("/api/sessions/s/messages").json()
        assert reply["messages"] == [] and reply["total"] == 0

    def test_an_unknown_session_is_404(self, api_client):
        client, _ = api_client
        assert client.get("/api/sessions/nope/messages").status_code == 404


def test_queued_question_survives_paging_and_a_shortened_answer(api_client, temp_dir):
    from backend.tests.test_reply_session import codex_session, draw

    client, registry = api_client
    session, terminal = codex_session(temp_dir)
    registry._sessions["s"] = session
    title = "First paragraph\n" + "second " * 120
    question = {"title": title, "options": ["Red", "Green"]}
    ask = item({"type": "AgentMessage", "id": "call_1", "questions": [question],
                "content": [{"text": title}]})
    work = item({"type": "AgentMessage", "content": [{"text": "working"}]})
    path = temp_dir / "rollout.jsonl"
    path.write_text("\n".join(jl(ask, *([work] * 52))) + "\n")
    with patch("backend.terminal.transcript.session_transcript", return_value=(path, "codex")):
        def latest():
            return client.get("/api/sessions/s/messages").json()

        result = latest()
        assert len(result["messages"]) == 20 and result["start"] == 33
        assert result["queuedQuestions"] == [question]
        draw(terminal, ["› Ask Codex to do anything"])
        assert latest()["queuedQuestions"] == []
        reply = json.dumps([{"question": title[:500], "answer": "Red",
                             "questionItemId": json.dumps(["request_user_input_async", "call_1", 0])}])
        text = f"<send_user_message_question_reply>{reply}</send_user_message_question_reply>"
        with path.open("a") as out:
            out.write(json.dumps(item({"type": "UserMessage", "content": [{"text": text}]})) + "\n")
        draw(terminal, ["  ? 1 question", "    shift+← to answer"])
        assert latest()["queuedQuestions"] == []


def test_live_queue_count_excludes_skipped_questions_and_keeps_steered_ones():
    from backend.terminal.transcript import TranscriptMessage, pending_questions

    skipped = {"title": "Skipped?", "options": []}
    current = {"title": "Still waiting?", "options": ["Yes", "No"]}
    messages = [
        TranscriptMessage("assistant", "questions", questions=[skipped, current]),
        TranscriptMessage("user", "also check the build"),
    ]
    assert pending_questions(messages, ["? 1 question", "shift+← to answer"]) == [current]
    assert pending_questions(messages, ["2 of 2", "enter submit  ^] skip"]) == [current]
    assert pending_questions(messages, ["› Ask Codex"]) == []


def test_same_title_answers_match_by_call_and_index_or_oldest_without_id():
    from backend.terminal.transcript import pending_questions

    first = {"title": "Which version?", "options": ["v1", "v2"]}
    second = {"title": "Which version?", "options": ["v3", "v4"]}
    ask = item({"type": "AgentMessage", "id": "call_1", "questions": [first, second],
                "content": [{"text": "Choose"}]})
    for index, remaining in [(0, second), (1, first), (None, second)]:
        answer = {"question": first["title"], "answer": "other"}
        if index is not None:
            answer["questionItemId"] = json.dumps(["request_user_input_async", "call_1", index])
        text = f"<send_user_message_question_reply>{json.dumps([answer])}</send_user_message_question_reply>"
        reply = item({"type": "UserMessage", "content": [{"text": text}]})
        assert pending_questions(parse_codex(jl(ask, reply)), ["? 1 question", "shift+← to answer"]) == [remaining]

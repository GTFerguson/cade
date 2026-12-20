"""Reopening sessions after the backend has stopped.

A session's shell and agent die with the backend. These tests follow what
has to survive for a tab to come back as it was: the record written while
the session ran, the decision to reopen its agent's conversation, and the
command that reopens it.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from backend.config import CliAgent, Config
from backend.files.user_config import UserConfig
from backend.models import TerminalSize
from backend.terminal import session_store as store_mod
from backend.terminal.agent_launch import build_launch_command, install_resume_script
from backend.terminal.session_store import (
    RETENTION_SECONDS,
    ResumePlan,
    SessionRecord,
    SessionStore,
    resume_plan,
)
from backend.terminal.sessions import SessionRegistry
from backend.websocket import ConnectionHandler

CLAUDE = CliAgent(command="claude", seed_style="positional")
CODEX = CliAgent(command="codex", adapter_id="codex", seed_style="positional")
CURSOR = CliAgent(command="cursor-agent", adapter_id="cursor", seed_style="positional")

needs_unix_pty = pytest.mark.skipif(os.name == "nt", reason="reads the PTY's foreground process")


def claude_record(tmp_path: Path, **over) -> SessionRecord:
    transcript = tmp_path / "claude" / "0f4c-conversation.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text("{}\n")
    fields = dict(
        id="tab-1",
        project_path=str(tmp_path),
        transcript_path=str(transcript),
        conversation_agent="claude-code",
        agent_running=True,
        updated_at=time.time(),
    )
    fields.update(over)
    return SessionRecord(**fields)


# --- the file ---------------------------------------------------------------


def test_records_survive_a_new_store_on_the_same_folder(tmp_path: Path):
    SessionStore(tmp_path).put_all([claude_record(tmp_path, label="billing", group="work")])

    back = SessionStore(tmp_path).get("tab-1")

    assert back is not None
    assert (back.label, back.group, back.conversation_agent) == ("billing", "work", "claude-code")


def test_saving_some_sessions_keeps_the_records_of_the_others(tmp_path: Path):
    """After a restart the tabs reconnect one by one; a save in between
    must not forget the ones still to come back."""
    store = SessionStore(tmp_path)
    store.put_all([claude_record(tmp_path, id="tab-1"), claude_record(tmp_path, id="tab-2")])

    SessionStore(tmp_path).put_all([claude_record(tmp_path, id="tab-1", label="renamed")])

    reread = SessionStore(tmp_path)
    assert reread.get("tab-1").label == "renamed"
    assert reread.get("tab-2") is not None


def test_a_forgotten_session_is_gone_from_the_file(tmp_path: Path):
    store = SessionStore(tmp_path)
    store.put_all([claude_record(tmp_path)])

    store.forget("tab-1")

    assert SessionStore(tmp_path).get("tab-1") is None


def test_records_nobody_reopened_are_dropped(tmp_path: Path):
    old = time.time() - RETENTION_SECONDS - 60
    SessionStore(tmp_path).put_all([claude_record(tmp_path, updated_at=old)])

    assert SessionStore(tmp_path).get("tab-1") is None


def test_an_unreadable_file_reads_as_nothing_saved(tmp_path: Path):
    (tmp_path / store_mod.STORE_FILE_NAME).write_text("{ not json")

    assert SessionStore(tmp_path).get("tab-1") is None


def test_a_record_from_a_newer_build_with_extra_fields_still_loads(tmp_path: Path):
    raw = {"id": "tab-1", "project_path": "/p", "something_new": 1}

    assert SessionRecord.from_dict(raw).project_path == "/p"


# --- what to reopen ---------------------------------------------------------


def test_a_claude_conversation_is_reopened_by_its_transcripts_name(tmp_path: Path):
    assert resume_plan(claude_record(tmp_path), tmp_path) == ResumePlan(
        "claude-code", "0f4c-conversation"
    )


def test_a_tab_left_at_the_shell_prompt_reopens_nothing(tmp_path: Path):
    assert resume_plan(claude_record(tmp_path, agent_running=False), tmp_path) is None


def test_a_tab_whose_state_could_not_be_read_is_reopened(tmp_path: Path):
    assert resume_plan(claude_record(tmp_path, agent_running=None), tmp_path) is not None


def test_a_missing_transcript_reopens_nothing(tmp_path: Path):
    record = claude_record(tmp_path)
    Path(record.transcript_path).unlink()

    assert resume_plan(record, tmp_path) is None


def test_a_tab_now_on_another_project_reopens_nothing(tmp_path: Path):
    assert resume_plan(claude_record(tmp_path), tmp_path / "elsewhere") is None


def test_no_record_reopens_nothing(tmp_path: Path):
    assert resume_plan(None, tmp_path) is None


def test_the_agent_heard_from_last_is_the_one_reopened(tmp_path: Path, monkeypatch):
    """Codex started by hand in a tab opened as Claude Code."""
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text("{}\n")
    import backend.terminal.transcript as transcript_mod

    monkeypatch.setattr(transcript_mod, "find_codex_rollout", lambda thread: rollout)
    record = claude_record(tmp_path, conversation_agent="codex", codex_thread_id="thread-9")

    assert resume_plan(record, tmp_path) == ResumePlan("codex", "thread-9")


def test_codex_with_no_thread_to_name_is_started_on_its_own_picker(tmp_path: Path, monkeypatch):
    """Codex was running, and nothing says which thread: its picker is
    honest about that. The tab's older Claude Code conversation is not."""
    import backend.terminal.transcript as transcript_mod

    monkeypatch.setattr(transcript_mod, "find_codex_rollout", lambda thread: None)
    unknown = claude_record(tmp_path, conversation_agent="codex")
    gone = claude_record(tmp_path, conversation_agent="codex", codex_thread_id="thread-9")

    assert resume_plan(unknown, tmp_path) == ResumePlan("codex", None)
    assert resume_plan(gone, tmp_path) == ResumePlan("codex", None)


def test_the_picker_is_what_gets_typed_when_no_conversation_is_named():
    cmd = build_launch_command(None, CODEX, resume_conversation=store_mod.PICK_CONVERSATION)

    assert "__cade_run_reopened resume;" in cmd
    assert "else codex resume; fi" in cmd


# --- the command ------------------------------------------------------------


def test_claude_reopens_with_resume_and_keeps_its_mcp_config():
    cmd = build_launch_command(None, CLAUDE, "/tmp/mcp.json", resume_conversation="abc-123")

    assert "__cade_run_reopened --resume abc-123" in cmd
    assert "claude --resume abc-123 --mcp-config /tmp/mcp.json" in cmd


def test_codex_reopens_with_its_resume_subcommand():
    cmd = build_launch_command(None, CODEX, resume_conversation="thread-9", resume_on_exit=False)

    assert cmd == "codex resume thread-9"


def test_cursor_reopens_the_chat_cade_made_for_it():
    cmd = build_launch_command(None, CURSOR, resume_conversation="chat-12345")

    assert "__cade_run_reopened --resume chat-12345;" in cmd
    assert "cursor-agent --approve-mcps --resume chat-12345" in cmd


def test_a_prompt_goes_into_a_conversation_made_ahead_of_the_launch():
    """Cursor opened on a handoff: the chat is CADE's, the prompt starts it."""
    cmd = build_launch_command("Read the brief", CURSOR, resume_conversation="chat-12345")

    assert "__cade_run_reopened --resume chat-12345 'Read the brief';" in cmd
    assert "cursor-agent --approve-mcps --resume chat-12345 'Read the brief'" in cmd


def standin_agent(bin_dir: Path, name: str) -> Path:
    """A program that stays in the foreground under an agent's name."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / name
    script.write_text("#!/bin/sh\nsleep 600\n")
    script.chmod(0o755)
    return script


def fake_agent(bin_dir: Path, name: str, log: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / name
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n')
    script.chmod(0o755)


def run_in_shell(cmd: str, home: Path, bin_dir: Path, extra_env: dict | None = None) -> None:
    env = {
        "HOME": str(home),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        **(extra_env or {}),
    }
    subprocess.run(["bash", "-c", cmd], env=env, cwd=home, check=True, timeout=20)


@pytest.mark.parametrize("wrapper_installed", [True, False])
def test_the_typed_command_hands_claude_the_conversation(
    tmp_path: Path, monkeypatch, wrapper_installed: bool
):
    """Through the wrapper script, and through the fallback when it is missing."""
    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "args.txt"
    fake_agent(tmp_path / "bin", "claude", log)
    mcp = tmp_path / "mcp.json"
    mcp.write_text('{"mcpServers": {}}')
    if wrapper_installed:
        import backend.terminal.agent_launch as launch_mod

        monkeypatch.setattr(launch_mod, "get_wsl_cade_dir", lambda: home / ".cade")
        install_resume_script(CLAUDE)

    cmd = build_launch_command(None, CLAUDE, mcp, resume_conversation="abc-123")
    run_in_shell(cmd, home, tmp_path / "bin", {"CADE_CLI_MCP_CONFIG": str(mcp)})

    assert log.read_text().split() == ["--resume", "abc-123", "--mcp-config", str(mcp)]


def test_the_wrapper_reopens_codex_in_a_tab_whose_configured_agent_is_claude(
    tmp_path: Path, monkeypatch
):
    from backend.terminal.session_agents import agent_env

    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "args.txt"
    fake_agent(tmp_path / "bin", "codex", log)
    import backend.terminal.agent_launch as launch_mod

    monkeypatch.setattr(launch_mod, "get_wsl_cade_dir", lambda: home / ".cade")
    install_resume_script(CLAUDE)

    cmd = build_launch_command(None, CODEX, resume_conversation="thread-9")
    run_in_shell(cmd, home, tmp_path / "bin", agent_env(CODEX))

    assert log.read_text().split() == ["resume", "thread-9"]


# --- the running session ----------------------------------------------------


async def wait_for(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return False


@needs_unix_pty
async def test_the_terminal_says_whether_the_shell_or_a_program_holds_it(tmp_path: Path):
    registry = SessionRegistry()
    session, _ = await registry.get_or_create("tab-1", tmp_path, "bash --norc", TerminalSize(80, 24))
    pty = session.pty
    try:
        assert await wait_for(lambda: pty.shell_in_foreground() is True)

        await pty.write("sleep 30\n")

        assert await wait_for(lambda: pty.shell_in_foreground() is False)
    finally:
        await registry.stop()


@needs_unix_pty
async def test_stopping_the_backend_records_which_sessions_had_something_running(tmp_path: Path):
    registry = SessionRegistry()
    busy, _ = await registry.get_or_create("busy", tmp_path, "bash --norc", TerminalSize(80, 24))
    idle, _ = await registry.get_or_create("idle", tmp_path, "bash --norc", TerminalSize(80, 24))
    busy.transcript_path = "/somewhere/abc.jsonl"
    busy.label = "billing"
    standin_agent(tmp_path / "bin", "claude")
    await busy.pty.write(f"{tmp_path / 'bin' / 'claude'}\n")
    assert await wait_for(lambda: busy.pty.shell_in_foreground() is False)
    assert await wait_for(lambda: idle.pty.shell_in_foreground() is True)

    await registry.stop()

    store = store_mod.get_session_store()
    assert store.get("busy").agent_running is True
    assert store.get("busy").transcript_path == "/somewhere/abc.jsonl"
    assert store.get("busy").label == "billing"
    assert store.get("idle").agent_running is False


async def test_a_session_the_user_ended_leaves_nothing_to_reopen(tmp_path: Path):
    registry = SessionRegistry()
    await registry.get_or_create("tab-1", tmp_path, "bash --norc", TerminalSize(80, 24))
    registry.save_sessions()
    assert store_mod.get_session_store().get("tab-1") is not None

    await registry.remove("tab-1")

    assert store_mod.get_session_store().get("tab-1") is None


@needs_unix_pty
async def test_a_recreated_session_starts_its_agent_on_the_old_conversation(tmp_path: Path):
    """The whole chain inside one registry: the PTY, the typed command and
    the agent's arguments."""
    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "args.txt"
    fake_agent(tmp_path / "bin", "claude", log)
    registry = SessionRegistry()
    try:
        await registry.get_or_create(
            "tab-1", tmp_path, "bash --norc", TerminalSize(80, 24),
            auto_start_claude=True,
            pty_env={"HOME": str(home), "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"},
            cli_agent=CLAUDE,
            resume_conversation="abc-123",
        )

        assert await wait_for(log.exists)
        assert log.read_text().split() == ["--resume", "abc-123"]
    finally:
        await registry.stop()


# --- the connection ---------------------------------------------------------


def handler(tmp_path: Path, *, user_starts: bool = True, server_starts: bool = True) -> ConnectionHandler:
    config = Config(
        port=3000, host="127.0.0.1", working_dir=tmp_path,
        shell_command="bash", auto_start_claude=server_starts,
    )
    h = ConnectionHandler(AsyncMock(), config)
    h._user_config = UserConfig()
    h._user_config.behavior.session.auto_start_claude = user_starts
    return h


def test_a_tab_with_a_conversation_to_reopen_starts_its_agent_despite_idle_shells(tmp_path: Path):
    h = handler(tmp_path, user_starts=False)
    h._resume_plan = ResumePlan("claude-code", "abc-123")

    assert h._auto_start_agent is True
    assert h._resume_conversation == "abc-123"


def test_a_server_run_without_an_agent_reopens_none(tmp_path: Path):
    h = handler(tmp_path, server_starts=False)
    h._resume_plan = ResumePlan("claude-code", "abc-123")

    assert h._auto_start_agent is False


def test_a_tab_with_nothing_saved_follows_the_idle_shell_setting(tmp_path: Path):
    h = handler(tmp_path, user_starts=False)

    assert h._auto_start_agent is False
    assert h._resume_conversation is None


async def test_setup_reopens_the_saved_conversation_with_the_agent_that_wrote_it(
    tmp_path: Path, monkeypatch
):
    """A tab opened as Claude Code in which Codex was running at shutdown."""
    from unittest.mock import MagicMock, patch

    from backend.protocol import SessionKey
    from backend.terminal.pty import PTYManager
    from backend.terminal.sessions import PTYSession
    import backend.terminal.transcript as transcript_mod

    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text("{}\n")
    monkeypatch.setattr(transcript_mod, "find_codex_rollout", lambda thread: rollout)
    store_mod.get_session_store().put_all([
        claude_record(
            tmp_path, conversation_agent="codex", codex_thread_id="thread-9",
            agent_title="Fix billing", handoff="docs/plans/handoff/billing.md",
        )
    ])

    h = handler(tmp_path, user_starts=False)
    h._session_id = "tab-1"
    h._initial_prompt = "Read the brief"
    session = PTYSession(id="tab-1", project_path=tmp_path)
    pty = AsyncMock(spec=PTYManager)
    pty.is_alive.return_value = True
    session.add_terminal(SessionKey.CLAUDE, pty)
    registry = AsyncMock(spec=SessionRegistry)
    registry.get = MagicMock(return_value=None)
    registry.get_or_create.return_value = (session, True)

    with patch("backend.websocket.get_registry", return_value=registry), \
            patch("backend.websocket.load_user_config", return_value=h._user_config):
        await h._setup()

    kwargs = registry.get_or_create.call_args.kwargs
    assert kwargs["resume_conversation"] == "thread-9"
    assert kwargs["cli_agent"].adapter_id == "codex"
    assert kwargs["auto_start_claude"] is True
    assert kwargs["saved"].codex_thread_id == "thread-9"
    # The agent redraws its conversation; the old output is not shown twice.
    assert kwargs["restore_scrollback"] is False
    # A conversation being picked up again is not started over.
    assert kwargs["initial_prompt"] is None
    assert session.agent == "codex"

    await h._send_connected()
    connected = h._ws.send_json.call_args_list[-1].args[0]
    assert connected["reopened"] is True


async def test_setup_leaves_a_session_that_is_still_running_alone(tmp_path: Path):
    """A reconnect to a live session must not act on an old record."""
    from unittest.mock import MagicMock, patch

    from backend.protocol import SessionKey
    from backend.terminal.pty import PTYManager
    from backend.terminal.sessions import PTYSession

    store_mod.get_session_store().put_all([claude_record(tmp_path)])
    h = handler(tmp_path)
    h._session_id = "tab-1"
    session = PTYSession(id="tab-1", project_path=tmp_path)
    pty = AsyncMock(spec=PTYManager)
    pty.is_alive.return_value = True
    session.add_terminal(SessionKey.CLAUDE, pty)
    registry = AsyncMock(spec=SessionRegistry)
    registry.get = MagicMock(return_value=session)
    registry.get_or_create.return_value = (session, False)

    with patch("backend.websocket.get_registry", return_value=registry), \
            patch("backend.websocket.load_user_config", return_value=h._user_config):
        await h._setup()

    assert registry.get_or_create.call_args.kwargs["resume_conversation"] is None
    assert session.transcript_path is None

    await h._send_connected()
    assert h._ws.send_json.call_args_list[-1].args[0]["reopened"] is False


def test_saving_an_unchanged_session_does_not_rewrite_the_file(tmp_path: Path):
    """Sessions are saved every few seconds; most saves change nothing."""
    store = SessionStore(tmp_path)
    store.put_all([claude_record(tmp_path)])
    path = tmp_path / store_mod.STORE_FILE_NAME
    before = path.stat().st_mtime_ns
    os.utime(path, ns=(before - 10**9, before - 10**9))
    marked = path.stat().st_mtime_ns

    store.put_all([claude_record(tmp_path, updated_at=time.time() + 5)])
    assert path.stat().st_mtime_ns == marked

    store.put_all([claude_record(tmp_path, agent_running=False)])
    assert path.stat().st_mtime_ns != marked
    assert SessionStore(tmp_path).get("tab-1").agent_running is False


def test_a_record_that_names_one_conversation_but_no_agent_is_still_reopened(tmp_path: Path):
    """Sessions started by a build that did not note which agent reported last."""
    record = claude_record(tmp_path, conversation_agent=None)

    assert resume_plan(record, tmp_path) == ResumePlan("claude-code", "0f4c-conversation")


def test_a_record_with_both_conversations_and_no_agent_reopens_nothing(tmp_path: Path):
    record = claude_record(tmp_path, conversation_agent=None, codex_thread_id="thread-9")

    assert resume_plan(record, tmp_path) is None


# --- where the shell was, and what it showed --------------------------------


@needs_unix_pty
async def test_a_stopped_backend_leaves_each_shells_folder_and_output(tmp_path: Path):
    sub_dir = tmp_path / "packages" / "api"
    sub_dir.mkdir(parents=True)
    registry = SessionRegistry()
    session, _ = await registry.get_or_create("tab-1", tmp_path, "bash --norc", TerminalSize(80, 24))
    await session.pty.write(f"cd {sub_dir} && echo marker-$((40+2))\n")
    assert await wait_for(lambda: "marker-42" in session.get_scrollback())

    await registry.stop()

    store = store_mod.get_session_store()
    assert store.get("tab-1").cwds == {"claude": str(sub_dir)}
    assert "marker-42" in store.scrollback.load("tab-1", "claude")


@needs_unix_pty
async def test_a_recreated_shell_starts_where_the_old_one_was_and_shows_its_output(tmp_path: Path):
    sub_dir = tmp_path / "packages" / "api"
    sub_dir.mkdir(parents=True)
    store = store_mod.get_session_store()
    record = claude_record(tmp_path, agent_running=False, cwds={"claude": str(sub_dir)})
    store.put_all([record])
    store.scrollback.save("tab-1", "claude", "old output line\r\n")
    registry = SessionRegistry()
    try:
        session, _ = await registry.get_or_create(
            "tab-1", tmp_path, "bash --norc", TerminalSize(80, 24),
            saved=record, restore_scrollback=True,
        )

        assert session.pty.shell_cwd() == str(sub_dir)
        shown = session.get_scrollback()
        assert shown.startswith("old output line")
        assert store_mod.RESTORED_MARKER in shown
        assert session.transcript_path == record.transcript_path
    finally:
        await registry.stop()


@needs_unix_pty
async def test_a_reopened_agents_terminal_does_not_replay_the_old_output(tmp_path: Path):
    store = store_mod.get_session_store()
    record = claude_record(tmp_path)
    store.scrollback.save("tab-1", "claude", "old output line\r\n")
    registry = SessionRegistry()
    try:
        session, _ = await registry.get_or_create(
            "tab-1", tmp_path, "bash --norc", TerminalSize(80, 24), saved=record,
        )

        assert "old output line" not in session.get_scrollback()
    finally:
        await registry.stop()


@needs_unix_pty
async def test_the_second_terminal_comes_back_with_its_folder_and_output(tmp_path: Path):
    sub_dir = tmp_path / "scripts"
    sub_dir.mkdir()
    store = store_mod.get_session_store()
    record = claude_record(tmp_path, cwds={"manual": str(sub_dir)})
    store.scrollback.save("tab-1", "manual", "manual shell output\r\n")
    registry = SessionRegistry()
    try:
        await registry.get_or_create(
            "tab-1", tmp_path, "bash --norc", TerminalSize(80, 24), saved=record,
        )
        manual = await registry.create_manual_terminal("tab-1", "bash --norc", TerminalSize(80, 24))

        assert manual.pty.shell_cwd() == str(sub_dir)
        assert manual.get_scrollback().startswith("manual shell output")
    finally:
        await registry.stop()


def test_a_saved_folder_that_has_gone_falls_back_to_the_project(tmp_path: Path):
    record = claude_record(tmp_path, cwds={"claude": str(tmp_path / "deleted")})

    assert store_mod.start_dir(record, "claude", tmp_path) == tmp_path


def test_saved_output_carries_no_terminal_titles(tmp_path: Path):
    """An old title would rename the tab after a session that has ended."""
    store = SessionStore(tmp_path)
    store.scrollback.save("tab-1", "claude", "before\x1b]0;Fix billing\x07after\x1b]2;x\x1b\\end")

    assert store.scrollback.load("tab-1", "claude") == "beforeafterend"


def test_replayed_output_leaves_the_terminal_out_of_the_alternate_screen():
    assert "\x1b[?1049l" in store_mod.replay_text("\x1b[?1049hvim was open")


def test_forgetting_a_session_removes_its_output(tmp_path: Path):
    store = SessionStore(tmp_path)
    store.put_all([claude_record(tmp_path)])
    store.scrollback.save("tab-1", "claude", "text")

    store.forget("tab-1")

    assert store.scrollback.load("tab-1", "claude") is None


def test_output_whose_session_has_no_record_is_cleared_on_load(tmp_path: Path):
    SessionStore(tmp_path).scrollback.save("gone", "claude", "text")

    fresh = SessionStore(tmp_path)
    fresh.get("anything")

    assert fresh.scrollback.load("gone", "claude") is None


def test_a_session_id_that_is_not_a_file_name_is_not_written(tmp_path: Path):
    store = SessionStore(tmp_path)
    store.scrollback.save("../escape", "claude", "text")

    assert not list(tmp_path.parent.glob("escape*"))
    assert not list(tmp_path.rglob("*.txt"))


@needs_unix_pty
async def test_output_is_written_rarely_while_running_and_always_on_stop(tmp_path: Path):
    registry = SessionRegistry()
    session, _ = await registry.get_or_create("tab-1", tmp_path, "bash --norc", TerminalSize(80, 24))
    store = store_mod.get_session_store()
    await session.pty.write("echo first-$((1+1))\n")
    assert await wait_for(lambda: "first-2" in session.get_scrollback())
    registry.save_sessions()
    assert "first-2" in store.scrollback.load("tab-1", "claude")

    await session.pty.write("echo second-$((2+2))\n")
    assert await wait_for(lambda: "second-4" in session.get_scrollback())
    registry.save_sessions()
    assert "second-4" not in store.scrollback.load("tab-1", "claude")

    await registry.stop()
    assert "second-4" in store.scrollback.load("tab-1", "claude")


# --- Cursor: a chat made ahead of the launch --------------------------------


async def test_cursor_is_given_a_chat_cade_can_name_later(tmp_path: Path):
    from backend.terminal.cli_agent_adapters import CursorAdapter

    script = tmp_path / "cursor-agent"
    script.write_text('#!/bin/sh\n[ "$1" = create-chat ] && echo 8f8442fc-3424-4188-94a6-8b3ebcbb6b55\n')
    script.chmod(0o755)

    chat = await CursorAdapter(command=str(script)).new_conversation(tmp_path)

    assert chat == "8f8442fc-3424-4188-94a6-8b3ebcbb6b55"


@pytest.mark.parametrize("body", ["exit 1", "echo 'not logged in; run login'", "sleep 30"])
async def test_a_cursor_that_cannot_make_a_chat_is_launched_without_one(
    tmp_path: Path, monkeypatch, body: str
):
    import backend.terminal.cli_agent_adapters as adapters_mod
    from backend.terminal.cli_agent_adapters import CursorAdapter

    monkeypatch.setattr(adapters_mod, "NEW_CONVERSATION_TIMEOUT", 0.5)
    script = tmp_path / "cursor-agent"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)

    assert await CursorAdapter(command=str(script)).new_conversation(tmp_path) is None
    assert await CursorAdapter(command=str(tmp_path / "missing")).new_conversation(tmp_path) is None


async def test_claude_and_codex_are_not_given_a_chat():
    from backend.terminal.cli_agent_adapters import ClaudeCodeAdapter, CodexAdapter

    assert await ClaudeCodeAdapter().new_conversation(Path("/")) is None
    assert await CodexAdapter().new_conversation(Path("/")) is None


async def test_setup_launches_cursor_into_a_new_chat_and_remembers_it(tmp_path: Path, monkeypatch):
    from unittest.mock import MagicMock, patch

    from backend.protocol import SessionKey
    from backend.terminal.cli_agent_adapters import CursorAdapter
    from backend.terminal.pty import PTYManager
    from backend.terminal.sessions import PTYSession

    async def made(self, cwd):
        return "chat-12345678"

    monkeypatch.setattr(CursorAdapter, "new_conversation", made)
    h = handler(tmp_path)
    h._session_id = "tab-1"
    h._requested_agent = "cursor"
    h._initial_prompt = "Read the brief"
    session = PTYSession(id="tab-1", project_path=tmp_path)
    pty = AsyncMock(spec=PTYManager)
    pty.is_alive.return_value = True
    session.add_terminal(SessionKey.CLAUDE, pty)
    registry = AsyncMock(spec=SessionRegistry)
    registry.get = MagicMock(return_value=None)
    registry.get_or_create.return_value = (session, True)

    with patch("backend.websocket.get_registry", return_value=registry), \
            patch("backend.websocket.load_user_config", return_value=h._user_config):
        await h._setup()

    kwargs = registry.get_or_create.call_args.kwargs
    assert kwargs["resume_conversation"] == "chat-12345678"
    assert kwargs["initial_prompt"] == "Read the brief"
    assert session.cursor_chat_id == "chat-12345678"
    assert session.conversation_agent == "cursor"


def test_a_cursor_chat_is_reopened(tmp_path: Path):
    record = claude_record(
        tmp_path, transcript_path=None, conversation_agent="cursor", cursor_chat_id="chat-12345678"
    )

    assert resume_plan(record, tmp_path) == ResumePlan("cursor", "chat-12345678")


@needs_unix_pty
async def test_the_connection_recreates_the_second_terminal_from_what_was_saved(tmp_path: Path):
    """The route the interface takes: the handler makes the second terminal."""
    sub_dir = tmp_path / "scripts"
    sub_dir.mkdir()
    store = store_mod.get_session_store()
    record = claude_record(tmp_path, agent_running=False, cwds={"manual": str(sub_dir)})
    store.scrollback.save("tab-1", "manual", "manual shell output\r\n")
    registry = SessionRegistry()
    h = handler(tmp_path)
    h._session_id = "tab-1"
    h._attach_terminal = AsyncMock()
    from unittest.mock import patch

    try:
        h._session, _ = await registry.get_or_create(
            "tab-1", tmp_path, "bash --norc", TerminalSize(80, 24), saved=record,
        )
        with patch("backend.websocket.get_registry", return_value=registry):
            await h._create_manual_terminal()

        manual = h._session.get_terminal("manual")
        assert manual.pty.shell_cwd() == str(sub_dir)
        assert manual.get_scrollback().startswith("manual shell output")
        assert store_mod.RESTORED_MARKER in manual.get_scrollback()
    finally:
        await registry.stop()


# --- what is running, read from the terminal --------------------------------


@needs_unix_pty
async def test_the_terminal_names_the_agent_running_in_it(tmp_path: Path):
    from backend.terminal import foreground as fg

    claude = standin_agent(tmp_path / "bin", "claude")
    codex = standin_agent(tmp_path / "bin", "codex")
    registry = SessionRegistry()
    session, _ = await registry.get_or_create("tab-1", tmp_path, "bash --norc", TerminalSize(80, 24))
    pty = session.pty
    try:
        assert await wait_for(lambda: pty.foreground().kind == fg.SHELL)

        await pty.write(f"{claude}\n")
        assert await wait_for(lambda: pty.foreground().agent == "claude-code")

        await pty.write("\x03")
        assert await wait_for(lambda: pty.foreground().kind == fg.SHELL)
        await pty.write(f"{codex} resume 01a28697-d0e7-70a3-aa45-ff0f18114083\n")
        assert await wait_for(lambda: pty.foreground().agent == "codex")
        assert pty.foreground().conversation == "01a28697-d0e7-70a3-aa45-ff0f18114083"

        await pty.write("\x03")
        assert await wait_for(lambda: pty.foreground().kind == fg.SHELL)
        await pty.write("sleep 30\n")
        assert await wait_for(lambda: pty.foreground().kind == fg.OTHER)
    finally:
        await registry.stop()


@needs_unix_pty
async def test_a_program_that_is_not_an_agent_does_not_bring_the_old_conversation_back(tmp_path: Path):
    """The agent was exited and an editor left open: nothing was running
    that a conversation could be reopened in."""
    registry = SessionRegistry()
    session, _ = await registry.get_or_create("tab-1", tmp_path, "bash --norc", TerminalSize(80, 24))
    session.transcript_path = "/somewhere/abc.jsonl"
    session.conversation_agent = "claude-code"
    await session.pty.write("sleep 30\n")
    assert await wait_for(lambda: session.pty.shell_in_foreground() is False)

    await registry.stop()

    assert store_mod.get_session_store().get("tab-1").agent_running is False


@needs_unix_pty
async def test_the_conversation_is_the_one_the_running_claude_has_open(tmp_path: Path):
    """Whatever the hooks last said: here they named a conversation the
    session has since left (/clear, /resume), or named none at all."""
    config = tmp_path / "claude-config"
    transcript = config / "projects" / "proj" / "11111111-2222-3333-4444-555555555555.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("{}\n")
    (config / "sessions").mkdir()
    claude = standin_agent(tmp_path / "bin", "claude")
    registry = SessionRegistry()
    session, _ = await registry.get_or_create(
        "tab-1", tmp_path, "bash --norc", TerminalSize(80, 24),
        pty_env={"CLAUDE_CONFIG_DIR": str(config)},
    )
    session.transcript_path = "/somewhere/older-conversation.jsonl"
    try:
        await session.pty.write(f"{claude}\n")
        assert await wait_for(lambda: session.pty.foreground().agent == "claude-code")
        pid = session.pty.foreground().pid
        (config / "sessions" / f"{pid}.json").write_text(
            '{"pid": %d, "sessionId": "11111111-2222-3333-4444-555555555555"}' % pid
        )

        registry.save_sessions()

        record = store_mod.get_session_store().get("tab-1")
        assert record.transcript_path == str(transcript)
        assert record.conversation_agent == "claude-code"
        assert record.agent_running is True
    finally:
        await registry.stop()


@needs_unix_pty
async def test_a_cleared_conversation_is_left_before_the_new_one_has_a_transcript(tmp_path: Path):
    """/clear gives Claude Code a new conversation at once, but no file
    until its first prompt. Asked for the session's messages in between,
    the phone must not be shown the conversation that was cleared."""
    from backend.terminal.transcript import read_messages, session_transcript

    config = tmp_path / "claude-config"
    old = config / "projects" / "proj" / "11111111-2222-3333-4444-555555555555.jsonl"
    old.parent.mkdir(parents=True)
    old.write_text('{"type": "user", "message": {"role": "user", "content": "before the clear"}}\n')
    (config / "sessions").mkdir()
    claude = standin_agent(tmp_path / "bin", "claude")
    registry = SessionRegistry()
    session, _ = await registry.get_or_create(
        "tab-1", tmp_path, "bash --norc", TerminalSize(80, 24),
        pty_env={"CLAUDE_CONFIG_DIR": str(config)},
    )
    session.transcript_path = str(old)
    session.conversation_agent = "claude-code"
    try:
        await session.pty.write(f"{claude}\n")
        assert await wait_for(lambda: session.pty.foreground().agent == "claude-code")
        pid = session.pty.foreground().pid
        assert [m.text for m in read_messages(*session_transcript(session))] == ["before the clear"]
        (config / "sessions" / f"{pid}.json").write_text(
            '{"pid": %d, "sessionId": "99999999-2222-3333-4444-555555555555"}' % pid
        )

        registry.note_conversation(session)

        new = old.with_name("99999999-2222-3333-4444-555555555555.jsonl")
        assert session.transcript_path == str(new)
        assert read_messages(*session_transcript(session)) == []
    finally:
        await registry.stop()


@needs_unix_pty
async def test_codex_running_where_claude_ran_before_is_what_gets_reopened(tmp_path: Path, monkeypatch):
    """A tab whose record holds an older Claude Code conversation, now
    running Codex on a thread nothing has reported."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    transcript = tmp_path / "old-claude.jsonl"
    transcript.write_text("{}\n")
    codex = standin_agent(tmp_path / "bin", "codex")
    registry = SessionRegistry()
    session, _ = await registry.get_or_create("tab-1", tmp_path, "bash --norc", TerminalSize(80, 24))
    session.transcript_path = str(transcript)
    session.conversation_agent = "claude-code"
    await session.pty.write(f"{codex}\n")
    assert await wait_for(lambda: session.pty.foreground().agent == "codex")

    await registry.stop()

    record = store_mod.get_session_store().get("tab-1")
    assert record.conversation_agent == "codex"
    assert resume_plan(record, tmp_path) == ResumePlan("codex", None)


# --- a backend stopped along with everything else ---------------------------


@needs_unix_pty
async def test_agents_killed_as_the_machine_shuts_down_are_still_recorded_as_running(tmp_path: Path):
    """A logout or power-off stops the agents and the backend together, and
    the agents go first: the last save finds shells at their prompts."""
    claude = standin_agent(tmp_path / "bin", "claude")
    registry = SessionRegistry()
    session, _ = await registry.get_or_create("tab-1", tmp_path, "bash --norc", TerminalSize(80, 24))
    session.transcript_path = "/somewhere/abc.jsonl"
    await session.pty.write(f"{claude}\n")
    assert await wait_for(lambda: session.pty.foreground().agent == "claude-code")
    registry.save_sessions()
    assert store_mod.get_session_store().get("tab-1").agent_running is True

    await session.pty.write("\x03")
    assert await wait_for(lambda: session.pty.shell_in_foreground() is True)
    await registry.stop()

    record = store_mod.get_session_store().get("tab-1")
    assert record.agent_running is True
    assert record.conversation_agent == "claude-code"


@needs_unix_pty
async def test_an_agent_the_user_exited_is_recorded_once_the_shell_has_stayed_at_its_prompt(
    tmp_path: Path, monkeypatch
):
    import backend.terminal.sessions as sessions_mod

    monkeypatch.setattr(sessions_mod, "SAVE_INTERVAL", 0.3)
    claude = standin_agent(tmp_path / "bin", "claude")
    registry = SessionRegistry()
    session, _ = await registry.get_or_create("tab-1", tmp_path, "bash --norc", TerminalSize(80, 24))
    try:
        await session.pty.write(f"{claude}\n")
        assert await wait_for(lambda: session.pty.foreground().agent == "claude-code")
        registry.save_sessions()
        await session.pty.write("\x03")
        assert await wait_for(lambda: session.pty.shell_in_foreground() is True)

        registry.save_sessions()
        assert store_mod.get_session_store().get("tab-1").agent_running is True

        await asyncio.sleep(0.4)
        registry.save_sessions()
        assert store_mod.get_session_store().get("tab-1").agent_running is False
    finally:
        await registry.stop()


# --- a Codex thread nothing has reported -------------------------------------


def write_rollout(home: Path, thread: str, cwd: Path, created: float, parent: str | None = None) -> None:
    from datetime import datetime, timezone

    stamp = datetime.fromtimestamp(created, timezone.utc).isoformat().replace("+00:00", "Z")
    folder = home / "sessions" / "2026" / "12" / "18"
    folder.mkdir(parents=True, exist_ok=True)
    payload = {"id": thread, "cwd": str(cwd)}
    if parent:
        payload["parent_thread_id"] = parent
    import json

    (folder / f"rollout-2026-12-18T00-00-00-{thread}.jsonl").write_text(
        json.dumps({"timestamp": stamp, "type": "session_meta", "payload": payload}) + "\n"
    )


A = "01a28697-d0e7-70a3-aa45-ff0f18114083"
B = "01a286a4-70f7-7171-bf87-3054f2215e08"
C = "01a2869e-6c2a-77f2-b8e9-6aecd674f689"


def test_the_one_thread_begun_since_codex_started_is_its_thread(tmp_path: Path, monkeypatch):
    from backend.terminal.foreground import codex_thread_started_since

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    now = time.time()
    write_rollout(tmp_path, A, tmp_path, now - 60)
    write_rollout(tmp_path, C, tmp_path / "elsewhere", now - 60)

    assert codex_thread_started_since(now - 120, str(tmp_path), set()) == A


def test_a_thread_an_agent_spawned_is_never_a_tabs_thread(tmp_path: Path, monkeypatch):
    """A subagent's rollout sits beside its parent's; no terminal runs it."""
    from backend.terminal.foreground import codex_thread_started_since

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    now = time.time()
    write_rollout(tmp_path, A, tmp_path, now - 60)
    write_rollout(tmp_path, B, tmp_path, now - 30, parent=A)

    assert codex_thread_started_since(now - 120, str(tmp_path), set()) == A


def test_no_thread_is_guessed_when_more_than_one_fits_or_another_tab_has_it(tmp_path: Path, monkeypatch):
    from backend.terminal.foreground import codex_thread_started_since

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    now = time.time()
    write_rollout(tmp_path, A, tmp_path, now - 60)
    assert codex_thread_started_since(now - 120, str(tmp_path), {A}) is None
    # Begun before this Codex started: one it resumed, or another tab's.
    assert codex_thread_started_since(now - 10, str(tmp_path), set()) is None
    write_rollout(tmp_path, C, tmp_path, now - 50)
    assert codex_thread_started_since(now - 120, str(tmp_path), set()) is None


# --- sessions whose tab is on a device that has not come back ---------------


async def test_a_session_that_can_be_reopened_is_listed_until_it_is_running(tmp_path: Path):
    """Started from the phone, looked for at the desk: nothing there asks
    for it by id, so the listing is the only sign it can be had back."""
    from backend.terminal.session_listing import describe_saved

    store = store_mod.get_session_store()
    store.put_all([
        claude_record(tmp_path, id="back", label="Review court feedback", group="work"),
        claude_record(tmp_path, id="idle", agent_running=False),
    ])
    registry = SessionRegistry()

    listed = describe_saved(registry)
    assert [s["id"] for s in listed] == ["back"]
    assert listed[0]["label"] == "Review court feedback"
    assert listed[0]["agent"] == "claude-code"
    assert listed[0]["projectPath"] == str(tmp_path)

    await registry.get_or_create("back", tmp_path, "bash --norc", TerminalSize(80, 24))
    try:
        assert describe_saved(registry) == []
    finally:
        await registry.stop()



def test_a_session_nobody_reopened_for_days_stops_being_offered(tmp_path: Path):
    from backend.terminal.session_listing import describe_saved

    old = time.time() - store_mod.OFFER_SECONDS - 60
    store_mod.get_session_store().put_all([claude_record(tmp_path, id="stale", updated_at=old)])

    assert describe_saved(SessionRegistry()) == []
    # Its own tab can still reopen it.
    assert resume_plan(store_mod.get_session_store().get("stale"), tmp_path) is not None


@needs_unix_pty
async def test_an_agent_started_through_a_wrapper_script_is_still_seen(tmp_path: Path):
    """The wrapper leads the terminal's foreground group; the agent is its child."""
    claude = standin_agent(tmp_path / "bin", "claude")
    wrapper = tmp_path / "bin" / "cc"
    wrapper.write_text(f"#!/bin/sh\n{claude}\necho done\n")
    wrapper.chmod(0o755)
    registry = SessionRegistry()
    session, _ = await registry.get_or_create("tab-1", tmp_path, "bash --norc", TerminalSize(80, 24))
    try:
        await session.pty.write(f"{wrapper}\n")

        assert await wait_for(lambda: session.pty.foreground().agent == "claude-code")
    finally:
        await registry.stop()


@needs_unix_pty
async def test_a_tab_back_as_a_shell_is_not_named_after_the_agent_that_left(tmp_path: Path):
    record = claude_record(tmp_path, agent_running=False, agent_title="Fix billing")
    registry = SessionRegistry()
    try:
        shell, _ = await registry.get_or_create(
            "tab-1", tmp_path, "bash --norc", TerminalSize(80, 24), saved=record,
        )
        reopened, _ = await registry.get_or_create(
            "tab-2", tmp_path, "bash --norc", TerminalSize(80, 24),
            saved=claude_record(tmp_path, id="tab-2", agent_title="Fix billing"),
            resume_conversation="abc",
        )

        assert shell.agent_title is None
        assert reopened.agent_title == "Fix billing"
    finally:
        await registry.stop()


def test_the_phone_is_shown_the_conversation_of_the_agent_now_running(tmp_path: Path, monkeypatch):
    """A tab that went from Claude Code to Codex: its card must not show
    Claude Code's old conversation over replies that go to Codex."""
    from types import SimpleNamespace

    import backend.terminal.transcript as transcript_mod

    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text("{}\n")
    monkeypatch.setattr(transcript_mod, "find_codex_rollout", lambda thread: rollout)
    monkeypatch.setattr(transcript_mod, "codex_thread_shown", lambda title, path: None)
    session = SimpleNamespace(
        transcript_path="/old/claude.jsonl", codex_thread_id="thread-9",
        conversation_agent="codex", agent_title=None, project_path=tmp_path,
    )

    assert transcript_mod.session_transcript(session) == (rollout, "codex")

    session.codex_thread_id = None
    assert transcript_mod.session_transcript(session) is None

    session.conversation_agent = "claude-code"
    assert transcript_mod.session_transcript(session) == (Path("/old/claude.jsonl"), "claude-code")


# --- an agent typed by hand gets the tab's MCP servers ----------------------


def typed_claude(tmp_path: Path, monkeypatch, typed: str, *, config: bool = True) -> list[str]:
    """What the real `claude` is run with when `typed` is entered in a CADE shell."""
    import backend.terminal.agent_launch as launch_mod

    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    log = tmp_path / "args.txt"
    log.unlink(missing_ok=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "claude").write_text(f'#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done > {log}\n')
    (bin_dir / "claude").chmod(0o755)
    mcp = tmp_path / "mcp.json"
    mcp.write_text('{"mcpServers": {}}')
    monkeypatch.setattr(launch_mod, "get_wsl_cade_dir", lambda: home / ".cade")
    install_resume_script(CLAUDE)
    env = {"HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    if config:
        env["CADE_CLI_MCP_CONFIG"] = str(mcp)
    subprocess.run(
        ["bash", "--rcfile", str(launch_mod.rcfile_install_path()), "-i", "-c", typed],
        env=env, cwd=home, check=True, timeout=20, capture_output=True,
    )
    return [a.replace(str(mcp), "<cfg>") for a in log.read_text().splitlines()]


def test_a_claude_typed_by_hand_gets_the_tabs_mcp_config(tmp_path: Path, monkeypatch):
    assert typed_claude(tmp_path, monkeypatch, "claude") == ["--mcp-config", "<cfg>"]


def test_it_follows_the_users_own_arguments_so_a_prompt_is_not_taken_as_a_config(
    tmp_path: Path, monkeypatch
):
    assert typed_claude(tmp_path, monkeypatch, "claude --resume") == ["--resume", "--mcp-config", "<cfg>"]
    assert typed_claude(tmp_path, monkeypatch, 'claude "fix the login bug" --model opus') == [
        "fix the login bug", "--model", "opus", "--mcp-config", "<cfg>",
    ]


def test_it_goes_ahead_of_a_double_dash(tmp_path: Path, monkeypatch):
    assert typed_claude(tmp_path, monkeypatch, 'claude --model opus -- "fix it now"') == [
        "--model", "opus", "--mcp-config", "<cfg>", "--", "fix it now",
    ]


def test_a_subcommand_is_left_alone(tmp_path: Path, monkeypatch):
    assert typed_claude(tmp_path, monkeypatch, "claude mcp list") == ["mcp", "list"]
    assert typed_claude(tmp_path, monkeypatch, "claude update") == ["update"]


def test_a_config_the_user_gave_is_not_added_to(tmp_path: Path, monkeypatch):
    assert typed_claude(tmp_path, monkeypatch, "claude --mcp-config mine.json") == [
        "--mcp-config", "mine.json",
    ]
    assert typed_claude(tmp_path, monkeypatch, "claude --strict-mcp-config") == ["--strict-mcp-config"]


def test_outside_a_tab_with_a_config_claude_runs_as_typed(tmp_path: Path, monkeypatch):
    assert typed_claude(tmp_path, monkeypatch, "claude --resume", config=False) == ["--resume"]


def test_cades_own_launch_does_not_give_the_config_twice(tmp_path: Path, monkeypatch):
    """CADE's launches run the binary through `command`, past the function."""
    assert typed_claude(tmp_path, monkeypatch, "__cade_run") == ["--mcp-config", "<cfg>"]
    assert typed_claude(tmp_path, monkeypatch, "__cade_run_reopened --resume abc") == [
        "--resume", "abc", "--mcp-config", "<cfg>",
    ]


def test_only_a_plain_bash_is_given_cades_startup_file(tmp_path: Path, monkeypatch):
    import backend.terminal.agent_launch as launch_mod

    monkeypatch.setattr(launch_mod, "get_wsl_cade_dir", lambda: tmp_path / ".cade")
    assert launch_mod.with_cade_rcfile(["bash"]) == ["bash"]  # not installed yet
    install_resume_script(CLAUDE)
    rc = str(launch_mod.rcfile_install_path())

    assert launch_mod.with_cade_rcfile(["bash"]) == ["bash", "--rcfile", rc]
    assert launch_mod.with_cade_rcfile(["/usr/bin/bash"]) == ["/usr/bin/bash", "--rcfile", rc]
    assert launch_mod.with_cade_rcfile(["bash", "--norc"]) == ["bash", "--norc"]
    assert launch_mod.with_cade_rcfile(["zsh"]) == ["zsh"]
    assert launch_mod.with_cade_rcfile(["wsl"]) == ["wsl"]


@needs_unix_pty
async def test_a_cade_terminal_runs_the_users_bashrc_and_then_knows_claude(tmp_path: Path, monkeypatch):
    """Through a real terminal: the shell CADE spawns, a `claude` typed into it."""
    import backend.terminal.agent_launch as launch_mod

    home = tmp_path / "home"
    home.mkdir()
    (home / ".bashrc").write_text("export FROM_USER_BASHRC=yes\n")
    log = tmp_path / "args.txt"
    fake_agent(tmp_path / "bin", "claude", log)
    mcp = tmp_path / "mcp.json"
    mcp.write_text('{"mcpServers": {}}')
    monkeypatch.setattr(launch_mod, "get_wsl_cade_dir", lambda: home / ".cade")
    install_resume_script(CLAUDE)
    registry = SessionRegistry()
    try:
        session, _ = await registry.get_or_create(
            "tab-1", tmp_path, "bash", TerminalSize(80, 24),
            pty_env={
                "HOME": str(home),
                "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
                "CADE_CLI_MCP_CONFIG": str(mcp),
            },
        )
        await session.pty.write("echo bashrc-$FROM_USER_BASHRC; claude --resume\n")

        assert await wait_for(log.exists)
        assert log.read_text().split() == ["--resume", "--mcp-config", str(mcp)]
        assert await wait_for(lambda: "bashrc-yes" in session.get_scrollback())
    finally:
        await registry.stop()


def test_a_tab_whose_agent_cade_does_not_start_still_gets_the_config(tmp_path: Path, monkeypatch):
    """Idle shells are where agents get typed by hand."""
    monkeypatch.delenv("CADE_CLI_ORCHESTRATOR", raising=False)
    import backend.orchestrator.mcp_config as mcp_mod

    monkeypatch.setattr(mcp_mod, "cli_orchestrator_enabled", lambda: True)
    monkeypatch.setattr(
        mcp_mod, "prepare_cli_orchestrator_env",
        lambda *a, **k: {"CADE_CLI_MCP_CONFIG": "/somewhere/session.json"},
    )
    monkeypatch.setattr(mcp_mod, "orchestrator_available", lambda: False)
    h = handler(tmp_path, user_starts=False)
    h._kiosk_mode = False
    h._cli_agent = CLAUDE

    assert h._auto_start_agent is False
    assert h._prepare_cli_orchestrator_env() == {"CADE_CLI_MCP_CONFIG": "/somewhere/session.json"}


# --- which thread a Codex tab has open ---------------------------------------


def codex_home(tmp_path: Path, monkeypatch, threads: dict[str, tuple[str, float]]) -> None:
    """A Codex home with named threads, each last written `age` seconds ago."""
    import json

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    now = time.time()
    lines = []
    for thread, (name, age) in threads.items():
        write_rollout(tmp_path, thread, tmp_path, now - 86400)
        rollout = next((tmp_path / "sessions").rglob(f"*{thread}.jsonl"))
        os.utime(rollout, (now - age, now - age))
        lines.append(json.dumps({"id": thread, "thread_name": name}))
    (tmp_path / "session_index.jsonl").write_text("\n".join(lines) + "\n")


def test_two_tabs_reopened_in_each_others_place_take_the_threads_they_show(tmp_path: Path, monkeypatch):
    """Each still bound to the thread it had before: the title is what is on
    screen, and the old binding would swap them back at the next restart."""
    from backend.terminal.foreground import codex_thread_for

    codex_home(tmp_path, monkeypatch, {A: ("Clarify steals classifier", 10), B: ("Rewire attribution", 10)})

    first = codex_thread_for("Clarify steals classifier | airplai", str(tmp_path), None, B, time.time() - 300,
                             {A: "Rewire attribution | airplai"})
    second = codex_thread_for("Rewire attribution | airplai", str(tmp_path), None, None, time.time() - 300,
                              {A: "Clarify steals classifier | airplai"})

    assert (first, second) == (A, B)


def test_among_threads_of_one_name_the_one_being_written_to_is_taken(tmp_path: Path, monkeypatch):
    """A task run every week keeps its name; only one of them is open here."""
    from backend.terminal.foreground import codex_thread_for

    codex_home(tmp_path, monkeypatch, {
        A: ("Review court calibration", 7 * 86400),
        B: ("Review court calibration", 86400),
        C: ("Review court calibration", 5),
    })

    assert codex_thread_for("Review court calibration | airplai", str(tmp_path), None, None,
                            time.time() - 600, {}) == C
    # Still bound to one of that name: it stands.
    assert codex_thread_for("Review court calibration | airplai", str(tmp_path), None, B,
                            time.time() - 600, {}) == B
    # None of them touched since this Codex started: nothing is guessed.
    assert codex_thread_for("Review court calibration | airplai", str(tmp_path), None, None,
                            time.time() - 2, {}) is None


def test_a_thread_another_tab_is_showing_is_not_taken_from_it(tmp_path: Path, monkeypatch):
    from backend.terminal.foreground import codex_thread_for

    codex_home(tmp_path, monkeypatch, {A: ("Clarify steals classifier", 10)})

    assert codex_thread_for("Clarify steals classifier | airplai", str(tmp_path), None, None,
                            time.time() - 300, {A: "Clarify steals classifier | airplai"}) is None


def test_a_binding_the_title_contradicts_is_dropped_not_kept(tmp_path: Path, monkeypatch):
    """The tab shows a thread too new to be named; it is not the named one
    it was bound to."""
    from backend.terminal.foreground import codex_thread_for

    codex_home(tmp_path, monkeypatch, {A: ("Clarify steals classifier", 9999)})

    assert codex_thread_for("Some other work | airplai", str(tmp_path), None, A, time.time() - 5, {}) is None
    # With no title to go on, the binding stands.
    assert codex_thread_for(None, str(tmp_path), None, A, time.time() - 5, {}) == A

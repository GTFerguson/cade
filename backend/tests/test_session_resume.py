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


def test_a_codex_thread_with_no_rollout_reopens_nothing(tmp_path: Path, monkeypatch):
    import backend.terminal.transcript as transcript_mod

    monkeypatch.setattr(transcript_mod, "find_codex_rollout", lambda thread: None)
    record = claude_record(tmp_path, conversation_agent="codex", codex_thread_id="thread-9")

    assert resume_plan(record, tmp_path) is None


# --- the command ------------------------------------------------------------


def test_claude_reopens_with_resume_and_keeps_its_mcp_config():
    cmd = build_launch_command(None, CLAUDE, "/tmp/mcp.json", resume_conversation="abc-123")

    assert "__cade_run_reopened --resume abc-123" in cmd
    assert "claude --resume abc-123 --mcp-config /tmp/mcp.json" in cmd


def test_codex_reopens_with_its_resume_subcommand():
    cmd = build_launch_command(None, CODEX, resume_conversation="thread-9", resume_on_exit=False)

    assert cmd == "codex resume thread-9"


def test_reopening_does_not_also_send_the_starting_prompt():
    cmd = build_launch_command("Read the brief", CLAUDE, resume_conversation="abc-123")

    assert "Read the brief" not in cmd


def test_an_agent_that_cannot_reopen_starts_as_usual():
    cmd = build_launch_command(None, CURSOR, resume_conversation="abc-123")

    assert "__cade_run;" in cmd
    assert "abc-123" not in cmd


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
    busy.conversation_agent = "claude-code"
    busy.label = "billing"
    await busy.pty.write("sleep 30\n")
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
    assert session.agent == "codex"
    assert session.codex_thread_id == "thread-9"
    assert session.conversation_agent == "codex"
    assert session.agent_title == "Fix billing"

    await h._send_connected()
    connected = h._ws.send_json.call_args_list[-1].args[0]
    assert connected["reopened"] is True
    assert session.handoff == "docs/plans/handoff/billing.md"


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

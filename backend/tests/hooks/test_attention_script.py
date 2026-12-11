"""The generated attention hook script, run as Claude Code runs it."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from backend.hooks.attention_hook import ATTENTION_SCRIPT


def test_a_permission_request_hook_prints_nothing(tmp_path: Path):
    # Anything a PermissionRequest hook prints is read as its decision on
    # the dialog, so the script must stay silent even when CADE is away.
    script = tmp_path / "attention.py"
    script.write_text(ATTENTION_SCRIPT)
    home = tmp_path / "home"
    (home / ".cade").mkdir(parents=True)
    # Nothing listens on this port, so the POST fails.
    (home / ".cade" / "port").write_text("9")
    payload = {
        "hook_event_name": "PermissionRequest",
        "tool_name": "Bash",
        "tool_input": {"command": "touch a.txt"},
        "cwd": str(tmp_path),
    }
    result = subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        timeout=10,
    )
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""


def _run_hook(tmp_path: Path, payload: dict) -> dict:
    """Run the hook against a stub server and return what it posted."""
    import http.server
    import threading

    received: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 — the stdlib's name
            received.update(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    script = tmp_path / "attention.py"
    script.write_text(ATTENTION_SCRIPT)
    home = tmp_path / "home"
    (home / ".cade").mkdir(parents=True, exist_ok=True)
    (home / ".cade" / "port").write_text(str(server.server_address[1]))
    (home / ".cade" / "host").write_text("127.0.0.1")
    subprocess.run(
        [sys.executable, str(script)], input=json.dumps(payload), text=True,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, timeout=10,
    )
    thread.join(timeout=5)
    server.server_close()
    return received


def test_a_claude_code_stop_carries_its_last_message(tmp_path: Path):
    # As Claude Code 2.1.332 sent it, 1 Dec 2026.
    posted = _run_hook(tmp_path, {
        "hook_event_name": "Stop", "cwd": str(tmp_path),
        "last_assistant_message": "the queue works", "stop_hook_active": False,
    })
    assert posted["event"] == "Stop"
    assert posted["message"] == "the queue works"


def test_a_codex_turn_carries_its_last_message(tmp_path: Path):
    posted = _run_hook(tmp_path, {"type": "agent-turn-complete", "last-assistant-message": "done"})
    assert posted["message"] == "done"


def test_hooks_say_where_the_conversation_is(tmp_path: Path):
    posted = _run_hook(tmp_path, {
        "hook_event_name": "Notification", "cwd": str(tmp_path),
        "transcript_path": "/home/u/.claude/projects/p/abc.jsonl",
    })
    assert posted["transcript_path"] == "/home/u/.claude/projects/p/abc.jsonl"


def test_codex_says_its_thread(tmp_path: Path):
    posted = _run_hook(tmp_path, {"type": "agent-turn-complete", "thread-id": "abc-123"})
    assert posted["thread_id"] == "abc-123"


def test_the_script_compiles_and_tells_a_shared_codex_server_from_a_terminal():
    # A hook run from this test has no Codex app-server above it.
    scope: dict = {"__name__": "attention_hook_under_test"}
    exec(compile(ATTENTION_SCRIPT, "attention.py", "exec"), scope)
    assert scope["run_by_shared_server"]() is False

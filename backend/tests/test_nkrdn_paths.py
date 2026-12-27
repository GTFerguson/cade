"""CADE shares nkrdn's own .nkrdn/ graph instead of keeping a .cade/ copy.

CADE used to rebuild into .cade/graph.ttl with explicit path overrides while
manual runs and the editor hook wrote .nkrdn/, so every repo carried two
graphs that drifted apart. CADE now runs exactly what they run and reads
from where nkrdn writes, resolving the repo root the way nkrdn does.
"""

import asyncio
import os
import signal
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from backend import nkrdn_service
from backend.nkrdn_service import nkrdn_db_path, nkrdn_graph_path, nkrdn_root


def test_root_is_the_enclosing_git_repo(tmp_path):
    (tmp_path / ".git").mkdir()
    sub = tmp_path / "pkg" / "inner"
    sub.mkdir(parents=True)
    assert nkrdn_root(sub) == tmp_path
    assert nkrdn_graph_path(sub) == tmp_path / ".nkrdn" / "graph.ttl"
    assert nkrdn_db_path(sub) == tmp_path / ".nkrdn" / "knowledge_base.db"


def test_root_falls_back_to_project_dir_outside_git():
    # No ancestor of this path exists, so none can hold a .git; a real temp
    # directory inherits whatever sits above it on the machine running this.
    project = Path("/cade-test-no-such-root/project/app")
    assert nkrdn_root(project) == project


def test_rebuild_runs_plain_nkrdn_rebuild_from_the_repo_root(tmp_path):
    (tmp_path / ".git").mkdir()
    sub = tmp_path / "app"
    sub.mkdir()
    with patch.object(nkrdn_service, "_NKRDN_BIN", "nkrdn"), \
         patch.object(nkrdn_service, "_wrap_with_resource_caps", lambda c: c), \
         patch.object(nkrdn_service.subprocess, "Popen") as run:
        run.return_value.__enter__.return_value.communicate.return_value = ("", "")
        nkrdn_service._run_nkrdn_rebuild(sub, threading.Event())
    args, kwargs = run.call_args
    assert args[0] == ["nkrdn", "rebuild"]
    assert Path(kwargs["cwd"]) == tmp_path


def test_rebuild_scope_has_its_own_deadline():
    with patch.object(nkrdn_service, "_SYSTEMD_RUN", "systemd-run"):
        cmd = nkrdn_service._wrap_with_resource_caps(["nkrdn", "rebuild"])
    assert "RuntimeMaxSec=300" in cmd


@pytest.mark.skipif(os.name != "posix", reason="Unix process groups")
@pytest.mark.parametrize("stop", ["cancel", "timeout", "release"])
async def test_rebuild_stops_children(tmp_path, monkeypatch, stop):
    from backend.terminal.pty import _is_running

    (tmp_path / ".git").mkdir()
    fake = tmp_path / "nkrdn"
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    fake.write_text(
        "#!/bin/sh\n"
        'mkdir "$TMPDIR/_MEI-test"\n'
        'echo "$TMPDIR/_MEI-test" > unpacked\n'
        "trap 'touch terminated; exit 0' TERM\n"
        "sleep 30 &\necho $$ $! > workers\nwait\n"
    )
    fake.chmod(0o755)
    monkeypatch.setattr(nkrdn_service, "_NKRDN_BIN", str(fake))
    monkeypatch.setattr(nkrdn_service, "_SYSTEMD_RUN", None)
    monkeypatch.setattr(nkrdn_service, "ensure_setup", lambda: None)
    monkeypatch.setattr(nkrdn_service, "has_code", lambda path: True)
    service = nkrdn_service.NkrdnService(tmp_path)
    if stop == "timeout":
        monkeypatch.setattr(nkrdn_service, "_REBUILD_TIMEOUT", 1)
    if stop == "release":
        service._debounce_seconds = 0
        service._schedule_rebuild()
        task = service._rebuild_task
    else:
        task = asyncio.create_task(service.initial_build())
    workers = []
    try:
        for _ in range(100):
            if (tmp_path / "workers").exists():
                break
            await asyncio.sleep(0.02)
        workers = list(map(int, (tmp_path / "workers").read_text().split()))
        assert len(workers) == 2 and all(map(_is_running, workers))
        if stop == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            if stop == "release":
                service.cancel()
            await asyncio.wait_for(task, 3)
        unpacked = Path((tmp_path / "unpacked").read_text().strip())
        for _ in range(150):
            workers = [pid for pid in workers if _is_running(pid)]
            if not workers and not unpacked.exists():
                break
            await asyncio.sleep(0.02)
        assert not workers
        assert not unpacked.exists()
        assert (tmp_path / "terminated").exists()
        assert service._active_build is None
    finally:
        for pid in workers:
            if _is_running(pid):
                os.kill(pid, signal.SIGKILL)

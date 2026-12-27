"""nkrdn knowledge graph integration — automatic build for opened projects.

Uses the nkrdn CLI to build and maintain a knowledge graph for any project
CADE opens. Degrades gracefully when nkrdn is not installed.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from core.backend.models import FileChangeEvent

logger = logging.getLogger(__name__)

# Check if nkrdn CLI is available on PATH
_NKRDN_BIN = shutil.which("nkrdn")
NKRDN_AVAILABLE = _NKRDN_BIN is not None

if not NKRDN_AVAILABLE:
    logger.debug("nkrdn not found on PATH — knowledge graph disabled")

# File extensions that trigger a rebuild
_CODE_EXTENSIONS = frozenset({
    ".py", ".cpp", ".cc", ".cxx", ".hpp", ".h", ".hxx",
})

# Memory directory (relative to project root). Markdown writes here also
# trigger debounced rebuilds — that's how the agent's record_decision /
# record_attempt / record_note writes get into the graph without the writer
# needing a direct handle on NkrdnService.
_MEMORY_DIR_FRAGMENT = ".cade/memory"


def _find_usage_rule() -> Path | None:
    """Locate the nkrdn usage-rule.md from the installed package."""
    # When running as a Tauri desktop bundle, the build script copies
    # usage-rule.md into the Tauri resource directory.
    resource_dir = os.environ.get("CADE_RESOURCE_DIR")
    if resource_dir:
        rule = Path(resource_dir) / "nkrdn-usage-rule.md"
        if rule.exists():
            return rule

    # Dev/server mode: find the file from the nkrdn venv via a subprocess.
    nkrdn_bin = Path(_NKRDN_BIN).resolve() if _NKRDN_BIN else None
    if nkrdn_bin is None:
        return None

    python_bin = nkrdn_bin.parent / "python3"
    if not python_bin.exists():
        python_bin = nkrdn_bin.parent / "python"
    if not python_bin.exists():
        return None

    try:
        result = subprocess.run(
            [str(python_bin), "-c",
             "import nkrdn, os; print(os.path.dirname(nkrdn.__file__))"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            pkg_dir = Path(result.stdout.strip())
            rule = pkg_dir / "usage-rule.md"
            if rule.exists():
                return rule
    except Exception:
        pass

    return None


def ensure_setup() -> None:
    """Install nkrdn usage rule to ~/.claude/rules/. Idempotent."""
    rule_src = _find_usage_rule()
    if rule_src is None:
        return

    rules_dir = Path.home() / ".claude" / "rules"
    rule_dst = rules_dir / "code-intel.md"

    # Only install if no rule exists yet
    if rule_dst.exists():
        return

    rules_dir.mkdir(parents=True, exist_ok=True)
    # Copy the file (not symlink — package path may change on upgrades)
    shutil.copy2(rule_src, rule_dst)
    logger.info("Installed nkrdn usage rule to %s", rule_dst)


# How many directories the code probe looks at before assuming there is code.
_HAS_CODE_SCAN_DIRS = 2000


def has_code(project_dir: Path) -> bool:
    """Check if a project has source code worth indexing.

    Skips the directories the file tree skips (ignored and gitignored), and
    gives up after a bounded number of them. Blocking, so call it off the
    event loop: an unpruned rglob over a project whose gitignored trees held
    a million files took six seconds and froze every tab while it ran.
    """
    from backend.files.listing import has_file_with_suffix

    return has_file_with_suffix(project_dir, _CODE_EXTENSIONS, max_dirs=_HAS_CODE_SCAN_DIRS)


def nkrdn_root(project_dir: Path) -> Path:
    """The directory nkrdn treats as the project: the enclosing git root.

    Mirrors nkrdn's own resolution, so CADE reads the same .nkrdn/ that a
    plain `nkrdn rebuild` from anywhere in the repo writes.
    """
    for parent in [project_dir, *project_dir.parents]:
        if (parent / ".git").exists():
            return parent
    return project_dir


def nkrdn_graph_path(project_dir: Path) -> Path:
    return nkrdn_root(project_dir) / ".nkrdn" / "graph.ttl"


def nkrdn_db_path(project_dir: Path) -> Path:
    return nkrdn_root(project_dir) / ".nkrdn" / "knowledge_base.db"


_SYSTEMD_RUN = shutil.which("systemd-run")
_REBUILD_TIMEOUT = 300


def _wrap_with_resource_caps(cmd: list[str]) -> list[str]:
    """Prefix the command with systemd-run cgroup limits when available.

    Without these caps, an nkrdn rebuild that loads the FastEmbed transformer
    on a large repo can OOM the host. systemd-run --user --scope confines the
    whole process tree to MemoryMax/CPUQuota; over the limit the kernel kills
    the rebuild instead of the user's session.
    """
    if not _SYSTEMD_RUN:
        return cmd
    return [
        _SYSTEMD_RUN,
        "--user", "--scope", "--quiet", "--collect",
        # The frozen launcher forks. Its worker can survive a timeout or
        # backend exec, so systemd must enforce the deadline independently.
        "-p", f"RuntimeMaxSec={_REBUILD_TIMEOUT}",
        "-p", "TimeoutStopSec=5",
        "-p", "MemoryMax=2G",
        "-p", "MemorySwapMax=0",
        # nkrdn embeds docs in a child process so an OOM there spares the
        # graph build; systemd's default OOMPolicy=stop would kill the whole
        # scope on the first OOM kill and defeat that.
        "-p", "OOMPolicy=continue",
        "-p", "CPUQuota=200%",
        *cmd,
    ]


def _run_nkrdn_rebuild(
    project_dir: Path, cancelled: threading.Event,
) -> subprocess.CompletedProcess:
    """Run nkrdn rebuild as a subprocess.

    CPU-bound — call via asyncio.to_thread().
    """
    # Exactly what the editor hook and a manual run execute, so all of them
    # share one .nkrdn/ graph and symbol DB; nkrdn serialises concurrent
    # rebuilds of a repo. Path overrides would diverge: without them nkrdn
    # indexes src/ when present, which changes every module name.
    cmd = [_NKRDN_BIN, "rebuild"]

    env = os.environ.copy()
    env["NKRDN_BACKEND"] = "file"  # force rdflib, no Neo4j dependency
    env.setdefault("NKRDN_EMBED_THREADS", "2")

    cmd = _wrap_with_resource_caps(cmd)
    deadline = time.monotonic() + _REBUILD_TIMEOUT
    if cancelled.is_set():
        raise asyncio.CancelledError
    # During extraction the frozen launcher cannot yet clean up on TERM.
    # Own its scratch space even when cancellation arrives that early.
    with tempfile.TemporaryDirectory(prefix="cade-nkrdn-") as scratch, subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=str(nkrdn_root(project_dir)),
        env={**env, "TMPDIR": scratch, "TMP": scratch, "TEMP": scratch},
        start_new_session=os.name == "posix",
    ) as process:
        try:
            while not cancelled.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, _REBUILD_TIMEOUT)
                try:
                    stdout, stderr = process.communicate(timeout=min(remaining, 0.5))
                except subprocess.TimeoutExpired:
                    continue
                return subprocess.CompletedProcess(cmd, process.returncode, stdout, stderr)
            raise asyncio.CancelledError
        except BaseException:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGTERM)
                    # Leave the leader unreaped through the grace period so
                    # its group ID cannot be reused before escalation.
                    time.sleep(0.5)
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass
            raise


class NkrdnService:
    """Manages knowledge graph lifecycle for a single project connection."""

    def __init__(
        self,
        project_dir: Path,
        on_rebuild: Callable[[], Coroutine[Any, Any, None]] | None = None,
    ) -> None:
        self._project_dir = project_dir
        self._on_rebuild = on_rebuild
        self._rebuild_task: asyncio.Task | None = None
        self._debounce_seconds = 10.0
        self._active_build: threading.Event | None = None

    async def _build(self) -> subprocess.CompletedProcess:
        # Cancelling to_thread alone abandons the running subprocess.
        cancelled = self._active_build = threading.Event()
        try:
            return await asyncio.to_thread(_run_nkrdn_rebuild, self._project_dir, cancelled)
        finally:
            cancelled.set()
            self._active_build = None

    async def initial_build(self) -> None:
        """Build knowledge graph on project open. Call as a background task."""
        try:
            await asyncio.to_thread(ensure_setup)

            if not await asyncio.to_thread(has_code, self._project_dir):
                logger.debug("No source code to index in %s", self._project_dir)
                return

            if self._active_build is not None:
                return
            result = await self._build()

            if result.returncode == 0:
                logger.info(
                    "Knowledge graph built for %s",
                    self._project_dir,
                )
            else:
                logger.warning(
                    "nkrdn rebuild failed (exit %d): %s",
                    result.returncode,
                    result.stderr.strip() if result.stderr else "(no stderr)",
                )
        except subprocess.TimeoutExpired:
            logger.warning("nkrdn rebuild timed out for %s", self._project_dir)
        except Exception as e:
            logger.warning("nkrdn initial build failed: %s", e)

    def on_file_change(self, event: "FileChangeEvent") -> None:
        """FileWatcher callback. Queues debounced rebuild for code or memory files."""
        path = Path(event.path)
        suffix = path.suffix.lower()
        if suffix in _CODE_EXTENSIONS:
            self._schedule_rebuild()
            return
        # Memory markdown writes trigger rebuilds too, so newly captured
        # decisions/attempts/notes land in the graph without the writer
        # needing a direct handle on NkrdnService.
        if suffix == ".md" and _MEMORY_DIR_FRAGMENT in path.as_posix():
            self._schedule_rebuild()

    def _schedule_rebuild(self) -> None:
        """Cancel any pending rebuild and schedule a new one."""
        if self._rebuild_task is not None:
            self._rebuild_task.cancel()
        self._rebuild_task = asyncio.create_task(self._debounced_rebuild())

    async def _debounced_rebuild(self) -> None:
        """Wait for debounce period, then rebuild."""
        try:
            await asyncio.sleep(self._debounce_seconds)

            if self._active_build is not None:
                logger.debug("Skipping rebuild, build already in progress")
                return

            # Further edits replace the debounce timer, never a running build.
            self._rebuild_task = None
            result = await self._build()

            if result.returncode == 0:
                logger.info(
                    "Knowledge graph rebuilt for %s",
                    self._project_dir,
                )
                if self._on_rebuild is not None:
                    asyncio.create_task(self._on_rebuild())
            else:
                logger.warning(
                    "nkrdn rebuild failed (exit %d): %s",
                    result.returncode,
                    result.stderr.strip() if result.stderr else "(no stderr)",
                )
        except asyncio.CancelledError:
            pass
        except subprocess.TimeoutExpired:
            logger.warning("nkrdn rebuild timed out")
        except Exception as e:
            logger.warning("nkrdn rebuild failed: %s", e)

    def cancel(self) -> None:
        """Cancel any pending rebuild. Call from cleanup."""
        if self._active_build is not None:
            self._active_build.set()
        if self._rebuild_task is not None:
            self._rebuild_task.cancel()
            self._rebuild_task = None

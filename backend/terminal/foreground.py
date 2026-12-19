"""What is running in a terminal right now, read from the terminal itself.

The agents' hooks say which conversation a session has, but only when they
fire and only when the report can be matched to a session: Codex runs every
thread on the machine in one background server, so its reports often match
none, and a thread that has not finished a turn has reported nothing. A
session can therefore be running one agent while all that is on record for
it is another agent's older conversation. Reopened from that record, the tab
came back in the wrong conversation (18 December 2026: a tab running Codex
was relaunched on a Claude Code conversation it had left hours before).

The terminal does not have that gap. Its foreground process group names the
program in it, and each agent leaves enough beside the process to name the
conversation.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

# Program names, as the first or second word of a command line (the second
# covers a launcher run through an interpreter).
_PROGRAMS = {
    "claude": "claude-code",
    "codex": "codex",
    "cursor-agent": "cursor",
}

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

SHELL = "shell"
OTHER = "other"
AGENT = "agent"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Foreground:
    # SHELL: the shell sits at its prompt. OTHER: a program that is not an
    # agent. AGENT: an agent. UNKNOWN: the platform cannot say.
    kind: str
    agent: str | None = None
    pid: int = 0
    # The conversation, where the process itself names it: Claude Code's
    # session file, or the id on a `resume` command line.
    conversation: str | None = None
    # When the agent's process started, as seconds since the epoch.
    started_at: float | None = None
    # Claude Code's config folder for this process, when it is not the default.
    config_dir: str | None = None


def _cmdline(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return []
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def _agent_of(argv: list[str]) -> str | None:
    for word in argv[:2]:
        name = os.path.basename(word)
        # A launcher script keeps its extension: `node .../codex.js`.
        agent = _PROGRAMS.get(name) or _PROGRAMS.get(name.rsplit(".", 1)[0])
        if agent:
            return agent
    return None


def _group_members(pgid: int) -> list[int]:
    """Every process in a process group."""
    members = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return members
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            stat = Path(f"/proc/{entry}/stat").read_text()
            if int(stat.rsplit(")", 1)[1].split()[2]) == pgid:
                members.append(int(entry))
        except (OSError, ValueError, IndexError):
            continue
    return members


def _environ(pid: int, name: str) -> str | None:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return None
    prefix = name.encode() + b"="
    for entry in raw.split(b"\0"):
        if entry.startswith(prefix):
            return entry[len(prefix):].decode("utf-8", "replace")
    return None


def _started_at(pid: int) -> float | None:
    """When a process started, from its start tick and the boot time."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        ticks = int(stat.rsplit(")", 1)[1].split()[19])
        for line in Path("/proc/stat").read_text().splitlines():
            if line.startswith("btime "):
                return int(line.split()[1]) + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        pass
    return None


def _claude_conversation(pid: int, config_dir: str | None) -> str | None:
    """The conversation a Claude Code process has open.

    Claude Code keeps a file per running process naming its session, and
    rewrites it when the session changes (/clear, /resume).
    """
    from backend.claude_profiles import default_claude_dir

    base = Path(config_dir) if config_dir else default_claude_dir()
    try:
        entry = json.loads((base / "sessions" / f"{pid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    session = entry.get("sessionId") if isinstance(entry, dict) else None
    return session if isinstance(session, str) and _UUID.fullmatch(session) else None


def _resume_argument(argv: list[str]) -> str | None:
    """The conversation named on a `resume <id>` / `--resume <id>` command line."""
    for i, word in enumerate(argv[:-1]):
        if word in ("resume", "--resume", "-r") and _UUID.fullmatch(argv[i + 1]):
            return argv[i + 1]
    return None


def describe_foreground(shell_pid: int, foreground_pgid: int) -> Foreground:
    """What holds a terminal whose shell is `shell_pid`."""
    if foreground_pgid == shell_pid:
        return Foreground(SHELL)
    pid = foreground_pgid
    argv = _cmdline(pid)
    agent = _agent_of(argv)
    if agent is None:
        # The group's leader is usually the agent. Started through a wrapper
        # script that does not exec it, the agent is further down the group.
        for member in _group_members(foreground_pgid):
            argv = _cmdline(member)
            agent = _agent_of(argv)
            if agent is not None:
                pid = member
                break
        else:
            return Foreground(OTHER, pid=foreground_pgid)
    config_dir = _environ(pid, "CLAUDE_CONFIG_DIR") if agent == "claude-code" else None
    conversation = _resume_argument(argv)
    if agent == "claude-code":
        # The file is the truth; the command line only says how it started.
        conversation = _claude_conversation(pid, config_dir) or conversation
    return Foreground(
        AGENT,
        agent=agent,
        pid=pid,
        conversation=conversation,
        started_at=_started_at(pid),
        config_dir=config_dir,
    )


def claude_transcript(conversation: str, config_dir: str | None) -> Path | None:
    """The transcript file of a Claude Code conversation, by its id."""
    from backend.claude_profiles import default_claude_dir

    base = Path(config_dir) if config_dir else default_claude_dir()
    matches = sorted((base / "projects").glob(f"*/{conversation}.jsonl"))
    return matches[0] if matches else None


def codex_thread_started_since(
    started_at: float, cwd: str, taken: set[str], slack: float = 5.0
) -> str | None:
    """The one Codex thread begun in `cwd` since a Codex process started.

    For a thread nothing else identifies: it has no name in the title yet
    and has not finished a turn. Threads other sessions are known to run
    are left out. None unless exactly one fits, so a session is never given
    another's conversation on a guess.
    """
    from backend.terminal.transcript import _rollout_cwd, codex_sessions_dir

    found: list[str] = []
    try:
        target = Path(cwd).resolve()
    except OSError:
        return None
    for rollout in codex_sessions_dir().glob("*/*/*/rollout-*.jsonl"):
        try:
            if rollout.stat().st_mtime < started_at - slack:
                continue
        except OSError:
            continue
        match = _UUID.search(rollout.stem[-36:])
        if match is None or match.group(0) in taken:
            continue
        # Created, not merely written to, since the process started: a
        # thread this Codex resumed is told apart by other means.
        created, is_child = _rollout_origin(rollout)
        if is_child or created is None or created < started_at - slack:
            continue
        rollout_cwd = _rollout_cwd(rollout)
        try:
            if rollout_cwd is None or Path(rollout_cwd).resolve() != target:
                continue
        except OSError:
            continue
        found.append(match.group(0))
    return found[0] if len(found) == 1 else None


def _rollout_origin(rollout: Path) -> tuple[float | None, bool]:
    """When a Codex thread began, and whether another thread started it.

    A thread an agent spawned (a subagent) has a rollout of its own in the
    same folder; no terminal runs it, so it is never a session's thread.
    """
    from datetime import datetime

    try:
        with rollout.open(encoding="utf-8", errors="replace") as f:
            meta = json.loads(f.readline())
        payload = meta.get("payload") if isinstance(meta.get("payload"), dict) else {}
        stamp = meta.get("timestamp") or payload.get("timestamp")
        created = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
        return created, bool(payload.get("parent_thread_id"))
    except (OSError, ValueError, AttributeError, TypeError):
        return None, False


def codex_thread_for(
    title: str | None,
    cwd: str,
    on_command_line: str | None,
    bound: str | None,
    started_at: float | None,
    others: dict[str, str | None],
) -> str | None:
    """The thread the Codex in a terminal has open.

    `title` is what the terminal shows now, `bound` what the session was
    last known to run, `others` the threads other sessions hold, each with
    that session's title.

    The title decides when it names a thread. A session's earlier binding
    outlives the thread being closed, and two tabs reopened in each other's
    place kept each other's threads and would have been swapped back at the
    next restart (19 December 2026). Thread names are not unique (a task
    run every week keeps its name), so among threads of the same name the
    one on the command line, then the one still bound, then the one written
    to since this Codex started is taken.
    """
    from backend.terminal.attention import title_names_thread
    from backend.terminal.transcript import _codex_thread_names, find_codex_rollout

    def held_elsewhere(thread: str) -> bool:
        """Another session holds it and shows it, so it is not ours to take."""
        if thread not in others:
            return False
        their_title = others[thread]
        name = names.get(thread)
        return bool(their_title and name and title_names_thread(their_title, name))

    names = _codex_thread_names()
    named: dict[str, Path] = {}
    if title:
        for thread, name in names.items():
            if not title_names_thread(title, name):
                continue
            rollout = find_codex_rollout(thread)
            if rollout is not None:
                named[thread] = rollout

    if named:
        choice: str | None = None
        if on_command_line in named:
            choice = on_command_line
        elif bound in named:
            choice = bound
        else:
            active = []
            if started_at is not None:
                for thread, rollout in named.items():
                    try:
                        if rollout.stat().st_mtime >= started_at:
                            active.append(thread)
                    except OSError:
                        continue
            if len(active) == 1:
                choice = active[0]
            elif len(named) == 1:
                choice = next(iter(named))
        return None if choice is None or held_elsewhere(choice) else choice

    # The title names no thread: one too new to have a name, whose title is
    # the folder. What the session was bound to still stands unless the
    # title shows it is another thread's.
    if title and bound and names.get(bound) and not title_names_thread(title, names[bound]):
        bound = None
    for thread in (on_command_line, bound):
        if thread and not held_elsewhere(thread):
            return thread
    if started_at is not None:
        return codex_thread_started_since(started_at, cwd, set(others))
    return None

"""What each session was doing, kept on disk so it can be reopened.

A session's shell and agent die with the backend. The tab that owned it
comes back from the browser's saved state with the same session id, and this
file is what lets the new session pick up where the old one stopped: the
agent it ran, the conversation that agent had open, and the name it went by.

Only the conversation's id is kept. The conversation itself stays where the
agent wrote it (Claude Code's transcript, Codex's rollout), and the agent
reopens it by that id.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

STORE_FILE_NAME = "sessions.json"

# Stands for "let the agent offer its conversations" where a conversation id
# is passed along as text.
PICK_CONVERSATION = "?"

# A record nobody has reopened in this long is dropped: its tab is gone from
# every browser that could ask for it, and the file should not grow for ever.
RETENTION_SECONDS = 30 * 24 * 3600
SCROLLBACK_DIR_NAME = "scrollback"
# Session ids and terminal keys become file names.
_SAFE_NAME = re.compile(r"[A-Za-z0-9_-]{1,80}")
# How long a session nobody has reopened is still offered for reopening. It
# is listed on every device's start screen and brought back by RESUME
# SESSION at the desk; past this it is only reopened by its own tab.
OFFER_SECONDS = 3 * 24 * 3600
# How stale a record's time may get while nothing else about it changes.
REFRESH_SECONDS = 24 * 3600


@dataclass
class SessionRecord:
    id: str
    project_path: str
    label: str | None = None
    label_custom: bool = False
    agent_title: str | None = None
    group: str | None = None
    # The agent the tab asked for when it opened (None: the configured one).
    agent: str | None = None
    handoff: str | None = None
    transcript_path: str | None = None
    codex_thread_id: str | None = None
    # The chat CADE created for a Cursor session when it launched it.
    cursor_chat_id: str | None = None
    # Folder each terminal's shell was in, by session key. An agent started
    # from a subfolder or a worktree is relaunched from there.
    cwds: dict[str, str] | None = None
    # Adapter id of the agent whose conversation was heard from last. A tab
    # opened as one agent can have had the other started in it by hand.
    conversation_agent: str | None = None
    # Whether something other than the shell held the terminal when this was
    # written. None where that cannot be read (Windows).
    agent_running: bool | None = None
    updated_at: float = 0.0

    @classmethod
    def from_dict(cls, raw: Any) -> SessionRecord | None:
        if not isinstance(raw, dict):
            return None
        if not isinstance(raw.get("id"), str) or not isinstance(raw.get("project_path"), str):
            return None
        known = {f.name for f in fields(cls)}
        try:
            return cls(**{k: v for k, v in raw.items() if k in known})
        except TypeError:
            return None


@dataclass(frozen=True)
class ResumePlan:
    """The agent to start and the conversation to reopen in it."""

    agent: str
    # None: the agent was running but nothing says which conversation it
    # had, so it is started on its own list of conversations to pick from.
    conversation_id: str | None


def record_for(session, agent_running: bool | None) -> SessionRecord:
    cwds = {}
    for key, terminal in session.terminals.items():
        cwd = terminal.pty.shell_cwd()
        if isinstance(cwd, str) and cwd:
            cwds[key] = cwd
    return SessionRecord(
        id=session.id,
        project_path=str(session.project_path),
        label=session.label,
        label_custom=session.label_custom,
        agent_title=session.agent_title,
        group=session.group,
        agent=session.agent,
        handoff=session.handoff,
        transcript_path=session.transcript_path,
        codex_thread_id=session.codex_thread_id,
        cursor_chat_id=session.cursor_chat_id,
        cwds=cwds or None,
        conversation_agent=session.conversation_agent,
        agent_running=agent_running,
        updated_at=time.time(),
    )


def restore_into(session, record: SessionRecord, reopening: bool = True) -> None:
    """Give a recreated session what its predecessor had learned.

    The agent reports its conversation only when it next does something, so
    without this a session reopened and closed again untouched would be
    saved with no conversation and come back empty the time after.
    """
    session.transcript_path = record.transcript_path
    session.codex_thread_id = record.codex_thread_id
    if session.cursor_chat_id is None:
        session.cursor_chat_id = record.cursor_chat_id
    if session.conversation_agent is None:
        session.conversation_agent = record.conversation_agent
    session.saved_cwds = dict(record.cwds or {})
    session.restore_scrollback = True
    # The old agent's title names the session only if that agent is coming
    # back. On a tab returning as a shell it would name it after work that
    # has ended, and a Codex started there later is matched to its thread by
    # this title.
    if reopening and session.agent_title is None:
        session.agent_title = record.agent_title
    if session.handoff is None:
        session.handoff = record.handoff


def _only_conversation(record: SessionRecord) -> str | None:
    """The agent a record's conversation belongs to when it does not say.

    A session started by a build that did not note which agent reported
    last still names its conversation; with one kind on record there is no
    doubt whose it is. With both, nothing says which was in use.
    """
    if record.transcript_path and not record.codex_thread_id:
        return "claude-code"
    if record.codex_thread_id and not record.transcript_path:
        return "codex"
    return None


def resume_plan(record: SessionRecord | None, project_path: Path) -> ResumePlan | None:
    """The conversation to reopen for a session being recreated, if any.

    None when the tab was sitting at a shell prompt, when it now points at a
    different project, or when the conversation is no longer on disk: asking
    an agent to resume one it cannot find leaves an error where a working
    tab should be.
    """
    if record is None or record.agent_running is False:
        return None
    if Path(record.project_path) != project_path:
        return None
    agent = record.conversation_agent or _only_conversation(record)
    if agent == "codex":
        from backend.terminal.transcript import find_codex_rollout

        thread = record.codex_thread_id
        if thread and find_codex_rollout(thread) is not None:
            return ResumePlan("codex", thread)
        # Codex was running here and its thread is not known, or is gone.
        # Its own picker is honest about that; another agent's older
        # conversation, which may also be on record for the tab, is not.
        if record.conversation_agent == "codex" and record.agent_running:
            return ResumePlan("codex", None)
        return None
    if agent == "claude-code" and record.transcript_path:
        transcript = Path(record.transcript_path)
        if not transcript.is_file():
            return None
        return ResumePlan("claude-code", transcript.stem)
    if agent == "cursor" and record.cursor_chat_id:
        return ResumePlan("cursor", record.cursor_chat_id)
    return None


def start_dir(record: SessionRecord | None, session_key: str, fallback: Path) -> Path:
    """Where a recreated terminal's shell starts: where the old one was."""
    saved = (record.cwds or {}).get(session_key) if record else None
    if saved and Path(saved).is_dir():
        return Path(saved)
    return fallback


# Left in a terminal by whatever ran last and would outlive it on replay:
# the alternate screen, colours, a scroll region, a hidden cursor, mouse
# reporting and bracketed paste.
_RESET_AFTER_REPLAY = (
    "\x1b[?1049l\x1b[0m\x1b[r\x1b[?25h"
    "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?2004l"
)
RESTORED_MARKER = "restored from before CADE stopped"

# Titles in old output would rename the tab after a session that has ended.
_TITLE_SEQUENCE = re.compile(r"\x1b\][012];[^\x07\x1b]*(?:\x07|\x1b\\)")


def replay_text(saved: str) -> str:
    """Saved output as it is written into a new terminal, closed off cleanly."""
    return (
        f"{saved}{_RESET_AFTER_REPLAY}\r\n"
        f"\x1b[2m── {RESTORED_MARKER} ──\x1b[0m\r\n"
    )


class ScrollbackStore:
    """What each terminal had on screen, one file per terminal.

    Kept apart from the records: it is large, changes constantly, and is
    only wanted when a terminal comes back as a plain shell. An agent that
    is relaunched redraws its own conversation.
    """

    def __init__(self, directory: Path) -> None:
        self._dir = directory

    def _file(self, session_id: str, session_key: str) -> Path | None:
        if not _SAFE_NAME.fullmatch(session_id) or not _SAFE_NAME.fullmatch(session_key):
            return None
        return self._dir / f"{session_id}.{session_key}.txt"

    def save(self, session_id: str, session_key: str, text: str) -> None:
        path = self._file(session_id, session_key)
        if path is None:
            return
        self._dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._dir, prefix=".scrollback-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as f:
                f.write(_TITLE_SEQUENCE.sub("", text))
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def load(self, session_id: str, session_key: str) -> str | None:
        path = self._file(session_id, session_key)
        if path is None:
            return None
        try:
            return path.read_text(encoding="utf-8", errors="replace") or None
        except OSError:
            return None

    def forget(self, session_id: str) -> None:
        if not _SAFE_NAME.fullmatch(session_id) or not self._dir.is_dir():
            return
        for path in self._dir.glob(f"{session_id}.*.txt"):
            path.unlink(missing_ok=True)

    def prune(self, keep: set[str]) -> None:
        """Remove files whose session no longer has a record."""
        if not self._dir.is_dir():
            return
        for path in self._dir.glob("*.txt"):
            if path.name.split(".", 1)[0] not in keep:
                path.unlink(missing_ok=True)


def _same_but_for_time(old: SessionRecord | None, new: SessionRecord) -> bool:
    """Whether saving `new` over `old` would change nothing worth a write.

    Sessions are saved every few seconds and mostly have not changed. The
    time alone is rewritten once it is old enough to matter to retention.
    """
    if old is None or new.updated_at - old.updated_at > REFRESH_SECONDS:
        return False
    return asdict(old) == {**asdict(new), "updated_at": old.updated_at}


class SessionStore:
    """The saved-sessions file."""

    def __init__(self, cade_dir: Path) -> None:
        self._path = cade_dir / STORE_FILE_NAME
        self._records: dict[str, SessionRecord] | None = None
        self.scrollback = ScrollbackStore(cade_dir / SCROLLBACK_DIR_NAME)

    def _load(self) -> dict[str, SessionRecord]:
        if self._records is not None:
            return self._records
        records: dict[str, SessionRecord] = {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError) as e:
            logger.warning("Could not read %s: %s", self._path, e)
            raw = {}
        cutoff = time.time() - RETENTION_SECONDS
        for item in raw.get("sessions", []) if isinstance(raw, dict) else []:
            record = SessionRecord.from_dict(item)
            if record is not None and record.updated_at >= cutoff:
                records[record.id] = record
        self._records = records
        self.scrollback.prune(set(records))
        return records

    def _save(self) -> None:
        records = self._load()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"sessions": [asdict(r) for r in records.values()]}, indent=2)
        # Renamed over the target so a crash mid-write cannot leave a
        # truncated file that reads as "nothing to resume".
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".sessions-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp, self._path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get(self, session_id: str) -> SessionRecord | None:
        return self._load().get(session_id)

    def records(self) -> list[SessionRecord]:
        return list(self._load().values())

    def put_all(self, records: list[SessionRecord]) -> None:
        """Save these records, leaving every other session's record alone.

        Records for sessions that are not running stay: after a restart the
        tabs reconnect one at a time, and a save in between must not forget
        the ones that have yet to come back.
        """
        stored = self._load()
        changed = False
        for record in records:
            if _same_but_for_time(stored.get(record.id), record):
                continue
            stored[record.id] = record
            changed = True
        if changed:
            self._save()

    def forget(self, session_id: str) -> None:
        if self._load().pop(session_id, None) is not None:
            self._save()
        self.scrollback.forget(session_id)


_store: SessionStore | None = None


def get_session_store() -> SessionStore:
    global _store
    if _store is None:
        _store = SessionStore(Path.home() / ".cade")
    return _store

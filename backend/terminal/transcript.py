"""An agent's recent messages, read from its own session transcript.

The phone's queue shows what an agent said before it stopped to ask, so the
user can answer without opening the session. The hooks give one line at
most; the transcript has the conversation. Claude Code writes one JSONL file
per session (its hooks name the path); Codex writes a rollout file per
thread under ~/.codex/sessions (its notify names the thread). Both formats
are internal to the agents and may change: anything unrecognised is skipped
rather than failing the read.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from backend.terminal.attention import prompt_text

logger = logging.getLogger(__name__)

# How many messages a page of the queue's history holds by default.
DEFAULT_PAGE = 20
# Longest single message sent to a client; a pasted log should not fill a phone.
MAX_MESSAGE_TEXT = 4000


@dataclass(frozen=True)
class TranscriptMessage:
    role: str  # "user", "assistant" or "tool"
    text: str

    def to_dict(self) -> dict:
        return {"role": self.role, "text": self.text}


def _clip(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MAX_MESSAGE_TEXT else text[:MAX_MESSAGE_TEXT] + " …"


def _is_wrapper(text: str) -> bool:
    """Prompts the agent's own machinery wrote: slash commands, reminders, context."""
    return text.lstrip().startswith("<")


def parse_claude(lines) -> list[TranscriptMessage]:
    """Messages from a Claude Code transcript, oldest first."""
    out: list[TranscriptMessage] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("isSidechain") or entry.get("isMeta"):
            continue
        kind = entry.get("type")
        message = entry.get("message") or {}
        content = message.get("content")
        if kind == "user":
            if isinstance(content, str):
                if content.strip() and not _is_wrapper(content):
                    out.append(TranscriptMessage("user", _clip(content)))
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        text = block.get("text") or ""
                        if text.strip() and not _is_wrapper(text):
                            out.append(TranscriptMessage("user", _clip(text)))
        elif kind == "assistant" and isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and (block.get("text") or "").strip():
                    out.append(TranscriptMessage("assistant", _clip(block["text"])))
                elif block.get("type") == "tool_use":
                    out.append(TranscriptMessage("tool", prompt_text(block.get("name") or "tool", block.get("input"))))
    return out


def parse_codex(lines) -> list[TranscriptMessage]:
    """Messages from a Codex rollout, oldest first."""
    out: list[TranscriptMessage] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("type") != "response_item":
            continue
        item = entry.get("payload") or {}
        kind = item.get("type")
        if kind == "message" and item.get("role") in ("user", "assistant"):
            for block in item.get("content") or []:
                text = block.get("text") if isinstance(block, dict) else None
                if text and text.strip() and not _is_wrapper(text):
                    out.append(TranscriptMessage(item["role"], _clip(text)))
        elif kind == "function_call":
            try:
                args = json.loads(item.get("arguments") or "{}")
            except ValueError:
                args = {}
            command = args.get("cmd") or args.get("command")
            if isinstance(command, list):
                command = " ".join(str(c) for c in command)
            out.append(TranscriptMessage("tool", f"{item.get('name') or 'tool'}: {command}" if command else (item.get("name") or "tool")))
        elif kind == "custom_tool_call":
            out.append(TranscriptMessage("tool", item.get("name") or "tool"))
    return out


# Parsed transcripts by path, kept while the file is unchanged: the queue asks
# again every time a card is dealt, and a long transcript is megabytes.
_cache: dict[str, tuple[tuple[float, int], list[TranscriptMessage]]] = {}
_CACHE_LIMIT = 32


def read_messages(path: Path, agent: str) -> list[TranscriptMessage]:
    """All messages in a transcript, oldest first; empty when it cannot be read."""
    try:
        stat = path.stat()
    except OSError:
        return []
    key = str(path)
    stamp = (stat.st_mtime, stat.st_size)
    cached = _cache.get(key)
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            messages = parse_codex(f) if agent == "codex" else parse_claude(f)
    except OSError as e:
        logger.warning("Could not read transcript %s: %s", path, e)
        return []
    if len(_cache) >= _CACHE_LIMIT:
        _cache.pop(next(iter(_cache)))
    _cache[key] = (stamp, messages)
    return messages


def page(messages: list[TranscriptMessage], before: int | None, limit: int) -> tuple[int, list[TranscriptMessage]]:
    """The `limit` messages ending just before index `before` (the end when None).

    Returns the index of the first message returned, so a client can ask for
    the page before it.
    """
    end = len(messages) if before is None else max(0, min(before, len(messages)))
    start = max(0, end - max(1, limit))
    return start, messages[start:end]


def codex_sessions_dir() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"


def find_codex_rollout(thread_id: str) -> Path | None:
    """The rollout file Codex writes for a thread, named after it."""
    if not thread_id or "/" in thread_id:
        return None
    matches = sorted(codex_sessions_dir().glob(f"*/*/*/rollout-*-{thread_id}.jsonl"))
    return matches[-1] if matches else None


def session_transcript(session) -> tuple[Path, str] | None:
    """Where a session's agent keeps its transcript, and which format it is in."""
    if session.transcript_path:
        return Path(session.transcript_path), "claude-code"
    if session.codex_thread_id:
        rollout = find_codex_rollout(session.codex_thread_id)
        if rollout is not None:
            return rollout, "codex"
    return None

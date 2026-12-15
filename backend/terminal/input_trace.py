"""Who typed what into an agent's terminal just before it stopped.

Several things can write to one agent: the tab on the desktop, a tab on the
phone, the phone's queue through the backend, and each terminal emulator
answering the agent's queries on its own. When an agent reports that its
turn was interrupted, nothing else says which of them sent the key. This
keeps the last inputs per terminal, by source, and writes them to the log
when the agent's output says a turn was interrupted.

Typed text is never kept, only its length: the log is for finding a stray
Escape, not for recording prompts.
"""

from __future__ import annotations

import logging
import re
import time
from collections import deque
from collections.abc import Callable

logger = logging.getLogger(__name__)

# Inputs kept per terminal, and how far back a report looks.
TRACE_LENGTH = 64
REPORT_WINDOW_S = 30.0

# What Codex and Claude Code print when a turn is interrupted.
_INTERRUPTED = re.compile(r"Conversation interrupted|Interrupted · What should")
# Longest tail kept between chunks, so a notice split across reads is seen.
_CARRY = 40

_NAMED = {"\x1b": "ESC", "\x03": "^C", "\x04": "^D", "\r": "Enter", "\n": "LF", "\t": "Tab", "\x7f": "Backspace"}

_TOKEN = re.compile(
    r"(?P<paste>\x1b\[200~(?P<pasted>[\s\S]*?)\x1b\[201~)"
    r"|(?P<mouse>\x1b\[<[\d;]+[Mm]|\x1b\[M[\s\S]{3})"
    r"|(?P<focus>\x1b\[[IO])"
    r"|(?P<report>\x1b\[\d+;\d+R|\x1b\[[?>][\d;]*c|\x1b\[\d*n|\x1b\[\?[\d;]*\$y|\x1b\[\?\d+u|\x1b\[[\d;]*t"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1bP[^\x1b]*\x1b\\)"
    r"|(?P<key>\x1b\[[\d;]*[A-Za-z~]|\x1bO[A-Za-z])"
    r"|(?P<alt>\x1b[^\x1b\[\]OP])"
    r"|(?P<control>[\x00-\x1f\x7f])"
    r"|(?P<text>[^\x00-\x1f\x7f]+)"
)


def summarise(data: str) -> str:
    """Name the keys in an input without repeating what was typed."""
    parts: list[str] = []
    for m in _TOKEN.finditer(data):
        kind = m.lastgroup
        if m.group("paste") is not None:
            parts.append(f"paste({len(m.group('pasted'))})")
        elif kind in ("mouse", "focus", "report"):
            parts.append(kind)
        elif kind == "key":
            parts.append("key " + m.group(0)[1:])
        elif kind == "alt":
            parts.append("ESC+char")
        elif kind == "control":
            ch = m.group(0)
            parts.append(_NAMED.get(ch, "^" + chr(ord(ch) + 64)))
        else:
            parts.append(f"text({len(m.group(0))})")
    # A burst of mouse movement would bury the one key that matters.
    collapsed: list[str] = []
    for part in parts:
        if collapsed and collapsed[-1].split(" x")[0] == part and part in ("mouse", "report", "focus"):
            base, _, count = collapsed[-1].partition(" x")
            collapsed[-1] = f"{base} x{int(count or 1) + 1}"
        else:
            collapsed.append(part)
    return " ".join(collapsed)


def client_kind(user_agent: object) -> str:
    """Whether a browser's user agent is a phone's or a desktop's."""
    if not isinstance(user_agent, str) or not user_agent:
        return "unknown"
    return "phone" if re.search(r"Mobile|Android|iPhone|iPad", user_agent) else "desktop"


class InputTrace:
    """The last inputs to one terminal, and the report when a turn is interrupted."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._inputs: deque[tuple[float, str, str]] = deque(maxlen=TRACE_LENGTH)
        self._carry = ""
        self._reported_at: float | None = None
        self._reported_input: tuple[float, str, str] | None = None

    def record(self, source: str, data: str) -> None:
        self._inputs.append((self._clock(), source, summarise(data)))

    def recent(self) -> list[tuple[float, str, str]]:
        """Inputs inside the report window, oldest first, as (seconds ago, source, keys)."""
        now = self._clock()
        return [(now - at, source, keys) for at, source, keys in self._inputs if now - at <= REPORT_WINDOW_S]

    def feed(self, output: str, label: str) -> bool:
        """Watch the agent's output; log the recent inputs if it says it was interrupted.

        An agent repaints its screen, notice included, whenever it is resized,
        so the same notice is reported again only once something new has been
        typed, or the window has passed.
        """
        text = self._carry + output
        self._carry = text[-_CARRY:]
        if not _INTERRUPTED.search(text):
            return False
        # The notice is now in the carry; drop it so the next chunk starts clean.
        self._carry = ""
        now = self._clock()
        latest = self._inputs[-1] if self._inputs else None
        repeated = latest is self._reported_input and (
            self._reported_at is not None and now - self._reported_at <= REPORT_WINDOW_S
        )
        if repeated:
            return False
        self._reported_at = now
        self._reported_input = latest
        recent = self.recent()
        if recent:
            lines = "; ".join(f"-{ago:.1f}s {source}: {keys}" for ago, source, keys in recent)
        else:
            lines = f"no input in the {REPORT_WINDOW_S:.0f}s before it"
        logger.warning("Agent turn interrupted in %s. Inputs before it: %s", label, lines)
        return True

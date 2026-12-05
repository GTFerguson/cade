"""The screen an agent terminal shows, rendered on the backend.

The phone's queue offers a waiting agent's dialog options as buttons, and
the only place those options exist is the agent's screen. A phone has a
terminal only for the sessions it has open, so for every other session the
backend renders the screen itself, from the same output buffer a tab
replays when it attaches.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pyte

from backend.models import TerminalSize

if TYPE_CHECKING:
    from backend.terminal.sessions import TerminalState


class ScreenModel:
    """A terminal emulator fed lazily from one terminal's output buffer.

    Nothing is rendered until a screen is asked for, so sessions nobody looks
    at cost nothing. After the first render only output newer than the last
    one is fed. It starts again from the whole buffer when the terminal's
    size changes, since output drawn for another size does not lay out the
    same, or when output it had not yet fed has been dropped from the buffer.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._screen: pyte.Screen | None = None
        self._stream: pyte.Stream | None = None
        self._fed_seq = 0

    async def lines(self, terminal: TerminalState) -> list[str]:
        """The terminal's screen as text, one string per row, down to the last row with text."""
        async with self._lock:
            size = terminal.size or TerminalSize()
            stale = (
                self._screen is None
                or (self._screen.columns, self._screen.lines) != (size.cols, size.rows)
                or self._fed_seq < terminal.first_seq - 1
                or self._fed_seq > terminal.last_seq
            )
            if stale:
                self._screen = pyte.Screen(size.cols, size.rows)
                self._stream = pyte.Stream(self._screen)
                self._fed_seq = 0
            # Collected on the event loop, where the buffer is written; fed in
            # a thread, because a full buffer takes the emulator about half a
            # second.
            new: list[str] = []
            for seq, data in reversed(terminal.scrollback):
                if seq <= self._fed_seq:
                    break
                new.append(data)
            new.reverse()
            self._fed_seq = terminal.last_seq
            try:
                return await asyncio.to_thread(self._feed, "".join(new))
            except Exception:
                # Half-fed, the emulator no longer matches the buffer.
                self._screen = None
                raise

    def _feed(self, data: str) -> list[str]:
        assert self._stream is not None and self._screen is not None
        if data:
            self._stream.feed(data)
        rows = [row.rstrip() for row in self._screen.display]
        while rows and not rows[-1]:
            rows.pop()
        return rows


async def attach_screens(registry, sessions: list[dict]) -> None:
    """Add the agent's screen to each listed session that waits on input.

    Only waiting sessions get one: a dialog is what the phone reads off it,
    and only a waiting agent shows one.
    """
    from backend.protocol import SessionKey

    for listed in sessions:
        if listed.get("attention") != "input":
            continue
        session = registry.get(listed["id"])
        terminal = session.get_terminal(SessionKey.CLAUDE) if session else None
        if terminal is None or terminal.exited:
            continue
        listed["screen"] = await terminal.screen.lines(terminal)

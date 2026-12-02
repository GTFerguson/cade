"""Reply to a session's agent from a device that has no tab on it.

The phone's queue shows an agent's finished turn and lets the user answer
it without opening the session. The phone has no terminal for most
sessions, so the backend types the reply into the agent terminal itself:
the text as one paste, then Enter, without taking over the terminal's size.
"""

from __future__ import annotations

import re

# Programs switch bracketed paste on and off with these (DECSET/DECRST 2004).
_PASTE_MODE = re.compile(r"\x1b\[\?2004([hl])")
# Longest tail kept between chunks, so a mode switch split across two reads
# is still seen.
_CARRY = 7


class BracketedPasteWatch:
    """Follows whether the program in a terminal wants pastes bracketed.

    Starts on: Claude Code, Codex and bash all ask for it, and a terminal
    carried over by an in-place upgrade may have asked before the output
    this watch sees.
    """

    def __init__(self) -> None:
        self.enabled = True
        self._carry = ""

    def feed(self, data: str) -> None:
        text = self._carry + data
        last = None
        for m in _PASTE_MODE.finditer(text):
            last = m.group(1)
        if last is not None:
            self.enabled = last == "h"
        self._carry = text[-_CARRY:]


def reply_input(text: str, bracketed: bool) -> str:
    """The bytes that submit `text` as one prompt: a paste, then Enter."""
    body = re.sub(r"\r?\n", "\r", text)
    if bracketed:
        body = f"\x1b[200~{body}\x1b[201~"
    return body + "\r"


def reply_refusal(session, text: str) -> str | None:
    """Why a reply to `session` cannot be typed in, or None when it can."""
    from backend.protocol import SessionKey

    if session is None:
        return "the session has ended"
    if not text.strip():
        return "the reply is empty"
    terminal = session.get_terminal(SessionKey.CLAUDE)
    if terminal is None or terminal.exited:
        return "the session has no running agent terminal"
    return None


async def reply_to_session(session, text: str) -> bool:
    """Type a reply into the session's agent terminal; False when there is none.

    Like a keystroke, a reply means the user has dealt with what the agent
    was waiting on, so the session's attention is cleared and every
    attached client told.
    """
    from backend.protocol import SessionKey
    from backend.terminal.attention import (
        apply_attention,
        attention_after_keystroke,
        broadcast_attention,
    )

    if reply_refusal(session, text) is not None:
        return False
    terminal = session.get_terminal(SessionKey.CLAUDE)
    await terminal.pty.write(reply_input(text, terminal.paste_watch.enabled))
    after = attention_after_keystroke(session.attention)
    if apply_attention(session, after, session.attention_message if after else None):
        await broadcast_attention(session)
    return True

"""Reply to a session's agent from a device that has no tab on it.

The phone's queue shows an agent's finished turn and lets the user answer
it without opening the session. The phone has no terminal for most
sessions, so the backend types the reply into the agent terminal itself:
the text as one paste, then Enter, without taking over the terminal's size.
A waiting agent's dialog is answered the same way, by the option's key.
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


async def reply_to_session(session, text: str) -> str | None:
    """Type a reply into the session's agent terminal.

    Returns why it was not typed in, or None once it was.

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

    reason = reply_refusal(session, text)
    if reason is not None:
        return reason
    terminal = session.get_terminal(SessionKey.CLAUDE)
    typed = reply_input(text, terminal.paste_watch.enabled)
    terminal.input_trace.record("queue reply", typed)
    await terminal.pty.write(typed)
    after = attention_after_keystroke(session.attention)
    if apply_attention(session, after, session.attention_message if after else None):
        await broadcast_attention(session)
    return None


# A dialog's option line, "❯ 1. Yes" or "  2. No", and the footer under the
# options; the phone's parser (frontend quick-draw.ts) reads the same shapes.
_OPTION_LINE = re.compile(r"^\s*(?:[❯›>]\s*)?(\d+)\.\s+(.+?)\s*$")
_DIALOG_FOOTER = re.compile(r"esc to cancel", re.IGNORECASE)


def dialog_offers(lines: list[str], key: str, label: str) -> bool:
    """Whether the dialog at the bottom of a screen offers `label` under `key`.

    The phone picks an option from a screen it saw seconds ago; by the time
    the answer arrives the agent may show another dialog, where the same key
    means something else.
    """
    footer = next(
        (i for i in range(len(lines) - 1, -1, -1) if _DIALOG_FOOTER.search(lines[i])), -1
    )
    start = next(
        (
            i
            for i in range(footer - 1, -1, -1)
            if (m := _OPTION_LINE.match(lines[i])) and m.group(1) == "1"
        ),
        -1,
    )
    if start < 0:
        return False
    return any(
        (m := _OPTION_LINE.match(line)) and m.group(1) == key and m.group(2) == label.strip()
        for line in lines[start:footer]
    )


async def answer_session(session, key: str, label: str) -> str | None:
    """Pick an option of the dialog an agent waits on, by its key.

    Returns why it was not typed in, or None once it was. A bare digit picks
    and confirms an option in Claude Code and Codex. Like a reply, the
    answer clears the session's attention.
    """
    from backend.protocol import SessionKey
    from backend.terminal.attention import (
        apply_attention,
        attention_after_keystroke,
        broadcast_attention,
    )

    if session is None:
        return "the session has ended"
    if not re.fullmatch(r"[1-9]", key):
        return "that is not one of the dialog's options"
    terminal = session.get_terminal(SessionKey.CLAUDE)
    if terminal is None or terminal.exited:
        return "the session has no running agent terminal"
    if not dialog_offers(await terminal.screen.lines(terminal), key, label):
        return "the prompt on the session has changed"
    terminal.input_trace.record("queue answer", key)
    await terminal.pty.write(key)
    after = attention_after_keystroke(session.attention)
    if apply_attention(session, after, session.attention_message if after else None):
        await broadcast_attention(session)
    return None

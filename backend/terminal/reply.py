"""Reply to a session's agent from a device that has no tab on it.

The phone's queue shows an agent's finished turn and lets the user answer
it without opening the session. The phone has no terminal for most
sessions, so the backend types the reply into the agent terminal itself:
the text as one paste, then Enter, without taking over the terminal's size.
A waiting agent's dialog is answered the same way, by the option's key.
A question Codex has queued is answered in Codex's own answerer.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass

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


@dataclass(frozen=True)
class QueuedQuestion:
    title: str
    options: list[str]


async def reply_to_session(session, text: str, question: QueuedQuestion | None = None) -> str | None:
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
    if question_state(await terminal.screen.lines(terminal)) is not None:
        reason = await _answer_queued_question(terminal, text, question)
        if reason is not None:
            return reason
    elif question is not None:
        return "Codex is no longer asking that question"
    else:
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

# Codex's question tool (`request_user_input_async`) does not stop the turn:
# the questions join a queue drawn above the composer, collapsed to a count
# and this hint, and Codex carries on working. shift+← opens the answerer on
# the first of them, which draws the footer below. A prompt typed into the
# composer meanwhile reaches the agent but leaves the question queued, so a
# reply to a queued question goes through the answerer. Seen in Codex 0.179
# (19 Dec 2026, scratch session); the phone's card reads the same two lines
# (frontend quick-draw-screen.ts).
_QUESTION_QUEUED = re.compile(r"shift\+← to answer")
_ANSWERER_FOOTER = re.compile(r"enter submit\s+\^\] skip")
_OPEN_ANSWERER = "\x1b[1;2D"  # shift+←
# The answerer's own last option, which turns the list into a text field.
_OTHER_ANSWER = "other"
# How long Codex gets to draw its answerer after shift+←, and how often to look.
ANSWERER_WAIT_SECONDS = 3.0
_ANSWERER_POLL_SECONDS = 0.1

QUEUED = "queued"
ANSWERING = "answering"


def question_state(lines: list[str]) -> str | None:
    """Whether a Codex screen shows queued questions, and in which form.

    QUEUED while they are collapsed to their count, ANSWERING while the
    answerer is open on one, None when the screen shows neither.
    """
    for line in reversed(lines):
        if _ANSWERER_FOOTER.search(line):
            return ANSWERING
        if _QUESTION_QUEUED.search(line):
            return QUEUED
    return None


def _answerer(lines: list[str]) -> tuple[str, list[tuple[str, str]]]:
    """Read the title and numbered options from the same terminal frame."""
    footer = next(
        (i for i in range(len(lines) - 1, -1, -1) if _ANSWERER_FOOTER.search(lines[i])), -1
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
        return "", []
    # Codex places the title between its queue heading (or position)
    # and option one. Long questions wrap across several terminal rows.
    heading = next((i for i in range(start - 1, -1, -1)
                    if "Queued follow-up inputs" in lines[i] or re.fullmatch(r"\s*\d+ of \d+\s*", lines[i])), -1)
    title = " ".join(lines[heading + 1:start]).strip()
    options: list[tuple[str, str]] = []
    for line in lines[start:footer]:
        if not line.strip():
            continue
        m = _OPTION_LINE.match(line)
        if m and int(m.group(1)) == len(options) + 1:
            options.append((m.group(1), m.group(2)))
        elif options:
            # A long choice wraps onto the rows under its number.
            key, label = options[-1]
            options[-1] = (key, f"{label} {line.strip()}")
    return title, options


def answerer_options(lines: list[str]) -> list[tuple[str, str]]:
    """The (key, label) choices of the open answerer; none for a typed answer."""
    return _answerer(lines)[1]


def _same_answer(a: str, b: str) -> bool:
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


async def _answer_queued_question(terminal, text: str, question: QueuedQuestion | None) -> str | None:
    """Answer the first question Codex has queued, in its answerer.

    `text` naming one of the question's choices picks it by its number, which
    also submits it. Anything else is typed: into the text field of a
    question without choices, or after picking "Other" on one with them.
    Returns why it was not answered, or None once it was.
    """
    lines = await terminal.screen.lines(terminal)
    if question_state(lines) == QUEUED:
        terminal.input_trace.record("queue reply", _OPEN_ANSWERER)
        await terminal.pty.write(_OPEN_ANSWERER)
        deadline = time.monotonic() + ANSWERER_WAIT_SECONDS
        while question_state(lines) != ANSWERING:
            if time.monotonic() >= deadline:
                return "Codex did not open its question"
            await asyncio.sleep(_ANSWERER_POLL_SECONDS)
            lines = await terminal.screen.lines(terminal)

    title, options = _answerer(lines)
    typed_answer = reply_input(text, terminal.paste_watch.enabled)
    if question is not None:
        if not title or " ".join(title.split()) != " ".join(question.title.split()):
            return "Codex's question changed or is not fully visible. Check the terminal"
        choices = question.options
        # A tap on an old card must never be submitted through Other.
        labels = [label for _, label in options]
        if labels and _same_answer(labels[-1], _OTHER_ANSWER):
            labels.pop()
        # Terminal wrapping changes whitespace. Case can distinguish two paths.
        if choices.count(text) != 1 or [s.split() for s in choices] != [s.split() for s in labels]:
            return "Codex's choices changed. Wait for the question to refresh"
        picked = options[choices.index(text)][0]
    else:
        picked = next((key for key, label in options if _same_answer(label, text)), None)
    if picked is not None:
        typed = picked
    elif not options:
        typed = typed_answer
    else:
        other = next((key for key, label in options if _same_answer(label, _OTHER_ANSWER)), None)
        if other is None:
            return "the question takes only its listed answers"
        typed = other + typed_answer
    terminal.input_trace.record("queue reply", typed)
    await terminal.pty.write(typed)
    return None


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

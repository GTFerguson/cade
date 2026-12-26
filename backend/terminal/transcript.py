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

import difflib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from backend.terminal.attention import prompt_text

logger = logging.getLogger(__name__)

# How many messages a page of the queue's history holds by default.
DEFAULT_PAGE = 20
# Longest single message sent to a client; a pasted log should not fill a phone.
MAX_MESSAGE_TEXT = 4000
# A tool's output is sent as its last lines, where results and errors are.
MAX_OUTPUT_LINES = 40
MAX_OUTPUT_TEXT = 4000
# An edit's diff is sent from its start, up to this much.
MAX_DIFF_TEXT = 6000
# A one-line title for a tool call, cut to fit a phone's row.
MAX_TITLE = 200

# Tools whose result is the file or listing they read, too long and too
# plain to be worth carrying: the title says what was read.
_OUTPUT_NOT_SHOWN = {"Read", "Glob", "NotebookRead", "ImageView"}


@dataclass(frozen=True)
class TranscriptMessage:
    role: str  # "user", "assistant" or "tool"
    text: str
    # A tool call's detail: name, title, detail, command, status ("ok",
    # "error", "running"), output, diff, todos. Only on role "tool".
    tool: dict | None = field(default=None, compare=False)
    # Codex marks a reply as "commentary" (a note while it works) or final.
    phase: str | None = None
    # Questions Codex put to the user in this message, each a title and the
    # options it offered (possibly none).
    questions: list[dict] | None = field(default=None, compare=False)
    # The titles of the questions this user message answers, when it is an
    # answer given in Codex's answerer and not a prompt.
    answers: list[str] | None = field(default=None, compare=False)

    # Internal identities keep questions with identical or truncated titles
    # distinct without changing the messages sent to older clients.
    question_call: str | None = field(default=None, compare=False)
    answer_keys: list[tuple[str, int] | None] | None = field(default=None, compare=False)

    def to_dict(self) -> dict:
        d: dict = {"role": self.role, "text": self.text}
        if self.questions:
            d["questions"] = self.questions
        if self.answers:
            d["answers"] = self.answers
        if self.tool is not None:
            d["tool"] = self.tool
        if self.phase:
            d["phase"] = self.phase
        return d


def _codex_questions(item: dict) -> list[dict] | None:
    """The questions a Codex message asks (its `request_user_input_async` tool).

    Codex shows them in the conversation and carries on or ends its turn.
    While it carries on they wait in a queue with their own answerer (see
    backend/terminal/reply.py); once the turn has ended the user's next
    prompt answers them.
    """
    asked = item.get("questions")
    if not isinstance(asked, list):
        return None
    questions = []
    for q in asked:
        if not isinstance(q, dict) or not isinstance(q.get("title"), str):
            continue
        options = q.get("options")
        questions.append({
            "title": q["title"],
            "options": [o for o in options if isinstance(o, str)] if isinstance(options, list) else [],
        })
    return questions or None


# An answer given in Codex's answerer reaches the agent as a user message
# wrapping a JSON list, one entry per question answered.
_QUESTION_REPLY = re.compile(
    r"^\s*<send_user_message_question_reply>(.*)</send_user_message_question_reply>\s*$", re.DOTALL
)


def _codex_answer(text: str) -> TranscriptMessage | None:
    """The user's answers to questions Codex asked, when `text` carries them."""
    m = _QUESTION_REPLY.match(text)
    if not m:
        return None
    try:
        replies = json.loads(m.group(1))
    except ValueError:
        return None
    if not isinstance(replies, list):
        return None
    answered = [
        r for r in replies
        if isinstance(r, dict) and isinstance(r.get("question"), str) and isinstance(r.get("answer"), str)
    ]
    if not answered:
        return None

    # Codex shortens and flattens long titles in the reply but preserves
    # the originating call and the question's position within it.
    def answer_key(reply: dict) -> tuple[str, int] | None:
        try:
            tool, call, index = json.loads(reply.get("questionItemId", ""))
            if tool == "request_user_input_async" and isinstance(call, str) and isinstance(index, int):
                return call, index
        except (TypeError, ValueError):
            pass
        return None

    return TranscriptMessage(
        "user",
        _clip("\n\n".join(r["answer"] for r in answered)),
        answers=[r["question"] for r in answered],
        answer_keys=[answer_key(r) for r in answered],
    )


def _clip(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MAX_MESSAGE_TEXT else text[:MAX_MESSAGE_TEXT] + " …"


def _tail(text: str | None) -> str | None:
    """A tool's output as its last lines; None when there is none."""
    if not text or not text.strip():
        return None
    lines = text.rstrip().splitlines()
    cut = len(lines) > MAX_OUTPUT_LINES
    out = "\n".join(lines[-MAX_OUTPUT_LINES:])
    if len(out) > MAX_OUTPUT_TEXT:
        out, cut = out[-MAX_OUTPUT_TEXT:], True
    return f"…\n{out}" if cut else out


def _clip_diff(diff: str | None) -> str | None:
    if not diff:
        return None
    return diff if len(diff) <= MAX_DIFF_TEXT else diff[:MAX_DIFF_TEXT] + "\n…"


def _diff(old: str, new: str) -> str | None:
    lines = difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=2)
    # The file headers say nothing the title does not.
    body = [line for line in lines if not line.startswith(("---", "+++"))]
    return _clip_diff("\n".join(body)) if body else None


def _first_line(text: str) -> str:
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return line[:MAX_TITLE]


def _tool(name: str, title: str, **extra) -> dict:
    return {
        "name": name,
        "title": title,
        "detail": extra.get("detail"),
        "command": extra.get("command"),
        "status": extra.get("status", "ok"),
        "output": extra.get("output"),
        "diff": extra.get("diff"),
        "todos": extra.get("todos"),
    }


def _result_text(content) -> str:
    """A Claude Code tool_result's content, which is text or a list of blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def _claude_tool(name: str, tool_input: dict) -> dict:
    """What a Claude Code tool call shows, before its result is known."""
    if name == "Bash":
        command = str(tool_input.get("command") or "")
        return _tool(name, _first_line(command), command=command,
                     detail=tool_input.get("description"), status="running")
    if name in ("Edit", "MultiEdit"):
        edits = tool_input.get("edits") or [tool_input]
        diff = "\n".join(
            d for e in edits if isinstance(e, dict)
            if (d := _diff(str(e.get("old_string") or ""), str(e.get("new_string") or "")))
        )
        return _tool(name, str(tool_input.get("file_path") or ""), diff=_clip_diff(diff) or None,
                     status="running")
    if name == "Write":
        content = str(tool_input.get("content") or "")
        return _tool(name, str(tool_input.get("file_path") or ""), diff=_diff("", content),
                     status="running")
    if name == "TodoWrite":
        todos = [
            {"text": str(t.get("content") or ""), "status": str(t.get("status") or "pending")}
            for t in tool_input.get("todos") or [] if isinstance(t, dict)
        ]
        return _tool(name, f"{sum(t['status'] == 'completed' for t in todos)}/{len(todos)} done",
                     todos=todos, status="running")
    if name in ("Agent", "Task"):
        return _tool(name, str(tool_input.get("description") or "subagent"), status="running")
    # MCP tools are named mcp__<server>__<tool>.
    label = " · ".join(name.split("__")[1:3]) if name.startswith("mcp__") else name
    title = prompt_text(name, tool_input).split(": ", 1)[-1][:MAX_TITLE]
    return _tool(label, title, status="running")


def _is_wrapper(text: str) -> bool:
    """Prompts the agent's own machinery wrote: slash commands, reminders, context."""
    return text.lstrip().startswith("<")


def parse_claude(lines) -> list[TranscriptMessage]:
    """Messages from a Claude Code transcript, oldest first.

    A tool call's result comes later, in a user entry naming the call; it
    fills in the call's output and status. A call with no result yet is
    still running.
    """
    out: list[TranscriptMessage] = []
    calls: dict[str, int] = {}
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
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text":
                        text = block.get("text") or ""
                        if text.strip() and not _is_wrapper(text):
                            out.append(TranscriptMessage("user", _clip(text)))
                    elif block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                        i = calls.pop(block["tool_use_id"])
                        tool = dict(out[i].tool or {})
                        tool["status"] = "error" if block.get("is_error") is True else "ok"
                        # An edit or todo list shows what it did; a read's
                        # output is the file itself.
                        shows_output = not (
                            tool["name"] in _OUTPUT_NOT_SHOWN or tool.get("diff") or tool.get("todos")
                        )
                        if shows_output:
                            tool["output"] = _tail(_result_text(block.get("content")))
                        out[i] = TranscriptMessage("tool", out[i].text, tool)
        elif kind == "assistant" and isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and (block.get("text") or "").strip():
                    out.append(TranscriptMessage("assistant", _clip(block["text"])))
                elif block.get("type") == "tool_use":
                    name = block.get("name") or "tool"
                    tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                    if block.get("id"):
                        calls[block["id"]] = len(out)
                    out.append(TranscriptMessage(
                        "tool", prompt_text(name, tool_input), _claude_tool(name, tool_input)
                    ))
    return out


def _codex_text(content) -> str:
    return "\n".join(
        b.get("text") or "" for b in content or [] if isinstance(b, dict) and b.get("text")
    )


def _codex_item(item: dict) -> list[TranscriptMessage]:
    """The messages a completed Codex item shows."""
    kind = item.get("type")
    if kind == "UserMessage":
        text = _codex_text(item.get("content"))
        answer = _codex_answer(text)
        if answer is not None:
            return [answer]
        if not text.strip() or _is_wrapper(text):
            return []
        return [TranscriptMessage("user", _clip(text))]
    if kind == "AgentMessage":
        text = _codex_text(item.get("content"))
        if not text.strip():
            return []
        return [
            TranscriptMessage(
                "assistant", _clip(text), phase=item.get("phase") or None,
                questions=_codex_questions(item),
                question_call=item.get("id") if isinstance(item.get("id"), str) else None,
            )
        ]
    if kind == "CommandExecution":
        command = item.get("command")
        if isinstance(command, list):
            # Codex runs each command as `bash -lc <script>`; the script is the command.
            wrapped = len(command) >= 3 and command[-2] == "-lc"
            command = command[-1] if wrapped else " ".join(map(str, command))
        command = str(command or "")
        exit_code = item.get("exit_code")
        if item.get("status") == "in_progress":
            status = "running"
        else:
            status = "error" if exit_code not in (0, None) else "ok"
        title = _first_line(command)
        return [TranscriptMessage("tool", title, _tool(
            "exec", title, command=command, status=status,
            output=_tail(item.get("aggregated_output")),
        ))]
    if kind == "FileChange":
        out = []
        for path, change in (item.get("changes") or {}).items():
            change = change if isinstance(change, dict) else {}
            status = "error" if item.get("status") == "failed" else "ok"
            out.append(TranscriptMessage("tool", f"Edit: {path}", _tool(
                "Edit", str(path), status=status, diff=_clip_diff(change.get("unified_diff")),
            )))
        return out
    if kind == "McpToolCall":
        name = f"{item.get('server') or 'mcp'} · {item.get('tool') or 'tool'}"
        result = item.get("result") or {}
        text = _codex_text(result.get("content")) if isinstance(result, dict) else str(result)
        args = item.get("arguments")
        detail = json.dumps(args, ensure_ascii=False)[:MAX_TITLE] if args else None
        return [TranscriptMessage("tool", name, _tool(
            name, detail or name, status="error" if item.get("status") == "failed" else "ok",
            output=_tail(text),
        ))]
    return []


def parse_codex(lines) -> list[TranscriptMessage]:
    """Messages from a Codex rollout, oldest first.

    Codex 0.174 writes each finished item (prompt, reply, command, file
    change, tool call) as a structured event beside the raw model items, and
    runs its tools through a script whose raw item says only "exec". A
    rollout with those events is read from them alone; an older one from
    its raw items.
    """
    lines = list(lines)
    items = []
    for line in lines:
        try:
            entry = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(entry, dict):
            continue
        payload = entry.get("payload")
        completed = (
            entry.get("type") == "event_msg"
            and isinstance(payload, dict)
            and payload.get("type") == "item_completed"
        )
        if completed and isinstance(payload.get("item"), dict):
            items.append(payload["item"])
    if items:
        return [m for it in items for m in _codex_item(it)]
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


def pending_questions(messages: list[TranscriptMessage], lines: list[str]) -> list[dict]:
    """Find the live queue even when the phone only fetched later messages."""
    from backend.terminal.reply import ANSWERING, question_state

    state = question_state(lines)
    if not state:
        return []
    # A skipped question or one answered by a plain prompt has no recorded
    # answer. Only the last N unanswered questions are still on screen.
    waiting = 1
    for line in reversed(lines):
        if state == ANSWERING:
            place = re.fullmatch(r"\s*(\d+) of (\d+)\s*", line)
            if place:
                waiting = int(place[2]) - int(place[1]) + 1
                break
        else:
            count = re.search(r"\?\s+(\d+)\s+questions?\b", line)
            if count:
                waiting = int(count[1])
                break
    if waiting <= 0:
        return []
    pending: list[tuple[tuple[str | None, int], dict]] = []
    for message in messages:
        for index, question in enumerate(message.questions or []):
            pending.append(((message.question_call, index), question))
        for index, title in enumerate(message.answers or []):
            key = message.answer_keys[index] if message.answer_keys else None
            # Older rollouts lack IDs. Codex presents those in FIFO order.
            match = None
            for position, (identity, question) in enumerate(pending):
                if identity == key:
                    match = position
                    break
                if match is None and (not key or not identity[0]) and question["title"] == title:
                    match = position
            if match is not None:
                pending.pop(match)
    return [question for _, question in pending[-waiting:]]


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


def _codex_thread_names() -> dict[str, str]:
    """Every Codex thread's current name, by thread id.

    Codex appends a line to its index each time a thread is named, so the
    last line for a thread is its name now.
    """
    index = codex_sessions_dir().parent / "session_index.jsonl"
    names: dict[str, str] = {}
    try:
        with index.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict):
                    continue
                thread, name = entry.get("id"), entry.get("thread_name")
                if isinstance(thread, str) and isinstance(name, str) and name.strip():
                    names[thread] = name.strip()
    except OSError:
        pass
    return names


def codex_thread_name(thread_id: str) -> str | None:
    """The name Codex gave a thread, which it also shows in the terminal title."""
    return _codex_thread_names().get(thread_id)


def _rollout_cwd(rollout: Path) -> str | None:
    """The directory a Codex thread was started in, from its rollout's first record."""
    try:
        with rollout.open(encoding="utf-8", errors="replace") as f:
            meta = json.loads(f.readline())
        return meta.get("payload", {}).get("cwd")
    except (OSError, ValueError, AttributeError):
        return None


def codex_thread_shown(title: str, project_path: Path) -> str | None:
    """The Codex thread a terminal title names, for a session whose hooks
    have not said: the one thread of that name started in the project.

    None when no thread or more than one fits, so a session is never shown
    another's conversation.
    """
    from backend.terminal.attention import title_names_thread

    found: list[str] = []
    for thread, name in _codex_thread_names().items():
        if not title_names_thread(title, name):
            continue
        rollout = find_codex_rollout(thread)
        if rollout is None:
            continue
        cwd = _rollout_cwd(rollout)
        try:
            same = cwd is not None and Path(cwd).resolve() == project_path.resolve()
        except OSError:
            same = False
        if same:
            found.append(thread)
    return found[0] if len(found) == 1 else None


def session_transcript(session, others: list | None = None) -> tuple[Path, str] | None:
    """Where a session's agent keeps its transcript, and which format it is in.

    `others` are the live sessions: a thread one of them is known to run is
    not guessed for this one from its title.
    """
    # A tab can have run both agents. The one in its terminal now decides
    # (see backend/terminal/foreground.py): a tab that went from Claude Code
    # to Codex was otherwise shown Claude Code's old conversation for good,
    # under a card whose replies went to Codex.
    running_codex = getattr(session, "conversation_agent", None) == "codex"
    if session.transcript_path and not running_codex:
        return Path(session.transcript_path), "claude-code"
    if not session.codex_thread_id:
        title = session.agent_title
        thread = codex_thread_shown(title, session.project_path) if title else None
        if thread and not any(o.codex_thread_id == thread for o in others or []):
            session.codex_thread_id = thread
    if session.codex_thread_id:
        rollout = find_codex_rollout(session.codex_thread_id)
        if rollout is not None:
            return rollout, "codex"
    return None

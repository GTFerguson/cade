---
title: Remote Sessions
created: 2026-10-14
updated: 2026-12-26
status: active
tags: [technical, backend, frontend, sessions, mobile, transport, attention, push]
---

# Remote Sessions

How several devices drive one terminal session: the output broadcaster, sequenced reconnects, the one-size policy, the session directory, agent attention, and push. This is the substrate under the mobile UI described in [[frontend-architecture#Mobile Support]].

## Purpose

A tab's PTY session lives on the backend, but until October 2026 only the browser that created it could see it: tab ids were in that browser's `localStorage`, two clients on one session split its output between them, a reconnect replayed the whole scrollback, and every client resized the PTY as it pleased. Operating a session from a phone needed all four fixed at the transport, not in the widgets.

## Output: one reader, many subscribers

`TerminalState` (`backend/terminal/sessions.py`) owns one reader task per PTY, started when the terminal is created (`ensure_reader`). The reader stamps every chunk with a sequence number and keeps it in the scrollback deque, which now holds `(seq, chunk)` and doubles as the replay ring buffer (bounded by `MAX_SCROLLBACK_SIZE`). Each attached client has an `OutputSubscriber` with a bounded queue. A subscriber that cannot keep up is dropped rather than allowed to stall the reader; its connection notices the sentinel and cold-reattaches.

The reader outlives connections. Output produced while nobody is attached lands in the buffer, which is what makes "start on the desktop, check from the phone" work.

A connection's `_drain_output` coalesces everything already queued into one `output` frame. A TUI redraw arrives as a burst of small PTY reads; sending them as one JSON message with one `seq` halves the frame count and the xterm writes.

## Handshake: the client names its session first

A connection is set up once, on the first thing the client says. `set-project` carries the folder and the `sessionId`; the handler reads it in `ConnectionHandler._wait_for_project` (`backend/websocket.py`) and only then wires the PTY, the file watcher and the rest.

A client that never sends one is given the backend's own working directory and a shell of its own, after `HANDSHAKE_DEFAULT_WAIT`. That default is right for a client with no session in mind and wrong for a tab: when every tab reconnects at once after an in-place upgrade, the page can take longer than the wait to send its handshakes. On 26 November 2026 four of ten tabs were set up this way after an upgrade. Each showed a fresh shell in the home folder where its agent had been, while the agent ran on unattached, and each left its workspace, because the `connected` reply said `group: null` (see [[tab-groups#The session owns its group]]).

Three rules keep a tab from being set up without its session:

| Rule | Where |
|---|---|
| A client with a project to name says so in the socket URL (`handshake=1`). The backend then waits `HANDSHAKE_ANNOUNCED_WAIT` and, if nothing comes, closes instead of falling back | `WebSocketClient.buildAuthedUrl`, `_announces_handshake` |
| A `set-project` that arrives after setup closes the socket with `HANDSHAKE_MISSED_CLOSE_CODE`. The client reconnects as it does after any drop, and a reconnect sends the handshake first. This covers a page loaded before the first rule existed, which is the page in the window during the upgrade that introduces it | `_handle_late_set_project` |
| `connected` carries `group` only for a connection that named a session | `_send_connected` |

Closing was chosen over re-running setup in place: by then the connection has a watcher, a provider registry and a shell on the wrong folder, and tearing those down is what closing already does.

How late a handshake can be was measured on the upgrade that installed these rules (26 November 2026, 17:40, ten tabs, a page from before the first rule). Six handshakes arrived within 0.3 s of the backend coming up and four arrived 4 to 7 s after their sockets opened. Those four were closed by the second rule and were back on their own sessions, in their own workspaces, 12 s after the upgrade, with no reload. What the page was doing in those seconds was not measured; redrawing ten terminals at once is the likely reason.

## Reconnect: delta or cold

`output` and `session-restored` frames carry `seq`. The client remembers the last `seq` per terminal (`WebSocketClient.lastSeq`) and sends the map as `lastSeq` in `set-project`. On attach (`ConnectionHandler._attach_terminal`):

| Client position | Server does |
|---|---|
| Known and still within the buffer | Replays the gap as ordinary `output` frames |
| Unknown (page reload), ahead of the buffer, or trimmed away | Sends the sanitized scrollback as `session-restored` with its `seq`; the client resets and redraws |
| New session | Buffered startup output goes through the normal chunk path so startup suppression still applies |

Chunks published between subscribing and finishing the replay also arrive on the queue; the drain skips anything at or below the last delivered `seq`, so nothing is sent twice.

When the buffer no longer starts at the beginning and the attaching client may own the size, the server nudges the PTY one row and back. Both Claude Code and Codex repaint their whole screen on SIGWINCH, which is cheaper and more faithful than replaying a raw stream drawn for a different screen. A `repaint` message triggers the same nudge on demand (the ⟳ key on the phone).

## Size: the controller owns it

The PTY has one size. The client that last typed into a terminal is its controller (`PTYSession.claim_control`); its most recent `resize` is applied, and other clients' resizes are refused. Every client is told the current size and owner through `pty-size`. A non-controller mirrors that size (`Terminal.applyPtySize`): xterm is resized to the controller's columns and the font shrinks so they fit the width (`fontSizeForCols`). Taking control restores the client's own fit.

This was chosen over tmux's smallest-client rule, which would shrink a desktop every time a phone glanced in. The cost is that typing on the phone narrows the desktop until the desktop types again; the session strip and `pty-size.controller` make the handover visible.

Input sent with `keepSize` (the queue's answer buttons) is written without claiming control, so answering a prompt from the phone does not narrow the desktop. Nor does input the terminal emulator sends by itself (`is_user_typing`): both agents ask for focus events, so until 11 December 2026 a tap on a phone's terminal sent one, took control, and redrew the agent at the phone's width on every device.

The phone's on-screen keyboard never resizes the PTY either: the input bar reports keyboard open/close before the pane shrinks, and `Terminal.lockRows` freezes the row count while it is up. The pane scrolls to the prompt line instead.

## Session directory

`GET /api/sessions` and the `list-sessions` message describe every live session (`backend/terminal/session_listing.py`): id, label, project, agent adapter, attached client count, attention, and per-terminal size, controller and last `seq`. `TabManager.adoptSession` opens a tab whose id *is* the session id, so connecting attaches to the existing PTY instead of spawning one. How a session is named across devices is in [[#What a session is called]]. The start splash polls `GET /api/sessions` while it is up and offers each live session as an ATTACH entry (a browser with no saved tabs has no other way in); the phone's menu lists every live session under its workspace, with or without a tab on the phone (`menuSessions` in `ui/mobile/command-menu.ts`), and opens one as its conversation.

The registry is not persisted to disk: PTYs do not survive the backend process ending, so a file would only list sessions that no longer exist. An in-place upgrade is different: the process execs the new build and carries the registry across in a handoff manifest, so sessions survive it (see [[../../architecture/components#In-place Upgrade]]).

## When a session ends

A session outlives a dropped connection on purpose: a page reload, an in-place upgrade or a sleeping laptop must not kill the agent. Closing a tab is different. It is the user saying they are done, and a session left up would keep an agent running where nothing shows it.

| What happens | The session |
|---|---|
| Connection drops, page reloads, backend upgrades in place | Keeps running |
| The user closes the tab (`close-session` message) | Ends, unless another client is still attached |
| The phone's `[detach]` | Keeps running; leaving a session up to return to it is what detach is for |
| `DELETE /api/sessions/{id}` (the phone's `[end]`) | Ends, whatever is attached; every attached tab is sent `session-ended` and closes |

`ConnectionHandler._handle_close_session` (`backend/websocket.py`) removes the session from the registry only when the closing client is the last one attached. The `DELETE` route ends a session from a device that may have no tab on it: the phone's `[end]`, usually on a session the desktop has open. It used to refuse an attached session with 409, which made it useless for that. Before removing the session it sends `session-ended` to every attached client, and the frontend closes that tab (`main.ts`) without sending its own `close-session`. The notice is what makes the end stick: a tab left open would reconnect, and a reconnect under the same id makes the session again and restarts its agent.

## Liveness

Server-side pings (`ws_ping_interval`) do not reach page JavaScript, and a backgrounded phone's socket can die without `onclose` ever firing. `WebSocketClient` probes on `visibilitychange` (to visible) and `online`: connected, it sends `ping` and treats three seconds without `pong` as a dead socket; waiting out a backoff, it reconnects immediately. Both go through `BaseWSClient.reconnectNow`, which detaches the stale socket's handlers first so its late close cannot schedule a second reconnect. `disconnect()` detaches the same way, which fixed a latent bug where a deliberately closed socket could later null out a newer socket's handle.

## What a session is called

A session has up to three names, and `session_name` (`backend/terminal/attention.py`) picks between them in this order: the name the user typed for its tab, the agent's own title, the project folder.

- **The typed name** is `PTYSession.label` with `label_custom` set. A tab sends its name in `set-project` and `set-label` together with `labelCustom`; only a label sent as typed sets the flag, and a label sent as not typed never replaces a typed one. Renaming a tab to nothing drops the typed name everywhere (the tab sends a blank label).
- **The agent's title** is `PTYSession.agent_title`: `AgentTitleWatch` reads every title the agent sets on its terminal and keeps the name in it (`session_title`, the same reading the tab bar makes in `tabs/session-title.ts`: the glyph in front, and Codex's "Action Required" marker, are state rather than name). A title that is only the marker, or a shell's own, leaves the last name standing. The listing sends it as `title`.

The backend reads the title itself because clients cannot be relied on for it. A client sees only the titles set while it is attached, and a phone's tabs attach on and off. Until 11 December 2026 the label was whatever the last client reported, and a tab opened onto a running session took that label as a typed name: the tab stopped following its agent, kept the name it was opened under (sometimes with "Action Required |" in front), and sent it back on every reconnect, over what the desktop had reported. Sessions in the phone's queue carried old or wrong names as a result. Now `adoptSession` treats a label as typed only when the listing says so (`labelCustom`), and shows any other as the agent's title until the tab's own terminal reports one; a tab that knows neither a typed name nor a title sends no label. Tabs saved with a Codex title frozen as their name are released when the saved state loads (`isFrozenAgentTitle`: the marker in front, or `| <folder>` at the end). A frozen Claude Code title cannot be told from a typed name; clearing the tab's name releases it.

Listings on the phone (`liveSessionName`) use the typed label, then `title`, then the folder. After an in-place upgrade from a build that did not follow titles, the name is recovered from the output kept for replay (`title_in_output`); a label a client reported stands in for display only (`current_title`).

## Attention

`PTYSession.attention` is `"input"` (the agent is waiting on a prompt), `"idle"` (a turn finished), `"working"` (a turn is under way) or `None`. It is fed by agent hooks and by the title the agent sets on its terminal (`backend/terminal/attention.py`):

| Source | Event | State |
|---|---|---|
| Claude Code `PermissionRequest` hook | a dialog appears | input, with the tool's kind and a one-line message; no push yet |
| Claude Code `Notification` hook | `permission_prompt` after a `PermissionRequest` | unchanged; the phone is pushed now |
| Claude Code `Notification` hook | `permission_prompt` with no `PermissionRequest` before it, `elicitation_dialog` | input |
| Claude Code `Notification` hook | `idle_prompt` | idle if the session was still working, otherwise unchanged |
| Claude Code `Stop` hook | | idle |
| Claude Code `UserPromptSubmit` hook | | working |
| Claude Code `PostToolUse` hook | | working, unless a prompt is waiting |
| Codex `notify` | `agent-turn-complete` | idle |
| Codex terminal title | begins with `CODEX_PROMPT_TITLE` | input |
| Codex terminal title | moves on from the prompt | working, unless the turn has already finished |
| Typing into the terminal from a client | | cleared, unless the session is working |
| No terminal output for `WORKING_SILENCE_SECONDS` | | working is dropped |

A finished tool call does not hide a prompt because tools run in parallel: one can finish while another still waits on a permission answer. Codex reports a pending approval nowhere but its terminal title, which is why the title is read (`TitleScanner`, `title_transition`). The same title names the session, with the marker dropped from it, on the backend and in the tab bar alike (see [[#What a session is called]]). No hook fires when the user interrupts a turn, so silence is the only sign that one ended early, and a working state is dropped once the terminal has been quiet for that long.

`idle_prompt` is the reminder Claude Code sends when its prompt has sat unanswered for a minute. It follows every finished turn whether or not the agent asked anything: of 86 notifications that came straight after a `Stop` in one day's hook log (26 November 2026), 75 came 60 seconds later. Read as a prompt it turned every finished tab into one waiting on the user, so it now only ends a turn whose `Stop` was missed (`IDLE_REMINDER`, `next_attention`).

`~/.cade/hooks/attention.py` is installed beside the view hook by `setup_cade_hooks` and registered for the Claude Code events in the table (`ATTENTION_HOOK_TYPES` in `backend/hooks/config.py`); CADE writes a marked `notify` line into `~/.codex/config.toml` unless the user already has one (`ensure_codex_notify`), at startup and whenever a session starts, whatever agent the tab was launched with: Codex is often started by hand in a tab launched as Claude Code, and the tab's agent never learns it. The line is never removed. It is machine-wide, read by every Codex thread, and an earlier build deleted it when any Codex tab closed (including at backend shutdown); from 15 Dec 2026 no Codex session reported a finished turn or its thread, so none rejoined the phone's queue or showed a conversation. The hook POSTs to `/api/sessions/attention`. CADE injects `CADE_SESSION_ID` into every agent's PTY environment so the hook names its session; a hook without it falls back to the unique live session in its `cwd`.

Codex's hook is placed by its thread instead (`resolve_session`). Codex 0.177 runs every thread on the machine in one background server (`codex app-server`), started by whichever terminal came first, and the server runs `notify` with that terminal's environment: the injected id names the wrong session, or one long closed. Seen on 11 December 2026 with six Codex sessions in one project: every `agent-turn-complete` since the 8th had been answered 404 (the id was dead and the folder ambiguous), so those sessions never showed a finished turn and had no conversation on the phone; while the id's session was alive it would have been given every other session's turns. The hook now sends no id when a `codex app-server` is among its ancestors (`run_by_shared_server`), and the backend looks first for the session whose `agent_title` shows the thread's name (Codex puts the thread name in the terminal title, and records names in `~/.codex/session_index.jsonl`, read by `codex_thread_name`), then for the session already known to run the thread, and only then falls back to the id and the folder. Two sessions showing the same thread name are not guessed between. A label is never used for this: it can be days old. `bind_codex_thread` records the thread on the session and takes it from any other.

A waiting session also records what it wants, `PTYSession.attention_kind`: `"question"` for a `PermissionRequest` from the `AskUserQuestion` tool and for `elicitation_dialog` (MCP servers), `"permission"` for any other `PermissionRequest`, a bare `permission_prompt` and Codex's prompt title (Codex retitles its terminal only for an approval), and `None` when the source did not say (an explicit API caller).

`PermissionRequest` exists because the `Notification` hook cannot tell a question from a permission: in a Claude Code 2.1 session on 27 November 2026, an `AskUserQuestion` dialog raised `permission_prompt` "Claude needs your permission", the same as a Bash approval. `PermissionRequest` fires as the dialog appears with `tool_name` and `tool_input`, and `prompt_text` turns those into the message ("Bash: touch a.txt", or the question itself). It did not fire for calls auto mode approved. The `permission_prompt` notification comes about six seconds later and only while the dialog is still open, so it, not `PermissionRequest`, sends the push (`is_late_reminder`, `push_attention`): a dialog answered at the desk never reaches the phone. The hook script must print nothing, because output from a `PermissionRequest` hook is read as its decision on the dialog; a test runs the generated script and checks it stays silent, and the same session showed that a silent hook leaves the dialog for the user. Claude Code waits for the hook before showing the dialog, so the script gives up on the backend after one second for this event. The kind is kept only while the state is `input` (`apply_attention`) and is carried across an in-place upgrade. `attention_at` moves only when the state itself changes, so a prompt that rewords itself keeps its place in the phone's queue, which deals the longest wait first.

A finished turn keeps the agent's closing reply as its message, up to `MAX_ATTENTION_MESSAGE`: the hook script forwards Claude Code's `Stop` field `last_assistant_message` and Codex's `last-assistant-message` (the field names checked against Claude Code 2.1.332 on 1 December 2026), so the phone's queue can show what the agent said before the user replies.

Changes are broadcast to the session's clients as `session-attention` (with `kind`) and included in the session listing (`attentionKind`, `attentionAt`). The frontend shows them on the session strip and in the menu, raises a browser `Notification` when the page is hidden (`frontend/src/ui/attention-notify.ts`), and the backend sends a Web Push for `input` and `idle`.

## Web Push and the installable app

`backend/push.py` keeps a VAPID key pair and the browsers' subscriptions under `~/.cade/push/`. Routes: `GET /api/push/status`, `POST /api/push/subscribe`, `POST /api/push/unsubscribe`, cookie-authenticated like `/api/sessions`. Delivery runs `pywebpush` in an executor; subscriptions the push service reports gone (404/410) are dropped. Without `pywebpush` installed, `push_available()` is false and everything else is unaffected.

The frontend registers `sw.js` in production builds under the base path (`frontend/src/push.ts`). The worker shows push notifications, focuses or opens the app on click, and falls back to a cached shell page for navigations when offline; it caches nothing else, so a stale script can never shadow a deploy. `manifest.webmanifest` and the icons (from the Tauri set) make the page installable, which iOS requires before it will deliver push. The mobile menu's `[notify]` entry drives subscribe and unsubscribe.

## Files on the phone

`list-files` returns a flat listing under the file tree's ignore rules (`backend/files/listing.py`, capped at `DEFAULT_FILE_LIMIT`), which the search screen ranks with `frontend/src/ui/mobile/fuzzy.ts`. `get-file-diff` runs `git diff HEAD -- <path>` (`backend/files/diff.py`); an untracked file is diffed against nothing so a new file shows as additions. Paths go through the same `validate_path` as file reads.

## Configuration

| Knob | Where | Default |
|---|---|---|
| Replay buffer per terminal | `MAX_SCROLLBACK_SIZE` in `sessions.py` | 512 KB |
| Subscriber queue depth | `SUBSCRIBER_QUEUE_LIMIT` | 4096 chunks |
| Pong timeout | `WebSocketClient.PONG_TIMEOUT_MS` | 3 s |
| Font size range and fit ratio | `frontend/src/terminal/font-size.ts` | 7 to 28 px, 0.6 em per glyph |
| Push TTL | `PUSH_TTL_SECONDS` in `push.py` | 10 min |
| File list cap | `DEFAULT_FILE_LIMIT` in `listing.py` | 20 000 |
| Point Tailscale Serve at the backend | `[phone] tailscale-serve` in `behavior.toml` | off |

## Recent messages

`GET /api/sessions/{id}/messages?before=&limit=` returns a page of a session's conversation (`{ sessionId, messages: [{ role, text }], start, total }`), oldest first, ending just before index `before` or at the latest; the phone's queue shows it on the card in hand and a session's conversation view in full, and each asks for the page before `start` when scrolled to the top. It was the `get-session-messages` socket message until 7 December 2026 (see [[#Why the queue uses HTTP, not the sockets]]). It is read from the agent's own transcript (`backend/terminal/transcript.py`): any attention hook can name it, so the endpoint records `transcript_path` (Claude Code sends it with every hook) and `thread_id` (Codex's notify) on the session even for events that change no state, and both survive an in-place upgrade. `/clear` and `/resume` change Claude Code's conversation without a hook firing, so the endpoint first reads which conversation the running process has open (`SessionRegistry.note_conversation`, from Claude Code's per-process file, see `backend/terminal/foreground.py`). A conversation just begun by `/clear` has no transcript until its first prompt; the session is pointed at where it will be written, beside the old one, and reads as empty meanwhile. Until 20 December 2026 the phone went on showing the cleared conversation until the next prompt. A latest page shorter than what the phone holds replaces it (`setMessages`) instead of being merged in. Codex's file is found by name, `~/.codex/sessions/YYYY/MM/DD/rollout-*-<thread>.jsonl` (`CODEX_HOME` if set). The parsers keep user prompts, the agent's replies and the tool calls, and skip thinking, sidechains, meta entries and prompts the agents' own machinery wrote (those starting with `<`). Each tool call carries a one-line `text` and a `tool` detail: its name, a title (the command's first line, or the file), what it was for, the full command, its status (`ok`, `error`, or `running` while no result has come), the last `MAX_OUTPUT_LINES` of its output, an edit's unified diff (up to `MAX_DIFF_TEXT`) and a todo list's items. A Claude Code call's result arrives in a later entry naming the call and fills in its output and status; edits are diffed from their old and new text, a new file shows as added lines, and a file read carries no output, since the output is the file. Codex 0.174 runs its tools through a JavaScript `exec` tool whose raw item says nothing about what ran, but writes each finished item as a structured `item_completed` event (`CommandExecution` with command, output and exit code, `FileChange` with a diff per file, `McpToolCall`, `AgentMessage` with its `phase`, `UserMessage`); a rollout with those events is read from them alone, an older one from its raw items. Codex marks its notes while it works as `phase: "commentary"`, kept so they can read quieter than its answers. A message in which Codex asks the user something (its `request_user_input_async` tool) carries `questions`, each a title and the options offered, and an answer given in Codex's answerer is a user message carrying `answers`, the titles of the questions it answers (Codex wraps it in `<send_user_message_question_reply>`, which would otherwise be skipped as machine-written): the tool shows no dialog, see [[#A question Codex asks in the conversation]]. Both formats are internal to the agents, so unrecognised lines are skipped rather than failing the read. A parsed transcript is cached until the file's size or time changes, and read off the event loop. A Codex session whose hooks have not named its thread is given the one thread whose name its terminal title shows and whose rollout was started in the session's project (`codex_thread_shown`); with none or several, and no thread another live session runs, it has no transcript until a turn completes and notify names the thread.

## Who typed what before a turn stopped

Several things write to one agent: a desktop tab, a phone tab, the phone's queue through the backend, and every attached terminal answering the agent's queries on its own. When an agent says its turn was interrupted, nothing else records which of them sent the key, and the agents' own transcripts only say "interrupted".

`backend/terminal/input_trace.py` keeps the last inputs to each terminal (`TRACE_LENGTH`), each with its source: `phone tab <id>` or `desktop tab <id>` for a socket (from the browser's user agent), `queue reply` and `queue answer` for the HTTP paths. The read loop feeds the agent's output through the same object. When the output carries Codex's "Conversation interrupted" or Claude Code's "Interrupted · What should" notice, one warning goes to `~/.cade/logs/cade.log`:

```text
Agent turn interrupted in session <id> (claude). Inputs before it: -4.2s desktop tab 1a2b3c4d: text(5) Enter; -0.1s phone tab 9f8e7d6c: ESC
```

It lists the inputs of the last `REPORT_WINDOW_S` seconds, or says there were none, which means the agent stopped without anyone typing.

- **Typed text is never kept**, only its length. Keys are named (`ESC`, `^C`, `Enter`, `paste(n)`), and what a terminal sends by itself is labelled `focus`, `report` or `mouse` so it can be told apart from a keystroke.
- **A repainted notice is not a new interruption.** An agent redraws its screen, notice included, when it is resized. The same notice is reported again only after new input or once the window has passed.
- **Not verified against a live interruption yet.** The unit tests cover the recorder and its wiring; no interruption has been captured in the installed app.

## Replying without a tab

`POST /api/sessions/{id}/reply` (`{ text }`) lets a client answer any session's agent on this backend, whether or not it is attached to that session: the phone's queue uses it for finished turns. `backend/terminal/reply.py` writes the text to the agent terminal as one paste and then Enter, without claiming control of the terminal's size, and clears the session's attention as a keystroke would. Whether to bracket the paste comes from `BracketedPasteWatch`, which follows the program's DECSET 2004 switches in the terminal's output. It starts on, because Claude Code, Codex and bash all ask for bracketed paste and a terminal carried over by an in-place upgrade may have asked before the output the new watch sees. Without brackets a multi-line reply would be submitted at its first line.

Every reply is answered with `{ ok, reason }` and logged at INFO with the session, the reply's length and the outcome. The reasons come from `reply_refusal`: the session has ended, the reply is empty, or the session has no running agent terminal. The phone keeps the card, marked "sending", until that answer comes. A refusal, no answer within `QUEUE_REQUEST_TIMEOUT_MS` (`ui/mobile/queue-api.ts`), or no way to reach the backend leaves the card marked "not sent" with the reason, puts the text back in the composer, and sends a `reply-not-sent` diagnostic. Before 2 December 2026, a reply sent while the phone's socket was reconnecting was dropped with only a console warning, the card was dealt away as if it had gone, and the backend logged nothing either way.

### Why the queue uses HTTP, not the sockets

The queue's listing, replies and answers are HTTP requests (`ui/mobile/queue-api.ts`), not socket messages. A phone's sockets die while it sleeps without the browser noticing. When the page is visible again each socket pings and waits `PONG_TIMEOUT_MS` before reconnecting, so for the first seconds after the phone is picked up, which is often the whole time it is looked at, nothing sent on a socket arrives. On 7 December 2026 the log showed the phone's eight sockets dropping together every minute or two and staying away for up to 77 s, and the queue showed what it had before the phone slept while sessions waited on permission. An HTTP request opens its own connection and works as soon as the page is visible. These were socket messages (`reply-session`, `answer-session`, `list-sessions` with screens) from 2 to 7 December 2026. A request made with the sockets silenced (a proxy dropping their bytes while passing HTTP, against a scratch backend with fake agents) listed, answered and replied correctly.

Paste and Enter in one write submits in both agents: checked by driving a real Claude Code 2.1.334 and Codex 0.173.0 through a pty on 2 December 2026.

## Answering a dialog without a tab

A waiting agent's dialog options exist only on its screen, and a phone has a terminal only for the sessions it has open. So the backend renders each agent terminal's screen itself: `ScreenModel` (`backend/terminal/screen.py`, one per `TerminalState`) feeds the terminal's output buffer, the same bytes a tab replays when it attaches, through the `pyte` terminal emulator at the terminal's size. It renders only when a screen is asked for, so sessions nobody looks at cost nothing. After the first render it feeds only output newer than the last one. It starts again from the whole buffer when the terminal's size changes, since output drawn for another size lays out differently, or when output it had not fed was dropped from the buffer. A full 512 KB buffer takes the emulator about half a second, so the feed runs in a thread, with the new output collected on the event loop where the buffer is written.

`GET /api/sessions?screens=true` adds `screen` (rows of text, trailing blank rows dropped) to each listed session whose attention is `input`; the phone asks for every listing this way. A plain listing carries no screens, so other listings do not pay for rendering.

`POST /api/sessions/{id}/answer` (`{ key, label }`) picks an option: the backend renders the screen afresh and types `key` only if `dialog_offers` finds the dialog at the bottom (the options between the last "1." line and the "esc to cancel" footer) still offering `label` under that key. The phone picked from a screen a few seconds old, and by then the agent may show another dialog where the same key means something else. Only a single digit is accepted. Like a reply, the key does not claim the terminal's size and clears the session's attention. Every answer is answered with `{ ok, reason }` and logged at INFO as `Answer to session …`.

Checked on 5 December 2026 by rendering captures of a real Claude Code 2.1.337 permission dialog and a Codex 0.174.0 approval dialog through `ScreenModel`: both rendered as on a terminal, and `dialog_offers` accepted each option under its own key and refused a key under another option's words.

### A question Codex asks in the conversation

Codex's question tool is not a dialog. Driven in a scratch session on 11 December 2026 (Codex 0.175, pty and pyte): `request_user_input_async` prints the questions and their options into the conversation, blinks the same "Action Required" title an approval does, and the turn carries on or ends with the ordinary input box showing; the user's next prompt is the answer. The rollout records it as an `AgentMessage` with `delivery: "async"` and `questions`. On the phone such a session was dealt as a permission card with nothing to press, no reply box, and the bottom of the terminal quoted at it.

A card whose conversation ends on such a message, with no dialog footer on the session's screen (`openQuestions` in `ui/mobile/quick-draw-screen.ts`), now takes a typed reply like a finished turn, offers the choices of a single question as buttons that send the choice as a prompt (`onReply`, the same `POST /api/sessions/{id}/reply`), and does not quote the terminal. Several questions get the reply box only. A dialog on screen keeps its own keys: typed text would press its shortcuts.

#### Questions queued while Codex carries on

That covers a question the turn ends on. Codex 0.179 (scratch session, pty and pyte, 19 December 2026) more often keeps working after asking, and then the question is not the end of the conversation: tool calls and notes follow it, so `openQuestions` found nothing and the card was again a permission card with nothing to press (Gary, 19 Dec: "it asks for permission but doesn't let me do anything have to enter the terminal for it"). While the turn runs, Codex holds the questions in a queue drawn above its input box, collapsed to `? 2 questions` and the hint `shift+← to answer`. shift+← opens an answerer on the first: a single question's choices numbered with `Other` added last, or a text field for a question without choices, over the footer `enter submit   ^] skip   shift+→ main prompt`, with `1 of 2` above the title when there are several. A bare digit picks and submits a choice and moves to the next question; `Other` then typed text and Enter submits the text. Each answer is written to the rollout as its own user message. A prompt typed into the input box instead reaches the agent but leaves the question queued and the title blinking. Once the turn ends the queue is gone and the next prompt is the answer, as above.

The latest Codex messages page carries `queuedQuestions` separately. The server checks the terminal even when a working session has no screen in the session list. It matches shortened reply titles by call ID and question index, then uses the live queue count to find outstanding questions across the transcript. Earlier pages leave that list intact. On 26 December 2026, 52 messages followed a question before its answer, putting the question outside the phone’s 20-message page. See `pending_questions` in `backend/terminal/transcript.py` and `test_queued_question_survives_paging_and_a_shortened_answer` in `backend/tests/test_transcript.py`.

The card and reply handler recognise the queue from the screen.

- **The card** (`queuedQuestions` in `ui/mobile/quick-draw-screen.ts`): when the screen shows the queue hint or the answerer's footer, the questions waiting are the last ones asked that no `answers` message names, as many as the screen counts (`? N questions`, or what is left after `M of N`). The count matters: a question answered by a plain prompt after its turn ended is never marked answered in the transcript, and without the count it would be dealt as the first one waiting. The card says the first question again above its answers (it may be far back in the conversation), offers its choices as buttons, takes a typed reply, and reads "has a question", since Codex's title cannot tell a question from an approval. Several questions are dealt one at a time: answering clears the wait, the title's next blink raises it again, and the card comes back on the next question.
- **The reply** (`reply_to_session` in `backend/terminal/reply.py`): when the session's screen shows the queue (`question_state`), the reply goes through the answerer instead of the input box. The backend sends shift+← unless the answerer is already open, waits up to `ANSWERER_WAIT_SECONDS` for its footer, and reads its choices off the screen (`answerer_options`). A queued button tap includes the displayed question title and options. The backend refuses the tap if the queue has closed, the full title is unavailable or the live question or options have changed. The phone hides stale choices after a failed refresh. For typed replies, text matching a choice (case and spacing aside) sends that choice's digit; any other text sends `Other`'s digit, the text as a paste and Enter; a question without choices gets the paste and Enter. Both paths use `POST /api/sessions/{id}/reply`. A rejected button tap never becomes a typed prompt. If the answerer does not open, the reply is refused with "Codex did not open its question" and the card keeps it.

Checked against Codex 0.179 by sending the same keys to a scratch session by hand; the backend path itself is covered by tests with those screens as fixtures and has not yet been watched answering a live session from the phone.

Not covered: the left arrow in Codex's empty input opens its Command Center beside the conversation, which splits the rendered screen in two columns; a card that quotes the screen then shows both.

## Reaching the backend over Tailscale

The desktop app's backend takes a free port at each launch, and Tailscale Serve proxies a fixed one, so Serve went stale on every relaunch. With `[phone] tailscale-serve` on, startup runs `backend/tailscale_serve.py`: it reads `tailscale serve status --json`, leaves Serve alone if its HTTPS root already proxies to this port (an in-place upgrade keeps the port), and otherwise runs `tailscale serve --bg <port>`. It runs in the deferred startup work beside the discovery files, so a slow or missing `tailscale` never holds up the server; failures are logged, never raised. It is off by default because Serve opens the backend to the whole tailnet, and it replaces whatever the machine's Serve site had at its root.

## Boundaries

- Reaching a desktop backend from a phone without Tailscale (a public tunnel, a certificate of its own) is deployment, not covered here; see [[../../future/remote-deployment]].
- The structured chat pane has no mobile-specific layout.
- Sessions are per backend; the directory does not span backends.

## See Also

- [[frontend-architecture]]
- [[tab-groups]]
- [[project-picker]]
- [[../reference/websocket-protocol]]
- [[../../user/mobile-guide|Mobile Guide]]

---
title: WebSocket Protocol Reference
created: 2026-02-25
updated: 2026-11-26
status: complete
tags: [reference, protocol, websocket, api]
---

# WebSocket Protocol Reference

The protocol is defined in `backend/protocol.py` (server) and `frontend/src/platform/protocol.ts` (client). All messages are JSON with a `type` field.

## Terminal

| Type | Direction | Payload | Description |
|------|-----------|---------|-------------|
| `input` | C->S | `{ data, sessionKey? }` | Terminal input. Also makes the sender the terminal's controller (see `pty-size`) and clears the session's attention state. |
| `resize` | C->S | `{ cols, rows, sessionKey? }` | Requested size. Applied only when the sender controls the terminal or nobody does; otherwise answered with `pty-size`. |
| `repaint` | C->S | `{ sessionKey? }` | Ask the TUI to redraw (the server resizes the PTY one row and back). |
| `output` | S->C | `{ data, sessionKey?, seq? }` | Terminal output. `seq` is the position in the terminal's stream; absent on synthetic frames (startup suppression flushes, error text). |
| `pty-size` | S->C | `{ sessionKey, cols, rows, controller }` | The PTY's current size and the connection id that owns it (`null` when unowned). Non-controllers render at this size. |
| `pty-exited` | S->C | `{ code, message, sessionKey? }` | PTY process exited |

See [[../core/remote-sessions]] for the broadcaster, replay and size policy behind these.

## Files

| Type | Direction | Payload | Description |
|------|-----------|---------|-------------|
| `get-tree` | C->S | `{}` | Request file tree |
| `get-file` | C->S | `{ path }` | Request file content |
| `write-file` | C->S | `{ path, content }` | Write file |
| `create-file` | C->S | `{ path, content? }` | Create new file |
| `get-children` | C->S | `{ path, showIgnored? }` | Request directory children |
| `browse-children` | C->S | `{ path }` | Browse absolute filesystem path |
| `get-plans-list` | C->S | `{ root? }` | Request the project's plans/handoffs index |
| `list-files` | C->S | `{ root? }` | Flat file listing for fuzzy search, under the tree's ignore rules |
| `get-file-diff` | C->S | `{ path, root? }` | Git diff of one file against HEAD |
| `file-tree` | S->C | `{ data: FileNode[] }` | File tree response |
| `file-children` | S->C | `{ path, children }` | Directory children response |
| `file-content` | S->C | `{ path, content, fileType, encoding, size, mime? }` | File content. `encoding` is `utf-8` (text), `base64` (binary bytes; `fileType` is `pdf`, `image` or `binary`, `mime` set) or `none` (binary over the 25 MB preview cap; `content` empty, only `size`). |
| `file-written` | S->C | `{ path }` | Write confirmation |
| `file-created` | S->C | `{ path }` | Create confirmation |
| `file-changes` | S->C | `{ changes: { event, path, isDir, ignored }[] }` | Filesystem changes, one message per debounced watcher burst. `event` is `created`, `modified` or `deleted`. `isDir` says what kind of entry to insert (`null` for a deleted path, which cannot be stat'ed); `ignored` says the project's `.gitignore` hides it. Together they let the file tree patch itself instead of refetching. A burst can hold thousands of paths (a build or test run churning a temp directory), so handlers act once per message. Bursts that queue while a send is in flight are merged into the next message. |
| `view-file` | S->C | `{ path, content, fileType, encoding, size, mime?, isPlan? }` | External view request (e.g. plan overlay); same encoding rules as `file-content` |
| `plans-list` | S->C | `{ root, plans: PlanEntry[], handoffs: PlanEntry[] }` | Plans/handoffs index (see [[frontend-architecture#Plans & Handoffs Pane]]). `PlanEntry = { name, relPath, modified, title, isLatest? }`. Re-emitted after `/compact` writes a handoff. |
| `file-list` | S->C | `{ root, files: string[], truncated }` | Relative POSIX paths, sorted; `truncated` when cut at the server's cap |
| `file-diff` | S->C | `{ path, diff, untracked, error? }` | Unified diff; `untracked` files are diffed against nothing. `error` for a non-git project or missing file. |

## Session

| Type | Direction | Payload | Description |
|------|-----------|---------|-------------|
| `connected` | S->C | `{ workingDir, connectionId, cliAgent, group?, buildVersion?, frontendVersion?, ... }` | Connection established. `connectionId` is what `pty-size.controller` refers to. `group` is the session's tab group, or `null`, and is left out for a connection that named no session; see [[../core/tab-groups]]. `buildVersion` and `frontendVersion` identify the backend build and the interface it serves, and are sent only to a client that asked with `reloadOnUpgrade`; a changed `frontendVersion` between connects means a newer interface is available. |
| `set-project` | C->S | `{ path, sessionId?, label?, group?, agent?, startAgent?, handoff?, reloadOnUpgrade?, lastSeq?, dashboardFile?, providerOverride?, initialPrompt?, chatHandoff? }` | Set project directory. Read once, before the connection is set up; a client that will send it adds `handshake=1` to the socket URL, and one that arrives after setup closes the socket with code 4002 so the client reconnects and sends it first (see [[../core/remote-sessions#Handshake: the client names its session first]]). `label` names the session in listings. `group` is the tab group the tab was last in, and `agent` the CLI agent it should run (see [[../core/project-picker]]); only a session being created takes either. `startAgent` is sent once by a tab opened from the project picker and starts the agent even where the user has asked for idle shells. `handoff` is the brief the tab was opened on, as a path inside the project, sent on every connect and taken by a session that has none. `reloadOnUpgrade` is set by a client whose page the backend serves. `lastSeq` maps session keys to the last `output.seq` seen, so a reconnect replays only the gap. `initialPrompt` seeds a new Claude Code CLI session (`claude "<prompt>"`); `chatHandoff` is a one-shot path the frontend uses to prime enhanced chat — both set only for a tab spawned from the Plans pane. See [[frontend-architecture#Plans & Handoffs Pane]]. |
| `save-session` | C->S | `{ state }` | Persist session state |
| `session-restored` | S->C | `{ sessionId, scrollback, sessionKey?, seq }` | Cold attach: full sanitized scrollback running up to `seq`. Not sent when the gap could be replayed as `output`. |
| `ping` | C->S | `{ t? }` | Liveness probe; answered with `pong` carrying the same `t` |
| `pong` | S->C | `{ t? }` | Liveness reply |
| `list-sessions` | C->S | `{ screens? }` | Live sessions on this backend. With `screens: true`, each session waiting on input carries its agent's `screen` (see [[../core/remote-sessions#Answering a dialog without a tab]]) |
| `answer-session` | C->S | `{ sessionId, key, label }` | Pick an option of the dialog a session's agent waits on, no tab needed; typed only if the dialog still shows `label` under `key`. Answered by `answer-result` |
| `answer-result` | S->C | `{ sessionId, key, ok, reason }` | Whether an `answer-session` key was typed in, and why not |
| `session-list` | S->C | `{ sessions: LiveSession[] }` | `LiveSession = { id, label, group, projectPath, agent, createdAt, lastActivity, alive, clients, attention, attentionMessage, pullRequest, terminals, screen? }`. Same shape as `GET /api/sessions`; `screen` only when asked for. |
| `session-attention` | S->C | `{ sessionId, attention, message? }` | The agent needs the user (`"input"`), finished a turn (`"idle"`) or is working again (`null`). Sent to the session's clients on change and once on attach. |
| `session-pr` | S->C | `{ sessionId, pr }` | The pull request for the branch the session works on: `{ number, title, url, draft, checks, review, conflicts }`, or `null` for none. Sent on change and once on attach when there is one; see [[../core/pull-requests]]. |
| `session-context` | S->C | `{ sessionId, context }` | Where the session's work stands: `{ branch, uncommitted, unpushed, handoff, tickets, worktree, pr }`, or `null` when nothing is known. `branch`, `uncommitted` and `unpushed` are the folder the tab was opened on (`unpushed` is `null` for a branch with no upstream). `handoff` is the brief the session is working from, `{ name, relPath, title, modified, source }` with `source` one of `chosen`, `written`, `titled`, or `null`. `tickets`, `worktree` and `pr` are that handoff's stream from the board and are empty or `null` without one. Sent on change and on attach; see [[../core/pull-requests#The strip above the terminal]]. |
| `set-group` | C->S | `{ group }` | Move the session to a tab group; an empty string takes it out of its group. |
| `close-session` | C->S | `{}` | The user closed the tab. Ends the session unless another client is attached; see [[../core/remote-sessions#When a session ends]]. |
| `group-changed` | S->C | `{ sessionId, group }` | Another client moved the session. Sent to the session's other clients, not to the one that moved it. |
| `startup-status` | S->C | `{ message }` | Startup progress indicator |
| `get-latest-plan` | C->S | `{}` | Request most recent plan file |

## Neovim

| Type | Direction | Payload | Description |
|------|-----------|---------|-------------|
| `neovim-spawn` | C->S | `{ sessionId }` | Spawn Neovim instance |
| `neovim-kill` | C->S | `{ sessionId }` | Terminate Neovim |
| `neovim-input` | C->S | `{ data }` | Terminal input to Neovim |
| `neovim-resize` | C->S | `{ cols, rows }` | Resize Neovim terminal |
| `neovim-rpc` | C->S | `{ method, args, requestId }` | RPC command |
| `neovim-ready` | S->C | `{ pid }` | Neovim running |
| `neovim-output` | S->C | `{ data }` | Terminal output from Neovim |
| `neovim-rpc-response` | S->C | `{ requestId, result?, error? }` | RPC response |
| `neovim-exited` | S->C | `{ exitCode }` | Neovim exited |

## Chat

A chat reply streams as `chat-stream` messages, each with an `event` field. The events are built in `_stream_chat_response` (`backend/websocket.py`) from the provider's events; see [[../core/provider-stack]].

| Event | Payload | Description |
|-------|---------|-------------|
| `system-info` | `{ model, sessionId, tools, slashCommands, version, modes, contextBudget }` | Sent before the reply. `contextBudget` is `{ warn, danger, window }` for the context gauge. |
| `done` | `{ usage, cost, contextTokens? }` | The reply finished. `usage` is `{ prompt_tokens, completion_tokens }` summed over every model call in the reply, which is what was billed. `contextTokens` is the last call's prompt plus completion tokens, which is how full the context window is now. The two differ when the reply ran tools, because each call resends the conversation. `contextTokens` is left out when the provider reported no usage; a client then falls back to `usage.prompt_tokens`. |

## Dashboard

See [[dashboard-interactive-primitives]] for the end-to-end design. Message shapes:

| Type | Direction | Payload | Description |
|------|-----------|---------|-------------|
| `dashboard-get-config` | C->S | `{}` | Request dashboard config |
| `dashboard-get-data` | C->S | `{ sourceId? }` | Request a fresh source snapshot |
| `dashboard-action` | C->S | `{ action, source, entityId?, patch?, message? }` | User interaction. `action: "patch"` applies `patch` to the named source via `DashboardHandler._apply_patch`. `action: "provider_message"` forwards `message` through the active provider's `send_frame` to the engine. |
| `dashboard-config` | S->C | `{ config }` | Config payload (views, panels, data sources). `config.warnings` lists problems that did not stop the config loading. |
| `dashboard-data` | S->C | `{ sources }` | Data payload keyed by source name |
| `dashboard-cleared` | S->C | `{}` | Config removed |
| `dashboard-focus-view` | S->C | `{ view_id }` | Programmatic tab switch. Frontend switches if `view_id` is declared by the current config; silent no-op otherwise. Typically emitted when the provider's server pushes a `dashboard_focus` frame. |

## Errors

| Type | Direction | Payload | Description |
|------|-----------|---------|-------------|
| `error` | S->C | `{ code, message }` | Error response |

Error codes: `pty-spawn-failed`, `pty-read-failed`, `pty-write-failed`, `file-not-found`, `file-read-failed`, `file-write-failed`, `file-create-failed`, `file-exists`, `invalid-path`, `invalid-message`, `pty-exited`, `internal-error`, `neovim-spawn-failed`, `neovim-not-found`, `neovim-rpc-failed`, `dashboard-config-error` (the config failed validation), `dashboard-patch-error` (a dashboard `patch` was refused or failed; a `dashboard-data` frame with the source's current rows follows)

## See Also

- [[frontend-architecture]] - Frontend WebSocket client
- `backend/protocol.py` - Server-side message definitions
- `frontend/src/platform/protocol.ts` - Client-side message types

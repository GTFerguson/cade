---
title: Reopening Sessions After the Backend Stops
created: 2026-12-17
updated: 2026-12-17
status: active
tags: [technical, backend, sessions, tabs, agents, persistence]
---

# Reopening Sessions After the Backend Stops

How a tab gets its agent and its conversation back after the backend has stopped: the desktop app was closed, the machine restarted, or the backend was killed. A session that is still running needs none of this; a reconnect attaches to it as described in [[remote-sessions]].

## Purpose

Closing the desktop window stops the backend (`desktop/src-tauri/src/main.rs`), and every shell and agent dies with it. The browser keeps the tabs (`TabManager`, `localStorage`), so the start screen's `RESUME SESSION` could always reopen them, but each came back as a new shell in the old project: the agent was not started unless tabs start one by default, and when it was, it began a new conversation. The work itself was still on disk, in the agent's own record of the conversation, with nothing pointing the tab at it.

## How it works

```
session running ──(every 15 s, on a new conversation, at shutdown)──▶ ~/.cade/sessions.json
                                                                            │
tab reopens with the same session id ──▶ ConnectionHandler._setup ──────────┘
        │                                    reads the record, decides what to reopen
        ▼
SessionRegistry.get_or_create(resume_conversation=…) ──▶ `claude --resume <id>` / `codex resume <id>`
```

### What is saved

`backend/terminal/session_store.py` keeps one `SessionRecord` per session id in `~/.cade/sessions.json`. The session id is the tab id, which is what ties a tab in the browser to its record.

| Field | Why it is kept |
|---|---|
| `project_path` | A record is used only for a tab still on the same project |
| `transcript_path`, `codex_thread_id` | The conversation, as the agent's hooks named it (see [[remote-sessions#Recent messages]]) |
| `conversation_agent` | Which agent reported last. A tab opened as Claude Code can have had Codex started in it by hand, and the conversation belongs to the one that wrote it |
| `agent_running` | Whether a program other than the shell held the terminal when the record was written |
| `label`, `label_custom`, `agent_title`, `group`, `agent`, `handoff` | What the session was called and where it sat, so listings read the same before the agent reports again |

Only the conversation's id is stored. The conversation stays where the agent wrote it.

### When it is saved

`SessionRegistry.save_sessions` (`backend/terminal/sessions.py`) writes a record for every running session:

- as the first step of shutdown (`backend/main.py`), and again in `SessionRegistry.stop` before any shell is closed;
- every `SAVE_INTERVAL` seconds from the registry's background loop;
- when a hook names a conversation the session did not have before (`/api/sessions/attention`).

A save changes only the records of running sessions. After a restart the tabs reconnect one at a time, and a save in between must not forget the ones still to come back. A write is skipped when nothing but the time has changed.

A record is removed when the user ends the session: closing its tab, or the phone's `[end]` (`SessionRegistry.remove`). Records untouched for `RETENTION_SECONDS` are dropped on load.

### Whether an agent was running

`PTYManager.shell_in_foreground` (`backend/terminal/pty.py`) asks the terminal which process group is in its foreground and compares it with the shell's. They match while the shell sits at its prompt and differ while anything started from it runs. That is recorded as `agent_running`, so a tab whose agent the user had exited comes back as a shell and not with a conversation they had left.

The check cannot tell an agent from any other foreground program. A tab in which the agent was exited and an editor was open at shutdown has its last conversation reopened.

### What is reopened

`resume_plan` decides, in `ConnectionHandler._setup` (`backend/websocket.py`), only for a session that is being created:

| Record | Result |
|---|---|
| None, or `agent_running` is false | Nothing reopened; the tab follows the usual start rules |
| Project differs from the tab's | Nothing reopened |
| Claude Code conversation whose transcript file is gone, or a Codex thread with no rollout | Nothing reopened |
| Claude Code conversation | `claude --resume <transcript file's name>` |
| Codex thread | `codex resume <thread id>` |

A record that names one conversation but not which agent reported last (a session started by a build that did not note it) is taken to belong to that conversation's agent.

With a plan, the session's agent becomes the one the conversation belongs to, so its environment and MCP wiring match. The agent is started even where the user has asked for idle shells (`auto-start-claude = false`): that setting is about new tabs, and this one had an agent running. A server run with `--no-claude` still starts none.

The new session is then given the old one's conversation fields (`restore_into`). An agent reports its conversation only when it next does something, so without this a tab reopened and closed again untouched would be saved empty.

### The command

Each adapter says how its agent reopens a conversation (`resume_args`, `reopen_command` in `backend/terminal/cli_agent_adapters.py`). `build_launch_command` (`backend/terminal/agent_launch.py`) types `__cade_run_reopened <args>` where it would type `__cade_run`, with the direct command as the fallback when the wrapper script is missing. The wrapper places the arguments ahead of the MCP ones because Codex takes `resume` as a subcommand. Once the agent exits, handoffs are followed as for any other launch.

### The tab's name

A tab the user has not named shows the title its agent sets on the terminal. An agent resuming a conversation sets only its program name until its next turn, so the tab would fall back to the project folder. The browser therefore saves the agent's title with the tab (`TabInfo.agentTitle`), and the backend's `connected` frame says whether the conversation was reopened (`reopened`):

| On connect | The saved title |
|---|---|
| `reopened` | Held (`TabManager.holdAgentTitle`) through the shell's prompt and the agent's bare name. It gives way to the next session name the agent sets, or to the shell's prompt once the agent has been seen, which means it exited (`TabManager.reportTerminalTitle`) |
| Session still running (`sessionRestored`) | Kept; the terminal reports the title again as usual |
| A new session with nothing reopened | Dropped |

## Design decisions

**The backend keeps the record, not the browser.** The browser cannot know the conversation id or whether the agent was running, and a session is often opened from more than one device. The tab only has to come back with the same id.

**The agent reopens its own conversation.** CADE does not save or replay the terminal. The old screen is gone; the agent redraws the conversation when it resumes it, which is also what makes the session usable again and not only readable.

**A missing conversation is checked for before the launch.** An agent told to resume something it cannot find exits with an error, which in a restored tab reads as CADE having broken the tab. Without a conversation the tab starts as a new one would.

**Cursor is not reopened.** CADE never learns which chat a Cursor session has open (`CursorAdapter.resume_args` returns None), so its tabs come back as before.

## Boundaries

- Terminal scrollback is not kept. What the shell showed before the agent started, and anything in the second (manual) terminal, is gone.
- A program other than the agent that was running at shutdown is not restarted.
- Claude Code finds a conversation by the folder it was started in. An agent started by hand from a subfolder of the project will not find its conversation when relaunched from the project root, and the error is shown in the tab.
- The API chat pane and orchestrator workers are separate from this; see [[agent-orchestration]].
- Remote tabs are recreated with a new id on resume (`handleResumeSession` in `frontend/src/main.ts`), so a remote backend that has itself restarted has no record to match.

## Configuration

Nothing is configurable. `SAVE_INTERVAL` and `CLEANUP_INTERVAL` are constants in `backend/terminal/sessions.py`; `RETENTION_SECONDS` and `REFRESH_SECONDS` in `backend/terminal/session_store.py`.

## Verification

Covered by `backend/tests/test_session_resume.py`, which includes a real shell launching a stand-in agent, and by the restart cases in `frontend/src/tabs/session-title.test.ts`. Also run against a throwaway backend (its own home folder, a stand-in `claude`) stopped with SIGTERM and started again: the second launch received `--resume` with the saved conversation. The command itself was run with Claude Code 2.1.351 on a throwaway conversation (`claude --resume <id> --mcp-config <file>` in a terminal) and showed the earlier reply. Not yet run in the installed desktop app, and `codex resume <id>` has been checked against Codex's help text only.

## See Also

- [[remote-sessions]] - sessions, reconnects, and how hooks report a conversation
- [[frontend-architecture#Session Persistence]] - what the browser keeps
- [[project-picker]] - how a new tab chooses its agent
- [[tab-groups]] - why a tab's group survives a restart

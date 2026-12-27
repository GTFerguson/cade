---
title: Reopening Sessions After the Backend Stops
created: 2026-12-17
updated: 2026-12-27
status: active
tags: [technical, backend, sessions, tabs, agents, persistence]
---

# Reopening Sessions After the Backend Stops

How a tab gets its agent and its conversation back after the backend has stopped: the desktop app was closed, the machine restarted, or the backend was killed. A session that is still running needs none of this; a reconnect attaches to it as described in [[remote-sessions]].

## Purpose

Closing the desktop window stops the backend (`desktop/src-tauri/src/main.rs`), and every shell and agent dies with it. The browser keeps the tabs (`TabManager`, `localStorage`), so the start screen's `RESUME SESSION` could always reopen them, but each came back as a new shell in the old project: the agent was not started unless tabs start one by default, and when it was, it began a new conversation. The work itself was still on disk, in the agent's own record of the conversation, with nothing pointing the tab at it.

## Terminal shutdown and background work

On Linux with a working systemd user manager, each new terminal has a
unique `cade-terminal-<uuid>.scope`. Closing the terminal or observing the
shell exit requests a stop for that scope. This reaches detached workers
even when they start new process groups. Run deliberately persistent work
in its own service. A reconnect leaves the terminal running. An in-place
upgrade transfers its scope name with the PTY descriptor. Older manifests
without a scope and systems without user scopes retain leader-only cleanup.

Project indexing has a separate lifetime. When the last connection releases
a project, CADE cancels pending rebuilds and signals the running worker.
On POSIX the worker terminates the rebuild process group on cancellation
or timeout. Each rebuild uses a private temporary directory so CADE can
remove unpacked files even if cancellation interrupts launcher startup.
A five-minute systemd scope deadline also covers launcher
children left behind if the backend disappears. User-configured CLI hooks
run independently and need their own limits.

The regression tests in `backend/tests/test_session_scope.py`,
`test_upgrade_handoff.py` and `test_nkrdn_paths.py` exercise these paths.
An abrupt backend kill can still bypass terminal cleanup.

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
| `cursor_chat_id` | The chat CADE made for a Cursor session when it launched it (see [[#Cursor]]) |
| `cwds` | The folder each terminal's shell was in, by terminal |
| `conversation_agent` | Which agent reported last. A tab opened as Claude Code can have had Codex started in it by hand, and the conversation belongs to the one that wrote it |
| `agent_running` | Whether a program other than the shell held the terminal when the record was written |
| `label`, `label_custom`, `agent_title`, `group`, `agent`, `handoff` | What the session was called and where it sat, so listings read the same before the agent reports again |

Only the conversation's id is stored. The conversation stays where the agent wrote it.

Each terminal's output is kept apart from the records, one file per terminal under `~/.cade/scrollback/` (`ScrollbackStore`). It is up to `MAX_SCROLLBACK_SIZE` a terminal and changes constantly, so while the backend runs it is written at most every `SCROLLBACK_SAVE_INTERVAL` seconds and only when there is new output; a clean stop always writes it. Terminal titles are stripped on the way in, since an old title would rename the tab after a session that has ended.

### When it is saved

`SessionRegistry.save_sessions` (`backend/terminal/sessions.py`) writes a record for every running session:

- as the first step of shutdown (`backend/main.py`), and again in `SessionRegistry.stop` before any shell is closed;
- every `SAVE_INTERVAL` seconds from the registry's background loop;
- when a hook names a conversation the session did not have before (`/api/sessions/attention`).

A save changes only the records of running sessions. After a restart the tabs reconnect one at a time, and a save in between must not forget the ones still to come back. A write is skipped when nothing but the time has changed.

A record and its output files are removed when the user ends the session: closing its tab, or the phone's `[end]` (`SessionRegistry.remove`). Records untouched for `RETENTION_SECONDS` are dropped on load, and output files with no record go with them.

### What is running, read from the terminal

Each save asks the terminal what holds it (`PTYManager.foreground`, `backend/terminal/foreground.py`): its foreground process group against the shell's, and the command line of whatever is there.

| Foreground | Recorded |
|---|---|
| The shell, at its prompt | `agent_running` false, once it has stayed there (see below) |
| A program that is not an agent (an editor, a build) | The same: nothing was running that a conversation could be reopened in |
| `claude`, `codex` or `cursor-agent` | `agent_running` true, `conversation_agent` that agent, and its conversation where the process names it |

The hooks are not enough on their own. They say which conversation a session has only when they fire and only when the report can be matched to a session. Codex runs every thread on the machine in one background server, so its reports often match none (the log of 18 December 2026 has three "matched no session" in an hour, with five sessions open on one project), and a thread that has not finished a turn has reported nothing. A session can then be running one agent while its record holds only another agent's older conversation, and reopening from that record brings back the wrong one.

The conversation is taken from the process where it can be:

- **Claude Code** keeps `<config dir>/sessions/<pid>.json` for each running process, naming its session and rewritten when the session changes. The config dir is the process's own `CLAUDE_CONFIG_DIR`, so a profile's sessions are found.
- **Codex** names nothing beside its process, so its thread is worked out (`codex_thread_for`). The terminal's title decides when it names a thread: a session's earlier binding outlives the thread being closed, and two tabs reopened in each other's place kept each other's threads and would have been swapped back at the next restart (seen on 19 December 2026 in the records of two live tabs). Thread names are not unique, since a task run every week keeps its name, so among threads of the title's name the one on a `codex resume <id>` command line is taken, then the one still bound, then the one whose rollout has been written to since this Codex started. A thread another session holds and shows is never taken from it. When the title names no thread (one too new to have a name), the binding stands unless the title shows it belongs to another thread, and last comes the one thread begun in the shell's folder since the process started (`codex_thread_started_since`), which leaves out threads an agent spawned (`parent_thread_id` in the rollout). Where nothing fits exactly, the session is left with no thread: known to be wrong is worse than unknown.

The agent is looked for in the whole foreground group, not only at its head: started through a wrapper script that does not exec it, the agent is a child of the script.

The same reading decides which conversation a phone is shown for a session (`session_transcript`, `backend/terminal/transcript.py`). A tab that went from Claude Code to Codex used to be shown Claude Code's old conversation for good, over a card whose replies went to Codex; with Codex in the terminal and no thread to name, it is shown none.

When Codex was running and no thread can be named, the record says so and the tab is reopened on Codex's own picker (`codex resume`).

### A shell at its prompt is believed slowly

Whatever stops the backend may be stopping everything: a logout or a power-off ends the agents and the backend together, and the agents go first. On 18 December 2026 the machine was shut down with two Codex sessions working; they died a fraction of a second before the final save, which found shells at their prompts, recorded both as idle, and brought them back as plain shells. (Claude Code takes longer to die and was still there to be seen.)

So a record that says an agent was running is replaced by one that says it was not only when the terminal has been without an agent for `SAVE_INTERVAL`, and never once the backend has begun to stop (`SessionRegistry._idle_since`, `_stopping`). The cost is the other way round: an agent exited less than `SAVE_INTERVAL` before CADE is closed comes back resumed.

### What is reopened

`resume_plan` decides, in `ConnectionHandler._setup` (`backend/websocket.py`), only for a session that is being created:

| Record | Result |
|---|---|
| None, or `agent_running` is false | Nothing reopened; the tab follows the usual start rules |
| Project differs from the tab's | Nothing reopened |
| Claude Code conversation whose transcript file is gone, or a Codex thread with no rollout | Nothing reopened |
| Claude Code conversation | `claude --resume <transcript file's name>` |
| Codex thread | `codex resume <thread id>` |
| Codex was running, thread unknown or its rollout gone | `codex resume`, Codex's own list to pick from |
| Cursor chat | `cursor-agent --resume <chat id>` |

A record that names one conversation but not which agent reported last (a session started by a build that did not note it) is taken to belong to that conversation's agent.

With a plan, the session's agent becomes the one the conversation belongs to, so its environment and MCP wiring match. The agent is started even where the user has asked for idle shells (`auto-start-claude = false`): that setting is about new tabs, and this one had an agent running. A server run with `--no-claude` still starts none.

The new session is given the old one's conversation fields as it is created (`restore_into`, from `SessionRegistry._create_session`). An agent reports its conversation only when it next does something, so without this a tab reopened and closed again untouched would be saved empty.

### Where the shell starts

A recreated terminal's shell starts in the folder the old one was in (`start_dir`, read from `/proc/<pid>/cwd` when the record was written), falling back to the project when that folder has gone. An agent started from a subfolder or a worktree is therefore relaunched from there. This holds for the second terminal too, which the connection makes when the interface asks for it (`ConnectionHandler._create_manual_terminal`), possibly long after the first.

### What the terminal showed

A terminal that comes back as a plain shell is given its old output: `SessionRegistry.replay_saved_output` publishes the saved text into the new terminal before its reader starts, so it precedes whatever the new shell prints and reaches clients like any earlier output. It is closed off with the sequences that undo what the last program may have left on (alternate screen, colours, scroll region, hidden cursor, mouse reporting, bracketed paste) and a dimmed line saying it was restored.

The agent's own terminal is not replayed when its conversation is reopened: the agent redraws the conversation, and both would show it twice.

### Cursor

Cursor reports nothing about the chat it has open. CADE therefore makes the chat itself before a launch (`CursorAdapter.new_conversation` runs `cursor-agent create-chat`, from `ConnectionHandler._fresh_conversation`) and starts Cursor in it with `--resume <id>`; a starting prompt goes into that chat. The id is kept on the session as `cursor_chat_id`. If the CLI fails, hangs past `NEW_CONVERSATION_TIMEOUT` or prints something that is not an id, Cursor is launched as before and the tab cannot be reopened later.

### The command

Each adapter says how its agent reopens a conversation (`resume_args`, `reopen_command` in `backend/terminal/cli_agent_adapters.py`). `build_launch_command` (`backend/terminal/agent_launch.py`) types `__cade_run_reopened <args>` where it would type `__cade_run`, with the direct command as the fallback when the wrapper script is missing. The wrapper places the arguments ahead of the MCP ones because Codex takes `resume` as a subcommand. Once the agent exits, handoffs are followed as for any other launch.

### The tab's name

A tab the user has not named shows the title its agent sets on the terminal. An agent resuming a conversation sets only its program name until its next turn, so the tab would fall back to the project folder. The browser therefore saves the agent's title with the tab (`TabInfo.agentTitle`), and the backend's `connected` frame says whether the conversation was reopened (`reopened`):

| On connect | The saved title |
|---|---|
| `reopened` | Held (`TabManager.holdAgentTitle`) through the shell's prompt and the agent's bare name. It gives way to the next session name the agent sets, or to the shell's prompt once the agent has been seen, which means it exited (`TabManager.reportTerminalTitle`) |
| Session still running (`sessionRestored`) | Kept; the terminal reports the title again as usual |
| A new session with nothing reopened | Dropped |

### What the tab was showing

The browser saves, with each tab, what it showed where that differs from a new tab (`TabInfo.view`, `frontend/src/tabs/tab-view.ts`): the full-width dashboard, the second terminal, and the right pane's plans or dashboard mode. `ProjectContextImpl` reports a change whenever one of those switches and `TabManager.setView` stores it.

A returning tab puts the view back in two steps (`restoreView`, `applyPendingView`): the terminal and the plans pane once the project has loaded, the dashboard only when its config arrives, because a project whose dashboard has gone would otherwise open on an empty one. A part still waiting to be put back is saved as it was (`viewToSave`), so changing one part in the meantime does not record the others at their defaults.

File-tree expansion, the open file and the pane widths were already kept per project; see [[frontend-architecture#UI Session Persistence]].

### Sessions with no tab on this device

A session returns when the tab that owned it reconnects under its id. A session started from the phone has its only tab on the phone, and the phone used to drop saved tabs whose session was not running, so after a restart nothing asked for it and it stayed gone.

`GET /api/sessions` now also returns `saved`: the records that have something to reopen and no running session (`describe_saved`, `backend/terminal/session_listing.py`).

- **Phone:** `phoneLanding` keeps the phone's saved tabs that are running or in that list.
- **Desk:** `RESUME SESSION` brings back the browser's own tabs and then opens a tab for every listed session it has none for (`handleResumeSession` with `withTabless`). At the desk, resuming means everything that was running on the machine. A reload after an upgrade does not do this.
- **Start screen:** sessions in the list that this browser has no saved tab for are offered as `REOPEN <name> · <agent>`.

A session nobody reopens is offered for `OFFER_SECONDS`, so tabs abandoned by starting afresh do not pile up on the start screen or all return at the next resume. Its own tab can reopen it for as long as the record is kept.

### Remote tabs

A remote tab is recreated on resume so that its tunnel and token are set up again (`handleResumeSession`). It now keeps its id, name, agent, handoff and view (`TabManager.createRemoteTab`'s `saved` argument). The id is the session id on the remote backend: under a new one that backend could neither attach the tab to a session still running nor reopen one that had stopped.

## Design decisions

**The backend keeps the record, not the browser.** The browser cannot know the conversation id or whether the agent was running, and a session is often opened from more than one device. The tab only has to come back with the same id.

**The agent reopens its own conversation.** Replaying the old screen would show the conversation without making it usable. The agent redraws it when it resumes, and saved output is used only for terminals that come back as shells.

**A missing conversation is checked for before the launch.** An agent told to resume something it cannot find exits with an error, which in a restored tab reads as CADE having broken the tab. Without a conversation the tab starts as a new one would.

## Boundaries

- A program other than the agent that was running at shutdown is not restarted. Its output is shown again; the program is not.
- An agent exited less than `SAVE_INTERVAL` before CADE closed is reopened.
- A Codex thread that cannot be named is reopened on Codex's picker, not on a guess.
- The agent is relaunched the way CADE launches agents, not the way it was started: flags typed by hand (a model, a permission mode) are not carried over. It comes back with CADE's MCP config, which an agent typed by hand in a CADE terminal now has from the start ([[agent-orchestration#An agent typed by hand]]).
- A tab that returns as a shell is not given the old agent's title; only a reopened conversation keeps its name.
- A backend killed outright leaves terminal output up to `SCROLLBACK_SAVE_INTERVAL` old, and records up to `SAVE_INTERVAL` old.
- In the agent's own terminal, what the shell showed before the agent started is not shown again when the conversation is reopened.
- A Cursor started by hand in a tab, or relaunched by a handoff, is in a chat CADE did not make; the tab reopens the chat CADE made, or none.
- The right pane's editor, symbol and worker-agent modes are not put back, and neither is the chat pane: the API chat's conversation and orchestrator workers live in the backend's memory (see [[agent-orchestration]]).
- Tab view state is per browser, like the tabs themselves.

## Configuration

Nothing is configurable. `SAVE_INTERVAL`, `SCROLLBACK_SAVE_INTERVAL` and `CLEANUP_INTERVAL` are constants in `backend/terminal/sessions.py`; `RETENTION_SECONDS`, `OFFER_SECONDS` and `REFRESH_SECONDS` in `backend/terminal/session_store.py`; `NEW_CONVERSATION_TIMEOUT` in `backend/terminal/cli_agent_adapters.py`.

## Verification

Covered by `backend/tests/test_session_resume.py` (real shells, a stand-in agent), and by `frontend/src/tabs/session-title.test.ts` and `tab-view.test.ts`.

Run on 2026-12-17 outside the test suites:

| What | How | Result |
|---|---|---|
| The whole chain | A throwaway backend (own home folder, stand-in `claude`) driven from a headless browser: open a tab, switch to the second terminal, stop the backend with SIGTERM, start it, `RESUME SESSION` | Same tab id and name, second terminal showing with its old output and the restored line, agent launched with `--resume <saved id>` |
| Claude Code 2.1.351 | `claude --resume <id> --mcp-config <file>` on a throwaway conversation, from its own folder and from the parent folder | Earlier reply shown both times; the title is the program name until the next turn |
| Codex 0.178.0 | `codex resume <id>` on a throwaway thread | Earlier reply shown |
| Cursor | `cursor-agent create-chat`, then `cursor-agent --resume <id> --approve-mcps` | A chat id in under a second; the launch was accepted but stopped at Cursor's login prompt, so the reopened chat itself was not seen |

The fixes below were committed on 18 December but not installed, so the shutdown that night ran the old build and lost its three Codex sessions the same way; they were installed on 19 December.

First run in the installed app on 18 December 2026, after a machine shutdown. Five Claude Code sessions came back on their own conversations (each tab's relaunch id checked against its conversation's title). Two Codex sessions came back as shells and a session started from the phone did not come back; the three sections above on reading the terminal, believing a prompt slowly, and sessions with no tab are the fixes, covered by tests and not yet seen through a second shutdown. Remote tabs are covered by unit tests only; no remote backend was available.

## See Also

- [[remote-sessions]] - sessions, reconnects, and how hooks report a conversation
- [[frontend-architecture#Session Persistence]] - what the browser keeps
- [[project-picker]] - how a new tab chooses its agent
- [[tab-groups]] - why a tab's group survives a restart

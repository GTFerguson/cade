---
title: Frontend Architecture
created: 2026-01-17
updated: 2026-12-26
status: active
tags: [technical, frontend, architecture, wiki-links, tabs, session-persistence, keybindings, state-machine, mobile, dashboard]
---

# Frontend Architecture

This document describes the CADE frontend component architecture, including the multi-tab system, responsive layout, and mobile support.

## Overview

The frontend is a TypeScript application built with Vite. It provides a tabbed terminal environment where each tab is an independent project context with its own terminal, file tree, and viewer.

```mermaid
graph TD
    App[App] --> TabManager[TabManager]
    App --> TabBar[TabBar]
    App --> MobileUI[MobileUI]

    TabManager --> |creates| ProjectContext[ProjectContext]
    ProjectContext --> Layout[Layout]
    ProjectContext --> Terminal[Terminal]
    ProjectContext --> FileTree[FileTree]
    ProjectContext --> MarkdownViewer[MarkdownViewer]
    ProjectContext --> WebSocketClient[WebSocketClient]

    Layout --> |containers| Terminal
    Layout --> |containers| FileTree
    Layout --> |containers| MarkdownViewer

    WebSocketClient --> Terminal
    WebSocketClient --> FileTree
    WebSocketClient --> MarkdownViewer
```

## Tab System

The tab system enables multiple projects to be open simultaneously, each with isolated state.

### TabManager (`tabs/tab-manager.ts`)

Manages the collection of open tabs and persists tab state to localStorage.

**Responsibilities:**

- Creates and destroys project tabs
- Tracks active tab
- Persists tab list to localStorage
- Emits events for tab lifecycle changes

**Events:**

| Event | Data | Description |
|-------|------|-------------|
| `tab-created` | `TabState` | New tab was created |
| `tab-switched` | `TabState` | Active tab changed |
| `tabs-changed` | `TabState[]` | Tab list modified |

### TabBar (`tabs/tab-bar.ts`)

Renders the tab bar UI above the terminal and viewer panes.

**Features:**

- Displays project name for each tab
- Active tab styled to connect with content below (Obsidian aesthetic)
- Close button on hover
- Add (+) button to open new projects
- Tab bar grid syncs with layout proportions via CSS custom properties

### ProjectContext (`tabs/project-context.ts`)

Container for a single project's components. Each tab has one ProjectContext.

**Contains:**

- Layout instance
- Terminal instance
- FileTree instance
- MarkdownViewer instance
- WebSocketClient instance

**Lifecycle:**

1. Created when tab is added
2. Sends `SET_PROJECT` message to set working directory
3. Connects WebSocket
4. Shows/hides based on active tab
5. Disposed when tab is closed

## Components

### App (`main.ts`)

The main application orchestrator. Initializes the tab system and manages top-level lifecycle.

**Responsibilities:**

- Creates TabManager and TabBar
- Handles tab events (create, switch, close)
- Initializes ProjectContext for each tab
- Manages MobileUI
- Handles application disposal on page unload

### Layout (`layout.ts`)

Manages the three-pane desktop layout and responsive switching to mobile mode.

**Desktop Layout:**

- Three resizable panes: FileTree (20%), Terminal (50%), Viewer (30%)
- Draggable resize handles between panes
- Proportions persisted via session (see [[#Session Persistence]])
- Updates CSS custom properties for tab bar alignment

**CSS Custom Properties:**

When pane proportions change, Layout updates these CSS variables on `:root`:

| Variable | Description |
|----------|-------------|
| `--layout-file-tree` | File tree pane width (e.g., `20%`) |
| `--layout-terminal` | Terminal pane width (e.g., `50%`) |
| `--layout-viewer` | Viewer pane width (e.g., `30%`) |

The tab bar uses these variables for its grid columns, so the tabs start at the terminal pane's left edge during resize. The tab area then spans the terminal and viewer columns (`.tab-area` in `styles/layout/tabs.css`): the viewer draws nothing in the bar, so opening it does not take room from the tabs. Only the stretch above the file tree stays empty, for the update marker. In the desktop window the tab area is padded at its right end by the width of the window buttons (`.tab-bar--windowed`, `--window-control-width`), so tabs stop short of them instead of running underneath.

**Mobile Layout:**

- Activated when `usesPhoneLayout()`: viewport width <= 768px, outside the desktop app
- Hides FileTree, resize handles, Viewer panes, and tab bar
- Terminal expands to full viewport
- Adds `mobile-layout` class to container

**Key Methods:**

| Method | Description |
|--------|-------------|
| `isMobile()` | Returns `usesPhoneLayout()`: viewport <= 768px, outside the desktop app |
| `getContainers()` | Returns references to pane DOM elements |
| `resetProportions()` | Restores default 20/50/30 split |

### Terminal (`terminal.ts`)

Wraps xterm.js to provide terminal emulation.

**Features:**

- Badwolf-inspired dark theme
- Automatic fit to container with ResizeObserver
- Keyboard input forwarded to server via WebSocket
- Receives output from server PTY
- Session restoration with scrollback replay
- Pastes go through xterm's `paste()` so bracketed-paste markers reach the running app (Claude Code relies on them to treat a multiline paste as one block)
- OSC 52 clipboard writes from the PTY are forwarded to the system clipboard through `@xterm/addon-clipboard` (write-only: answering OSC 52 reads would let a server-side process exfiltrate the clipboard). The backend strips OSC 52 from replayed scrollback so a reconnect cannot overwrite the clipboard with stale content.

**Key Methods:**

| Method | Description |
|--------|-------------|
| `write(data)` | Write data to terminal |
| `clear()` | Clear scrollback buffer |
| `reset()` | Reset terminal state and clear for session replay |
| `focus()` | Focus the terminal |

**File drops (`terminal/file-drop.ts`):**

A file dropped on a page with no drop handler makes the webview navigate to the file, replacing CADE with its contents. `installFileDropHandling()` (called once at boot) captures every file drop at the document level and pastes the paths, shell-quoted and space-separated, into a terminal. Each non-read-only `Terminal` registers itself as a drop target on init and unregisters on dispose; the target is the terminal under the pointer, else the one last typed in, and it gets a `file-drop-hover` highlight while a drag hovers. Drags that carry no files (kanban cards) are ignored.

Two sources feed the same routing. In a browser the HTML5 File API exposes only the file *name*, so that is what gets pasted. In the desktop app Tauri's native drag-drop event (enabled by default in `tauri.conf.json`; the window capability grants `core:event:allow-listen`) carries full paths, and the HTML5 drop is suppressed there so nothing pastes twice. Enabling native drag-drop disables HTML5 drag-and-drop on Windows only; the kanban's click-to-move menu still works there.

**ChatPane — `prefillInput(text)`:**

Sets the chat input value and focuses it without submitting. Useful for verb-sheet and command-palette integrations that want to stage a command for the user to review before sending.

**Dependencies:**

- `@xterm/xterm` - Terminal emulator
- `@xterm/addon-fit` - Auto-resize support
- `@xterm/addon-clipboard` - OSC 52 clipboard forwarding
- `@xterm/addon-web-links` - Clickable URLs
- `@xterm/addon-webgl` - WebGL renderer (with canvas fallback)

### FileTree (`file-tree.ts`)

Displays the project directory structure with vim-style keyboard navigation.

**Features:**

- Collapsible folder navigation
- Vim-style keyboard navigation (j/k/h/l/g/G)
- Incremental search with `/` key
- File type icons based on extension
- Visual highlight for recently changed files (2s duration)
- Emits `file-select` event when a file is clicked

**State Management:**

The file tree maintains navigation and search state internally. A pure state machine implementation exists in `file-tree-state.ts` for testing (see [[#File Tree State Machine]]).

**Key State:**

| Property | Description |
|----------|-------------|
| `selectedIndex` | Currently highlighted item index |
| `selectedPath` | Path of highlighted item |
| `expandedPaths` | Set of expanded directory paths |
| `searchMode` | Whether search is active |
| `searchInputFocused` | Whether typing in search input |
| `searchQuery` | Current filter text |
| `flatList` | Computed list of visible nodes |

**WebSocket Events:**

| Event | Action |
|-------|--------|
| `file-tree` | Updates tree data and re-renders |
| `file-changes` | Highlights changed files for 2s and patches the in-memory tree in place: created entries are inserted in sort order (directories first), deleted ones removed, a folder whose contents are not loaded gains a chevron when something lands in it, and a created directory loads on expand because it may already hold contents the events do not describe. One render per burst, no refetch; the tree is only refetched on connect, on the ignored-files toggle, on a manual refresh, or while an extra root is on show (change paths are relative to the project root). Bursts under collapsed folders cost nothing |

### MarkdownViewer (`markdown.ts`)

Renders file content with syntax highlighting.

**Features:**

- Basic markdown-to-HTML conversion
- Code block highlighting via highlight.js
- Wiki-link support (`[[path]]` syntax)
- Auto-refresh when viewed file changes
- PDF and image preview for binary files (see below)

**Binary files (`markdown/binary-viewers.ts`):**

The backend classifies files before reading them (known binary extensions, else a NUL-byte sniff of the first 8 KB) and sends binaries as base64 with `encoding: "base64"`, a `size` and a `mime`; binaries over 25 MB send `encoding: "none"` and only the size. Text files keep `encoding: "utf-8"`. Before this distinction a PDF was decoded as latin-1 and pushed through the syntax highlighter, which froze the pane.

`renderBinaryContent()` handles every non-text payload: PDFs are rendered page by page through `pdfjs-dist` (worker bundled by Vite, downscaled to the pane width, never upscaled), images are shown inline on a checkerboard, and anything else gets a notice with the size. Both `MarkdownViewer` and the mobile `FileViewer` route through it. Switching files disposes the active viewer, which cancels an in-flight PDF render; the statusline shows the size instead of a line count; and `i` does nothing on a binary since there is no text to edit.

**Supported Markdown:**

- Headers (h1-h3)
- Bold, italic text
- Code blocks with language detection
- Inline code
- Unordered and ordered lists
- Blockquotes
- Standard and wiki-style links

**Wiki-link Syntax:**

| Syntax | Description |
|--------|-------------|
| `[[path]]` | Link using path as display text |
| `[[path\|display]]` | Link with custom display text |

**Return affordance — `setDashboardReturn(fn, label?)`:**

Registers a callback that returns the user to wherever they opened the current file from, rendering a `[← <label>]` button in the viewer header and wiring **Esc** to it. `label` defaults to `"dash"`. This single mechanism is reused by every surface that opens a file into the viewer — the dashboard (`[← dash]`) and the Plans & Handoffs pane (`[← plans]`) both call it; passing `null` clears the affordance (e.g. file-tree selection, which has no "back"). One button, one Esc handler, parameterised label.

**Wiki-link Path Resolution:**

Wiki-links are resolved relative to the current file's directory.

| Link | From File | Resolves To |
|------|-----------|-------------|
| `[[sibling]]` | `docs/user/README.md` | `docs/user/sibling.md` |
| `[[../README]]` | `docs/user/README.md` | `docs/README.md` |
| `[[subfolder/]]` | `docs/README.md` | `docs/subfolder/README.md` |
| `[[file.md]]` | Any | No extension added (already has one) |

Resolution rules:

1. **Extension handling**: `.md` is added automatically if the filename has no extension
2. **Directory links**: Paths ending with `/` resolve to `README.md` in that directory
3. **Relative paths**: `..` and `.` segments are normalized correctly
4. **Absolute paths**: Paths starting with `/` are used as-is (from project root)

### Plans & Handoffs Pane (`plans/plans-pane.ts`)

A right-pane mode (alongside markdown/neovim/agents/dashboard/memory-symbol in `RightPaneManager`) that surfaces the project's in-flight work: plan docs (`docs/plans/*.md`) and handoff briefs (`docs/plans/handoff/*.md`, where `/compact` writes them). It answers "what's in flight, and how do I resume it" without hunting the file tree.

**Layout** — a vim-airline / tmux-powerline *statusline* row: a hard status block on the left edge (the latest handoff is `ACTIVE` filled accent-red; the rest show a compact age in a grey `bg-tertiary` block), the `.md` title in markup-green, then inline `[path] [cli] [chat]` bracket actions. Bracket header `[ PLANS & HANDOFFS ]`, accent-red section labels — all per [[../design/visual-design-philosophy|the design bible]].

**Data** — `ws.requestPlansList()` ↔ the `plans-list` event (see [[../reference/websocket-protocol#Files]]). The backend (`_handle_get_plans_list`) globs both directories, derives a display title (frontmatter `title:` / first `# ` heading / filename), sorts each group newest-first, and flags the newest handoff `isLatest`. After `/compact` writes a handoff the backend re-emits `plans-list`, so the pane refreshes live.

**Row actions** (wired in `project-context.ts`):

| Action | Effect |
|--------|--------|
| click title | Opens the doc in the markdown viewer; offers `[← plans]` return (reuses `setDashboardReturn`) |
| `[path]` | Injects the relative path into the live input (CLI terminal, or chat box in enhanced mode) without submitting |
| `[cli]` | Spawns a **new tab** running the Claude Code CLI, seeded via `claude "Read <path> and continue…"` |
| `[chat]` | Spawns a **new tab** in enhanced chat, primed with the handoff as the opening message |

**New-tab priming** extends tab creation: `TabManager.createTab(path, { initialPrompt?, chatHandoff? })` carries one-shot seeds (never persisted to localStorage) via `set-project`. The CLI seed is consumed backend-side in the `claude` launch (`terminal/sessions.py` + the WSL deferred-start path); the chat seed is replayed frontend-side as a normal `chat-message` on `connected`, so it works for any provider rather than depending on a specific chat backend.

### MobileUI (`mobile.ts`)

Orchestrates mobile-specific UI. Lazy-initialized per tab on the first WebSocket connection.

**Sockets.** `listenTo(ws)` registers its handlers on a tab's socket once; `main.ts` calls it for every tab, existing and new. The phone sends its requests (file list, file content, diffs, session list, conversation pages, replies) on the active tab's socket via `getActiveWs()`, and each answer returns on the socket that carried the request. Until 3 December 2026 the handlers sat only on the socket of the tab `MobileUI` was built with, so after switching tabs, file search, the viewer and the queue's history got no answers, and closing that tab stopped the queue updating. Events about a tab's own project (`file-changes`, `file-content`, dashboard flags, `connected`) count only from the active tab's socket; `session-list` and `session-messages` are about the whole backend and count from any.

**Queue replies never fall through.** While the queue is on screen, the composer's text is only ever a reply to the card in hand (`sendComposed`); with no reply target it stays in the box instead of being typed into the active tab. The card in hand is held (`QuickDrawScreen.render`, by its wait key) until it is answered, replied to, skipped or stops waiting, so a more urgent session arriving joins the bars instead of swapping the card, and with it the reply's destination, under the user. On 3 December 2026 a reply typed on the queue reached a different session; the queue's key handler taking Enter from the composer was one route (fixed in `79c6aa10`), the target changing under the typist the other.

That hold still let go when the session itself stopped waiting, and a session can do that on its own: Claude Code starts a new turn when a background task it launched finishes. The next card was then dealt under the half-typed reply and Enter sent it there (reproduced 7 December 2026 with fake agents on a scratch backend: text meant for one session reached another). Now, while the composer holds text (`TouchToolbar` reports it through `onComposerChange`, passed to `QuickDrawScreen.setComposing`), or while a reply to the card is sending or was refused, the card stays in hand even after its session stops waiting, marked "working now" (or "ended"), and the reply goes to it. Once the box is empty and no reply is pending, the queue deals as usual.

**Redraws that change nothing are skipped.** The queue is refreshed on a timer and on many events (attention changes, tab-bar redraws, pull request badges, background output), several times a second when sessions are busy. Each refresh builds the rows aside and swaps them in only if the result differs from what shows, ignoring the waiting times (`.quick-draw-age`), which are updated in place. Rebuilding unchanged rows reset the conversation's scroll under the finger and could drop a tap in progress. With the queue idle, full rebuilds went from about one every 2.5 s to none.

**Keyboard.** In the phone layout the terminal never takes the keyboard (`keepKeyboardOffTerminal`): focus landing on xterm's `.xterm-helper-textarea` is blurred, and a tap on the terminal focuses the composer. Typed straight into xterm, text went into the agent's input line behind the keyboard, and Android keyboards' composition re-sent whole words, which xterm passed on as repeated text.

**Screen stack model:**

Mobile navigation is a stack of full-pane screens managed by `ScreenManager` (`ui/mobile/screen-manager.ts`). The terminal is the implicit base layer — never pushed. Each screen implements the `MobileScreen` interface (`element`, `onShow()`, `onHide()`, `dispose()`); `push()` shows a screen and hides the one beneath it, `pop()` / `popToRoot()` reverse it. Crossing the breakpoint back to desktop empties the stack.

| Screen | File | Purpose |
|--------|------|---------|
| CommandMenu | `ui/mobile/command-menu.ts` | Full-pane menu: search, recent, files, viewer, dashboard, tab list with unread/attention markers, sessions on the server to adopt, reconnect, notify, theme. Vim-style `MenuNav` keys. `refresh()` re-renders in place when a `session-list` reply or push state arrives. |
| FileSearch | `ui/mobile/file-search.ts` | Fuzzy search over the flat `file-list` (`fuzzy.ts` ranks segment-start and file-name hits); tapping a result pushes a FileViewer |
| RecentFiles | `ui/mobile/recent-files.ts` | Files changed on disk this session, newest first, from `file-changes` events |
| FileExplorer | `ui/mobile/file-explorer.ts` | Nested file-tree browser; tapping a file pushes a FileViewer |
| FileViewer | `ui/mobile/file-viewer.ts` | Syntax-highlighted code / rendered markdown, with a `diff` toggle (`d`) that shows the file against HEAD via `get-file-diff` |
| DashboardScreen | `ui/mobile/dashboard-screen.ts` | Config-driven dashboard (see [Dashboard on Mobile](#dashboard-on-mobile)) |

**Input bar (`touch-toolbar.ts`):**

Two rows fixed to the bottom. The composer row is `[cmd]`, `[keys]`, a native textarea and `send`: Enter or `send` sends a prompt for the session's agent the way a queue reply goes (`MobileUI.sendComposed`, `queueApi.reply`): the backend writes it as one paste and Enter, bracketed by `BracketedPasteWatch`, so a multi-line prompt reaches the agent whole, and puts the text back in the box if it could not. Only text for the manual shell or an orchestrator agent's pane (`TerminalManager.composesToAgent` false) still goes through `TerminalManager.sendComposed`, pasted through xterm then Enter. The phone's own xterm brackets a paste only if the program's switch to bracketed paste is in the output it replayed, the last 512 KB; in a long session it was not, the paste went bare, and Codex took the Enter right after a bare paste as part of it, leaving the prompt unsent in its input box (reproduced on Codex 0.174 in a scratch session, 7 December 2026; Claude Code 2.1.339 submits either way); ↑/↓ in an empty composer recall history (`composer-history.ts`). The key strip below is shut until `[keys]` is tapped (each key goes straight to the agent, `esc` stops its turn, and the strip sat where a stray tap landed; Gary, 11 December 2026) and scrolls sideways: `esc`, `tab`, `^c`, `^d`, `↑`, `↓`, `⏎`, `y`, `n`, `A-`, `A+`, `⟳` (repaint). Tapping the terminal still focuses xterm for raw keystrokes. The bar publishes its rendered height as `--touch-toolbar-height`, which the terminal pane and every screen use as their bottom inset, and repositions above the virtual keyboard via the `visualViewport` API. Its `bottom` is the gap between the visible area and the page's bottom, `innerHeight - height - offsetTop`: the browser can pan the visible area down the page while the keyboard is up, and from the keyboard's height alone the bar rose up the screen by the amount panned. `#app`, fixed while the keyboard is open, takes the same `offsetTop` as its `top`. When the keyboard opens it tells the terminal manager first, which locks row counts (`Terminal.lockRows`) so the PTY is not resized; see [[remote-sessions#Size: the controller owns it]].

**Session strip (`ui/mobile/session-strip.ts`):**

One line above the terminal: `‹ name · agent ›` with a dot per tab. Arrows and a horizontal swipe switch sessions (`neighbourTab`), tapping the name opens the CommandMenu. Dot colours: green active, blue unread output, pulsing orange when the agent needs input, cyan when a turn finished. At the right, a button shows the active tab's pull request as its number and mark (`pullRequestMark` in `tabs/work-words.ts`) and opens it through `openExternal`; the CommandMenu rows give each session's pull request in words (`sessionMeta`, using `pullRequestWords`), live sessions included through `pullRequest` in `session-list`. Both take their wording and tone from `work-words.ts`, the same source as the desktop context strip and board, and the tone colours are one rule set in `styles/screens/board.css`. `App` tracks unread, attention and pull request per tab and calls `MobileUI.refresh()`. The pull request is `effectivePullRequest` of the tab's `session-pr` and `session-context`, which is what the desktop context strip shows, merged and closed included: the phone has no context strip, so its session strip stands in for it.

**Quick-draw queue (`ui/mobile/quick-draw.ts`, `quick-draw-screen.ts`):**

The session strip's `[n]` count (`SessionStrip.setQueue`, orange while anything is blocked) opens the queue in one tap; `[queue]`, first under "sessions" in the CommandMenu, opens it too. The count replaced the strip's old "!n waiting in another workspace" mark, which it covers. It comes from the same `session-list`, asked for every `QUEUE_COUNT_REFRESH_MS` on the phone, so it includes sessions with no tab here. The queue deals the backend's sessions that want the user one card at a time. The sessions still waiting sit at the top as bars (the tab's status glyph from `STATUS_DISPLAY` and its colour, then group and name, which get the width, the age and any mark at the right, then the message; the kind of wait is the glyph's label, since words for it crowded the names out), capped at 40% of the height and scrolling past it, the next one nearest the card in hand; tapping one brings it to the front. The card in hand fills the rest: the session and the kind of wait, then the conversation leading to it (requested with `get-session-messages`, older pages loading as it is scrolled to the top, the place kept through the queue's refreshes), then what is asked in large text, then the answers and `[open]` / `[next]`. The agent's replies read at full brightness and render as markdown (tables, lists, code), as does a finished turn's closing reply; the user's own prompts step back behind a `›`, and tool calls are one muted line each, both left as typed. Markdown is rendered with mertex.md (`MertexMD.render`) and the HTML cleaned with DOMPurify before it reaches the page: the text is the agent's, which can quote web pages, and mertex.md sanitizes only when DOMPurify is installed globally, which CADE does not do. Each message is drawn as plain text first and replaced once rendered, after the redraw that swaps it in, so a redraw that changes nothing keeps the rendering; the tool call asked about, which is the history's last line, is said once as the ask, and a finished turn's closing message is not repeated below its history. A request made while the socket is down is not waited on: the card asks again on its next redraw. Answering or skipping snaps the next one down, a skipped card moves to the top of the stack marked "skipped", and a session that joins the queue while it shows is marked "new" for `ARRIVAL_MARK_MS`. Cards are flat and square, told apart by the background step and a rule in the colour of their kind of wait. Rows share the CommandMenu's option-list CSS, and the card in hand stays at the bottom however long its prompt is, so the controls do not move from one card to the next. Answers are the dialog's own words in its own case, not bracketed (they are content, like tab names, not commands), with the dialog's number beside them and a colour from `answerTone`: red for no, green for yes, orange for anything granting more than the one call ("don't ask again", "always allow", auto mode). Each answer row is a fixed height holding two lines, so long answers are readable and the rows still never move. `MenuNav` drives it as well as taps, and a new card starts with nothing selected, so Enter does nothing until j/k pick a row. `drawQueue` orders them permission prompts, then questions, then finished turns, longest wait first within each; a waiting session with no `attentionKind` is dealt as a question, since it blocks the agent but cannot be offered permission answers. The data is the backend's session list, fetched over HTTP (`queueApi.listSessions`, `GET /api/sessions?screens=true`; why not the sockets: [[remote-sessions#Why the queue uses HTTP, not the sockets]]), which covers sessions this device has no tab for; attention frames reach a device only for sessions it has open, so the screen asks for the list every `QUEUE_REFRESH_MS` while it shows, whenever an open tab's attention changes, and at once when the page becomes visible again. Requests are coalesced, one on its way and at most one after it. The screen has no banner: the strip counts the queue and every card names its session, so a `[ queue · n ]` header only took a row. Its header element is hidden except as a quiet line: "updating" while the list on show is older than `LIST_STALE_MS`, "offline" when a fetch fails, until a fresh one is drawn (`QuickDrawScreen.setStatus`), and "not ended: …" when `[end]` was refused (`endFailed`). The CommandMenu dropped its `[ name ]` banner for the same reason. A session opened on its own offers `[end]` between `[terminal]` and `[queue]`: the first tap arms it as `[end it?]` for `END_CONFIRM_MS`, the second calls `DELETE /api/sessions/{id}` (`queueApi.end`), which ends the session on every device (see [[remote-sessions#When a session ends]]). `[new]` in the CommandMenu opens `NewSessionScreen` (`ui/mobile/new-session.ts`): the projects from `/api/projects`, most recent first, and an `[agent]` switch remembered with the desktop picker's choice; picking one opens a tab with `startAgent` (`MobileUICallbacks.onCreateSession`) and shows its conversation, which says "starting…" until the backend first lists the session. A prompt answered on another device therefore drops out at the next list. A card leads with the same glyph, names the session and group, says how long it has waited, gives the hook's message, and quotes the bottom of the agent's screen (`screenTail`) when it shows no dialog the card can answer. The screen is the one the backend renders for each waiting session, carried in the list (every listing the phone asks for includes screens; see [[remote-sessions#Answering a dialog without a tab]]), so a card has it whether or not the phone has a tab on the session. "[open]" opens the session's conversation view (below), as does every other way into a session on the phone: the strip's arrows switch the tab underneath and open its conversation, and going back from the queue opens the active tab's (`MobileUI.switchRelative`, `activeConversation`; `sessionToEnter` leaves a session the backend does not list to its terminal). Back from a conversation leads to the queue; the terminal is reached only through "[terminal]" (Gary, 11 December 2026: the conversation is "much cleaner than trying to read a terminal"); "[next]" puts the card aside for that wait only (keyed by session and `attentionAt`), so the same session waiting again is dealt again.

A card answers the prompt when the session runs an agent in `ANSWERABLE_AGENTS` (Claude Code and Codex) and `promptOptions` can read a dialog from the agent's screen: the numbered options above the footer ("Esc to cancel" in Claude Code, "Press enter to confirm or esc to cancel" in Codex), with wrapped lines and descriptions kept as detail. Each option becomes a row sending its digit, which in both agents picks and confirms the option (checked in scratch sessions: Claude Code 2.1 on 27 November 2026, Codex 0.172 on 30 November 2026, including Claude Code's Write and Edit dialogs). `answerText` drops the keyboard hint the terminal shows after an answer ("(y)", "(esc)", "(shift+tab)"). The screen quote is dropped when the answers are listed. Claude Code's message comes from its `PermissionRequest` hook; Codex has no hook and its terminal title says only that it is waiting, so its card shows the `$ command` line from above the dialog's options instead (`promptCommand`). The options are read, never assumed: the dialog seen on 27 November 2026 had four options, and the "3" that meant "No" in the older three-option layout now switches the session to auto mode. Options that open a text field ("Type something.", "Chat about this") are left out, and multi-select or multi-question dialogs get no answers because one key does not finish them. Answering deals the next card under the finger, so a card ignores answers for `CARD_SETTLE_MS` after it is dealt, and each row's click is bound to its own action rather than its index. Before sending, the latest listed screen is read again and the key sent only if the same option still sits under it. The wait is then marked answered, so its card is never dealt or answered again, and the next card is dealt. The key goes to the backend with the option's words (`MobileUI.answerFromQueue`, `queueApi.answer`), which checks the dialog once more against the screen as it is now, types the key without making the phone the terminal's size controller ([[remote-sessions#Size: the controller owns it]]), and says whether it went in. A refusal, no answer within `QUEUE_REQUEST_TIMEOUT_MS`, or no way to reach the backend brings the card back to hand (`QuickDrawScreen.answerFailed`) marked "not answered" with the reason, and sends an `answer-not-sent` diagnostic. Until 5 December 2026 the options were read off the terminal of a tab open on the phone, so every other session's card offered only "[open]"; the phone usually has one tab, so most permission cards had no answers.

**A session's conversation, not its terminal.** On the phone a session opens as its conversation (`MobileUI.openSession`): a `QuickDrawScreen` constructed with `{ focus: id }`, pushed over the queue. It draws that one session's card whatever the session is doing, with a card kind of `"open"` (glyph working or quiet) when it waits on nothing, and keeps it on screen as the session moves between states and after it ends. Its conversation is keyed by the session rather than by each wait, and asks for the latest page every `FOCUS_REFRESH_MS`, merged after any earlier pages already loaded, so it follows the agent as it works; a page that could not be fetched is asked for again on the next redraw (`messagesFailed`). The composer takes a prompt whenever no dialog is up, including while the agent works. Under it, `[terminal]` opens the raw terminal (`MobileUI.openTerminal`: the tab, or adopting the session) and `[queue]` goes back. The terminal view on a phone redrew too much to follow (Gary, 7 December 2026: "the sessions seem to spaz out a bit"); the roadmap had left the default between the two views open until both existed, and Gary chose the conversation. The queue and the session view share their data, answers, replies and history through `MobileUI.cardCallbacks`. The header names the session, and the card's first line says instead what it is doing and which agent runs it ("working · Codex"). `[terminal]` pops every screen and shows the tab's terminal; there the toolbar's `[convo]` (`TouchToolbar.setParts({ conversation })`, shown only while no screen is on top and the active tab's session is listed as running) opens the conversation again. `[cmd]` and the strip's name open the CommandMenu over whatever is showing and close it only when it is on top, so leaving the menu returns to the conversation rather than its terminal.

**File previews in replies.** The queue and focused conversation share the Markdown renderer in `ui/mobile/message-markdown.ts`. After sanitising the reply it uses `patchLinks` and `linkifyElement` from core chat. Local image references become links so a history refresh doesn’t download full-size files. A tap requests `GET /api/sessions/{session_id}/file?path=…` through `queueApi.file`. The backend checks the session cookie when authentication is enabled and confines the resolved path to that session’s project with `read_file_payload`.

`MobileUI.previewFile` pushes a `FileViewer` above the conversation. The active tab can belong to another project, so socket updates and diff requests stay with the menu viewer. Both viewers reuse the desktop binary and sandboxed HTML renderers. The HTML frame uses a blob URL, which leaves relative assets unresolved. See [[../../user/mobile-guide#Files in replies]].

**Tool calls in a conversation** (`QuickDrawScreen.renderTool`). Each call is one mono row: a mark for how it went (✓, ✗, or ● breathing while it runs), the tool (`$` for a shell command from either agent), its title, an edit's `+n −n`, and what it was for under it. A tap opens its full command, diff (lines marked added, removed, unchanged, hunk) or output, scrolling inside a box of fixed height; open rows are remembered by session and place in the conversation, so they stay open as it refreshes. A todo list shows its items without a tap. A run of calls sits close under the words that led to them, the user's prompts are tinted so turns can be found, and an agent's notes while it works (`phase: "commentary"`) read smaller and quieter than its answers. Gary, 7 December 2026, on the first conversation view: "missing a lot of things we can see in the terminal".

The queue is the phone's home: `MobileUI` opens it when the mobile layout starts, and with nothing waiting it lists the other sessions (working or quiet) to open, so it never ends in a blank page. The queue is where every session is reached from, so the sessions that wait on nothing are listed with a card in hand as well (`renderOthers`), above the waiting bars: the stack is sized to the bars that wait, or to one row of the others when none do (`fitStack`), and rests on its last row, so the rest are a scroll up away and a newly dealt card brings it back down (Gary, 20 Dec 2026: "the queue is the interface for managing all sessions now"). With no card in hand the list takes the whole screen (`quick-draw-stack-alone`); "nothing waiting" is said only when there is no session to list at all, since under a list the card's place took most of the screen to say it (Gary, 20 Dec 2026). A tap on the header of the card in hand folds it back into a bar among the others (`collapsed`), the reverse of the tap on a bar that opens it; the queue stays folded through refreshes until a bar is tapped, a reply is being typed, or the queue empties. The toolbar shows only what the screen on top can use (`TouchToolbar.setParts`, re-fitted from `ScreenManager.onChange`): over the queue the terminal keys are hidden, and the composer shows only when the card in hand takes a reply. A finished turn's card shows the agent's closing message and takes a typed reply: the composer's placeholder names the session ("reply to padarax…"), and `MobileUI.sendComposed` sends the text as `reply-session` to the backend, which types it into that session, so no tab on it is needed ([[remote-sessions#Replying without a tab]]). Permission and question cards take no typed text, because letters are a dialog's shortcuts ("y" approves in Codex). The queue capture-phase keyboard handler ignores editable fields, leaving Enter and editing keys to the composer rather than selecting a queue row. After the backend confirms the reply, the next card is dealt without navigating to the session, but not while the composer is in use.

**Where composed text goes (`mobile/composer-route.ts`).** One box serves the card in hand, a session's conversation and the terminal, and what it is aimed at changes under it. Two replies went to the wrong session that way (Gary, 18 December 2026; the backend log showed a reply to one session and, twenty seconds later, the follow-up typed into the next card's session). Three rules now hold:

- **The screen on top decides.** `MobileUI.sendComposed` reads the target from `screenManager.current()` (`topCards`, `composerTarget`), not from `activeQueue`, a record of the last card screen opened that the many navigation paths keep in step by hand.
- **The card stays while the composer is in use.** `composerInUse` is text in the box, or the keyboard up on the box: a follow-up is typed with the box still empty, and the next card dealt in that moment took it. `QuickDrawScreen.setComposing` holds the card; it is dealt when the keyboard is put away. The keyboard's state is used and not the field's focus, because Android hides the keyboard without taking focus. A card screen that comes to the front is told the state then (`fitToolbar`), where before only the screen showing when typing began heard of it.
- **Text is sent where it was written.** `ComposerRoute` notes the target when the box starts holding text. If another session is showing when it is sent (back a screen, another tab in front), nothing is sent: the text goes back in the box and the bar says who it was written for. It then counts as written for what is showing, so sending again is the user's choice.

The bar names the target on a line above the box (`TouchToolbar.setNote`, "to <session>"). The placeholder said it already, but only while the box was empty.

**Font size:** one per-device setting (`terminal/font-size.ts`, localStorage) that every `Terminal` follows; pinch on the tab content (`ui/mobile/pinch-zoom.ts`) or the `A-`/`A+` keys change it, and the viewer reads at the same size through `--mobile-code-font-size`.

**Back navigation:** every screen supports swipe-right-from-edge and the `h` / `Backspace` / `Escape` keys.

## Keyboard Input Handling

The keyboard system routes input based on context: prefix mode for global commands, pane handlers for focused component actions.

### KeybindingManager (`keybindings.ts`)

Central keyboard input router. Uses capture phase to intercept before xterm.js.

**Responsibilities:**

- Detect prefix key (`Ctrl+a`) and activate prefix mode
- Route post-prefix keys to global commands
- Delegate non-prefix keys to focused pane's handler
- Respect input elements (skip when typing in forms)

**Prefix Mode State:**

```
┌──────────────┐  Ctrl+a   ┌──────────────┐
│    NORMAL    │ ────────► │    PREFIX    │
│              │           │  (2s timeout) │
└──────────────┘           └──────┬───────┘
       ▲                          │
       │        any key           │
       └──────────────────────────┘
```

**PaneKeyHandler Interface:**

Components that handle keyboard input implement this interface:

```typescript
interface PaneKeyHandler {
  handleKeydown(e: KeyboardEvent): boolean;
}
```

Returns `true` if the key was handled (prevents propagation).

**Key Routing Logic:**

1. Prefix key (`Ctrl+a`) → activate prefix mode, consume event
2. Prefix active + any key → route to global command, consume event
3. Input element focused → let event through
4. Terminal focused → let event through (terminal handles it)
5. Other pane focused → delegate to pane's `handleKeydown()`

### File Tree State Machine

The file tree has three keyboard modes for search and navigation.

**States:**

| State | Description |
|-------|-------------|
| `off` | Normal tree navigation, vim keys active |
| `typing` | Search input focused, typing filters tree |
| `navigating` | Search visible but unfocused, vim keys navigate filtered results |

**State Transitions:**

```
┌─────────────────┐
│       OFF       │  (normal tree view)
│  vim keys work  │
└────────┬────────┘
         │ press /
         ▼
┌─────────────────┐
│     TYPING      │  (search input focused)
│  type to filter │
└────────┬────────┘
         │ press Enter
         ▼
┌─────────────────┐
│   NAVIGATING    │  (search visible, vim keys work)
│ filtered results│
└─────────────────┘
```

**Transitions:**

| From | Event | To | Action |
|------|-------|----|--------|
| OFF | `/` | TYPING | Show search input, focus it |
| TYPING | `Enter` | NAVIGATING | Select first result, blur input |
| TYPING | `Escape` | OFF | Clear search, hide input |
| NAVIGATING | `/` | TYPING | Refocus input for refinement |
| NAVIGATING | `Escape` | OFF | Clear search, hide input |
| NAVIGATING | `j`/`k` | NAVIGATING | Move selection in filtered list |

**Implementation Notes:**

- State tracked via `searchMode` and `searchInputFocused` properties
- `render()` recreates DOM each time; focus managed by state flags, not DOM queries
- `buildFlatList()` filters tree based on search query
- Pure state logic extracted to `file-tree-state.ts` for testability

### Vim Navigation Keys

Both FileTree and Viewer support vim-style navigation when focused.

**FileTree Keys:**

| Key | Action |
|-----|--------|
| `j` / `↓` | Move selection down |
| `k` / `↑` | Move selection up |
| `l` / `Enter` | Expand directory or open file |
| `h` | Collapse directory or go to parent |
| `gg` | Jump to top (two `g` presses within 500ms) |
| `G` | Jump to bottom |
| `/` | Enter search mode |

**Viewer Keys:**

| Key | Action |
|-----|--------|
| `j` / `↓` | Scroll down |
| `k` / `↑` | Scroll up |
| `gg` | Scroll to top |
| `G` | Scroll to bottom |

## WebSocket Communication

The `WebSocketClient` class manages server communication with automatic reconnection.

**Dev Testing — `injectEvent(type, data)`:**

A `DEV`-only method on `WebSocketClient` that fires a synthetic inbound event as if the server sent it. Lets you drive the UI from the console or a `?demo=<scenario>` URL parameter without a real server connection.

```typescript
// In browser console (dev builds only):
ws.injectEvent("connected", { type: "connected", workingDir: "/", resumed: false });
ws.injectEvent("dashboard-data", { sources: { ... } });
```

Bridged lifecycle events (`connected`, `disconnected`, `auth-failed`, etc.) are routed through `fireBridged` automatically; all other events go through the normal `dispatch` registry. `fireBridged` is `protected` so subclasses can fire bridged events too.

**GraphComponent — bounds auto-derivation:**

`dashboard-data` payloads that include a `game_map` source may omit `bounds`. `GraphComponent` derives bounds from node `x/y` coordinates automatically when the server omits them, and null-coalesces missing `x/y/z` fields to `0`. Server-provided bounds take precedence when present.

**Client Messages:**

| Type | Purpose |
|------|---------|
| `set-project` | Set working directory for this connection |
| `input` | Send terminal keystrokes |
| `resize` | Send terminal dimensions |
| `get-tree` | Request file tree |
| `get-file` | Request file content |
| `save-session` | Persist session state |

**Server Messages:**

| Type | Purpose |
|------|---------|
| `connected` | Confirms connection, provides working directory and session |
| `session-restored` | Sent when reconnecting to existing PTY, includes scrollback |
| `output` | Terminal output data |
| `file-tree` | Directory structure |
| `file-content` | Requested file content |
| `file-changes` | File system changes, batched per watcher burst |
| `error` | Error with code and message |

**Reconnection:**

- Exponential backoff starting at base delay
- Maximum attempts before giving up
- Configuration via `config.ts`
- `output` and `session-restored` frames carry `seq`; the client tracks the last one per terminal and sends `lastSeq` in `set-project`, so the server replays only what was missed (see [[remote-sessions#Reconnect: delta or cold]])
- Liveness probe on page foreground and `online`: a `ping` without a `pong` within three seconds, or a pending backoff wait, triggers `reconnectNow()`

## Session Persistence

### Terminal Session Persistence

PTY sessions persist across browser refreshes and reconnections. When a WebSocket disconnects, the backend keeps the PTY process alive and captures output to a scrollback buffer.

**How it works:**

1. Each tab has a unique session ID (UUID) stored in localStorage. A tab can also be opened onto a session that already runs on the backend (`TabManager.adoptSession`), in which case the session id is the tab id.
2. On reconnect, the frontend sends this ID with `SET_PROJECT`, plus `lastSeq` for each terminal it was watching.
3. If the backend's replay buffer still covers the gap, it replays only the missed chunks as `output`. Otherwise it sends the accumulated scrollback as `session-restored`.
4. On `session-restored` the frontend resets the terminal and replays the scrollback.

Several clients can be attached to one session at once; output fans out to all of them. See [[remote-sessions]].

A PTY does not survive the backend stopping. A tab reopened after that gets a new shell, and the backend relaunches the agent on the conversation it had; see [[session-resume]].

**Scrollback Sanitization:**

Before replaying scrollback, the backend filters terminal query sequences that would cause xterm.js to send responses back to the PTY. These sequences would otherwise appear as typed input.

Filtered sequences include:

| Sequence | Name | Description |
|----------|------|-------------|
| `ESC c` | RIS | Reset to Initial State |
| `CSI c` | DA1 | Primary Device Attributes |
| `CSI > c` | DA2 | Secondary Device Attributes |
| `CSI n` | DSR | Device Status Report |
| `CSI ? n` | DECXCPR | Extended Cursor Position Report |

**Frontend Reset:**

Before writing scrollback, the terminal resets its state to avoid corruption from partial escape sequences:

```
SGR 0        - Reset text attributes
CSI ?1049l   - Exit alternate screen buffer
CSI r        - Reset scroll margins
CSI H CSI 2J - Cursor home + clear screen
```

This ensures clean replay regardless of what state the terminal was in when captured.

### UI Session Persistence

UI state is persisted per-project in `.cade/session.json`. This allows layout and file tree state to survive browser refreshes.

**Persisted State:**

| Property | Description |
|----------|-------------|
| `expandedPaths` | Array of expanded folder paths in file tree |
| `viewerPath` | Currently viewed file path |
| `layout` | Pane proportions (fileTree, terminal, viewer) |

**Session Schema:**

```json
{
  "version": 1,
  "expandedPaths": ["docs", "docs/technical"],
  "viewerPath": "docs/README.md",
  "layout": {
    "fileTree": 0.2,
    "terminal": 0.5,
    "viewer": 0.3
  }
}
```

**Lifecycle:**

1. On `connected`, server sends existing session (if any)
2. After `file-tree` loads, session state is restored
3. State changes trigger debounced save (500ms)
4. On `beforeunload`, session is saved immediately

What a single tab was showing (the dashboard view, the second terminal, the right pane's plans or dashboard mode) and the name its agent gave it are kept with the tab in `localStorage`, not in this file, because several tabs can be open on one project. See [[session-resume#What the tab was showing]].

**Storage Location:**

- File: `<project>/.cade/session.json`
- The `.CADE` directory is hidden from the file tree

## Desktop Loader and Live Interface Updates

How the desktop window gets its interface, and how a page learns that a newer one is installed. The backend's side, the exec that keeps sessions alive, is in [[../../architecture/components#In-place Upgrade]].

### Loader page (`shell.html`, `shell/loader.ts`)

The desktop window opens `shell.html` (the window `url` in `desktop/src-tauri/tauri.conf.json`), not the interface built into the app. `boot()` waits for the shell to supply the backend's address, fetches `/` from the backend and writes that page into its own document. The JS and CSS therefore belong to the backend that is running, and after an in-place upgrade a reload brings the new interface without restarting the app.

Design decisions:

- **The document stays on the shell's origin.** The backend's port is picked at each launch (`desktop/src-tauri/src/port.rs`), so its origin changes every start. Navigating there would leave `localStorage` (saved tabs, theme) empty each time.
- **Asset URLs are made absolute, with no `<base>` element.** `rewriteAssetUrls` points root-relative `src` and `href` in the fetched page at the backend. Chunks, CSS and worker scripts the app loads later are prefixed with `globalThis.__ASSET_ORIGIN__` by `experimental.renderBuiltUrl` in `frontend/vite.config.ts`. Only the loader sets that global, so every other page keeps its base-relative URLs. A `<base>` element would also redirect fragment links and SVG `url(#id)` references, which Mermaid markers use.
- **Local backends only.** `isLocalBackend` accepts `http://127.0.0.1` and `http://localhost`. With a remote backend the loader opens the built-in copy, because a remote page would run with the shell's native commands (SSH tunnels, opening URLs) in reach.
- **The built-in copy is the fallback.** `fetchLivePage` tries `FETCH_ATTEMPTS` times, `FETCH_RETRY_MS` apart, which covers a backend that is mid-exec or not listening yet. If every attempt fails, or the response is not the app page (a login redirect or an error page), the loader replaces itself with the built-in `index.html`.
- **The shell supplies its globals on every load.** `__BACKEND_URL__`, `__TAURI__` and `__HOME_DIR__` are evaluated into the page once the backend is up, and again in `on_page_load` (`desktop/src-tauri/src/main.rs`). `syncShellGlobals` in `config/config.ts` also mirrors them to `sessionStorage` and restores them when a page loads without them, and the loader reads that copy when the injected value is not there yet. A reloaded page with neither has no backend to connect to.

The loader is compiled into the `cade` binary, so it and the Rust shell are the parts that still need an app restart to change. A new interface that calls a Tauri command the running shell lacks will not find it until then. `loader.ts` imports nothing from the app for the same reason: it is the one piece of frontend that cannot be replaced live.

The loader's functions are unit tested in `shell/loader.test.ts`. This section was written from the code; it was not checked against a run in the installed desktop window.

### Noticing a newer interface

- A page served by the backend sends `reloadOnUpgrade` in `set-project` (`WebSocketClient.pageComesFromBackend`). That is a browser tab, or a desktop window whose loader fetched the page and set `__LIVE_FRONTEND__`. A desktop window on the built-in copy does not ask, because a reload would return the same page.
- The backend then puts `buildVersion` and `frontendVersion` on `connected`. `WebSocketClient.noteBuild` keeps the first value it sees, preferring `frontendVersion`. One page serves every tab, so the value is shared. A later `connected` on any tab with a different value means a newer interface is being served.
- The update is offered, not applied. A reload redraws every terminal, and the old interface keeps working against the upgraded backend, so the user picks the moment. The risk of running an old interface against a new backend is a message type the old interface does not know.
- `TabBar.setUpdateReady` shows an "update ready" marker. Clicking it calls `WebSocketClient.reloadForUpdate`, which leaves a note in `sessionStorage` so that the next page reopens the saved tabs without showing the start screen (`takeResumeAfterUpgrade`, read in `main.ts`).

### Where the marker sits

The marker is laid over the left end of the tab bar, above the file tree (`.tab-update-marker` in `styles/layout/tabs.css`), in the desktop window and a browser alike. That stretch is otherwise empty. At the end of the tab area it could not be seen in the desktop window: with the viewer closed the tabs reach the corner, and the window's own buttons are drawn on top of that corner.

A desktop window cannot be inspected from outside, so the page reports what it was told and what it drew. `build-notice` (the versions before and after) and `update-ready` (where the marker ended up, and the window size) are sent as `client-diagnostic` messages, which the backend writes to its log.

## Mobile Support

### Detection

Mobile mode triggers at viewport width <= `PHONE_LAYOUT_MAX_WIDTH` (768px) in a browser, never in the desktop app. Code asks `usesPhoneLayout()` (`platform/shell-kind.ts`), which `Layout`, `MobileUI` and `Splash` all use. The CSS keeps its `@media (max-width: 768px)` blocks, and a build step (`frontend/tooling/desktop-shell-css.ts`, registered in `vite.config.ts`) scopes their rules to `:root:not([data-shell="desktop"])` and repeats the `(min-width: 769px)` rules, which hide the phone-only parts, unconditionally for `:root[data-shell="desktop"]`. `markShell()` sets that mark first thing in `main.ts`.

The desktop app is excluded because its viewport can be narrow without being a phone: a small window, or its own page zoom (Ctrl+=, enabled in `tauri.conf.json`), which divides the CSS width. On 1 December 2026 a zoomed desktop window measured 411px and switched to the phone layout, which a reload could not undo because the zoom persists.

### Layout Switching

When crossing the breakpoint:

1. **Desktop to Mobile:**
   - Layout adds `mobile-layout` class
   - CSS hides FileTree, resize handles, Viewer, and tab bar
   - Terminal expands to full viewport with 48px reserved for touch toolbar
   - MD button, touch toolbar, and overflow menu become available
   - Uses `100dvh` (dynamic viewport height) to handle mobile browser chrome

2. **Mobile to Desktop:**
   - Layout removes `mobile-layout` class
   - Three-pane grid layout restored
   - Mobile UI elements hidden
   - Any open slide-out automatically closes

### Safe Area & Viewport

- `viewport-fit=cover` meta tag enables edge-to-edge rendering
- CSS uses `env(safe-area-inset-bottom)` for notched devices
- Touch toolbar and overflow menu respect safe area insets
- Virtual keyboard detection via `visualViewport` API repositions the toolbar

### Landing

The queue lives on an open tab, so a phone that opened on the start splash's menu made the user attach a session at random before it could see what was waiting. On a phone, startup (`showStartSplash({ land })` in `main.ts`) fetches the live sessions and lets `phoneLanding()` (`ui/mobile/landing.ts`) choose: the phone's saved tabs that are still alive, restored with `restoreSession(keep)`, else the session `drawQueue` deals first, else the most recently active one, adopted. Saved tabs whose session has ended are dropped rather than reopened, since reopening one starts a new shell in an old project. The menu shows only when nothing is alive. Only startup lands this way: closing the last tab still shows the menu.

A phone dismisses the loading splash when the session connects rather than on its first output, because the queue covers the terminal and an attached quiet session sends no output (the splash would sit for its 15 s timeout). `handleResumeSession` starts `MobileUI` itself: restored tabs arrive without the tab events that otherwise start it, which left a resumed phone, including one reloading after an upgrade, on a bare terminal.

### Multi-Device Sessions

Mobile and desktop clients connect to the same server session simultaneously; a phone lands on one of them (see Landing above) and finds the rest in the command menu, which lists every session on the backend under its workspace. The substrate (one reader per PTY, sequenced replay, the controller-owns-size policy, attention state, push) is described in [[remote-sessions]]. Each client still keeps its own viewer state.

### Dashboard on Mobile

The config-driven dashboard (`dashboard/dashboard-pane.ts`) is desktop-first: it renders into the right pane (hidden < 768px) and into a full-width `.dashboard-full-container` used by the desktop "dashboard view" toggle. `DashboardScreen` (`ui/mobile/dashboard-screen.ts`) makes it reachable on a phone as a screen on the stack.

**Borrow, don't fork.** `tabs/project-context.ts` already feeds every `dashboard-*` WebSocket event to *two* `DashboardPane` instances — the right-pane one and the always-synced full-width one (`dashboardFullPane`, rendered into `.dashboard-full-container`, `display:none` until the desktop toggle). Rather than create a third instance and a third WS feed, `DashboardScreen.onShow()` reparents the existing `.dashboard-full-container` into its screen body and `onHide()` returns it to its original parent with `display:none` restored. Consequence: dashboard state, scroll position, and the single WS subscription are preserved across open/close, and there is exactly one place dashboard data is wired.

`ProjectContext.getDashboardFullContainer()` exposes the element (null until a config loads); `MobileUI` reaches it through `MobileUICallbacks` set in `main.ts`. The `[dashboard]` command-menu entry only appears when `hasDashboard()` is true. Arrival of `dashboard-config` / `dashboard-data` while mobile flags the existing `[cmd]` indicator — consistent with the file-change pattern, chosen over auto-opening so the dashboard never interrupts the terminal.

**Responsive layout.** `styles/workspace/dashboard.css` is otherwise desktop-only; a single `@media (max-width: 768px)` block at the end of that file (kept co-located since the file is self-contained) collapses the masonry `grid-2col`/`grid-3col` layouts to one column, unsets `column-span` on full-width panels, stacks kanban lanes vertically (horizontal lanes are unusable on a phone), enlarges basket steppers to real touch targets, and gives tables momentum scroll.

**Touch interaction.** HTML5 drag-and-drop events do not fire on touch. `dashboard/components/kanban.ts` adds touch-drag (track finger travel; a short move falls through to the existing tap → move-menu, a longer one drags with `elementFromPoint` hit-testing) that *coexists* with the desktop HTML5 DnD path — the shared move logic is factored into `applyMove()`. Basket and entity-detail were already click-driven, so they work on touch unchanged; the responsive CSS only enlarges their hit areas.

**Boundary:** this covers the dashboard *container and layout*. Individual component internals live with each component in `dashboard/components/`. The interactive `world_detail` / `npc_detail` components are Padarax-owned (`frontend/src/padarax/`) and are not modified here — they inherit the responsive CSS and their existing click handlers.

## File Structure

```
frontend/
├── src/
│   ├── main.ts              # App entry point
│   ├── tabs/                # Tab system
│   │   ├── index.ts         # Public exports
│   │   ├── tab-manager.ts   # Tab state management
│   │   ├── tab-bar.ts       # Tab bar UI
│   │   ├── project-context.ts # Per-project container
│   │   └── types.ts         # Tab-related types
│   ├── layout.ts            # Layout management
│   ├── terminal.ts          # Terminal component
│   ├── terminal-manager.ts  # Terminal instance management
│   ├── file-tree.ts         # File tree component
│   ├── file-tree-state.ts   # Pure file tree state machine (testable)
│   ├── file-tree-state.test.ts # File tree state tests
│   ├── keybindings.ts       # Keyboard input routing
│   ├── user-config.ts       # User configuration loading
│   ├── markdown.ts          # Markdown viewer
│   ├── ui/
│   │   ├── mobile.ts        # Mobile UI orchestrator
│   │   ├── touch-toolbar.ts # Composer row + key strip
│   │   ├── attention-notify.ts # Browser notification when the page is hidden
│   │   ├── mobile/          # Screens (search, recent, explorer, viewer, menu), session strip, pinch
│   │   └── splash.ts        # Startup splash screen
│   ├── shell/loader.ts      # Desktop loader: fetches the interface from the local backend
│   ├── push.ts              # Service worker registration, push subscribe/unsubscribe
│   ├── websocket.ts         # WebSocket client
│   ├── types.ts             # TypeScript interfaces
│   ├── protocol.ts          # Message type constants
│   └── config.ts            # Configuration
├── styles/
│   └── main.css             # All styles including tabs and mobile
├── vitest.config.ts         # Test configuration
├── shell.html               # Page the desktop window opens (runs the loader)
└── index.html               # HTML template
```

## See Also

- [[remote-sessions|Remote Sessions]]
- [[../../architecture/components#In-place Upgrade|In-place Upgrade]]
- [[../README|Technical Documentation Index]]
- [[../../user/README|User Guide]]

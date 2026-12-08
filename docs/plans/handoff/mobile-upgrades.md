---
title: Mobile upgrades: keep cleaning up and optimising the phone experience
created: 2026-11-27
updated: 2026-12-07
status: in-flight
---

# Resume: keep cleaning up and optimising the mobile experience

Gary's direction (2 Dec): keep cleaning up and optimising the phone. The phone is for answering agents, so the queue is its home; the terminal view behind it is still the old crowded layout. He judges by using it: build, screenshot in the demo, show him, iterate. Do not offer mockups to choose from.

## Governing plans

- **What to build and why**: [[../organisation-and-cleanup-roadmap#5. Mobile experience]], including Gary's decisions of 27 Nov. This file holds only execution state.
- **Neighbouring plan, separate scope**: [[../remote-access-overhaul]] (device measurement, chat parity, QR sign-in). Only if Gary asks.
- **How it works today**: [[../../technical/core/frontend-architecture#MobileUI (`mobile.ts`)]] (queue, strip, toolbar, phone-layout detection), [[../../technical/core/remote-sessions]] (attention, recent messages, replying without a tab, Tailscale Serve), [[../../user/mobile-guide]].
- **Visual rules**: [[../../technical/design/visual-design-philosophy]]. Read it before styling: no cards with borders or stripes, accents on data not chrome, `[bracketed]` actions, MenuNav keys, actions anchored at the bottom in fixed-height rows.

## Where we are

All committed and pushed to `main`; installed through the socket and keyboard fixes below (3 Dec).

- **Queue as the phone's home** (`ui/mobile/quick-draw*.ts`): bars of waiting sessions at the top; the card in hand shows the recent conversation from the agent's transcript (paged, older on scroll up), then the ask, then answers and `[open]`/`[next]` at the bottom. Permission prompts, then questions, then finished turns. Strip count `[n]` opens it. Empty queue lists the other sessions.
- **Answers** for Claude Code and Codex dialogs on any session, tab or not (5 Dec, after Gary: "the mobile versions queue doesnt list options for permission asks"): the options used to be read off a tab open on the phone, and the phone usually has one, so most cards had none. The backend now renders each waiting agent's screen with pyte (`backend/terminal/screen.py`), sends it in the phone's `session-list`, and types answers itself via `answer-session`, re-checking the option first; a refused answer brings the card back "not answered". Rendering checked against real Claude Code 2.1.337 and Codex 0.174 captures; the parser still reads 2.1.337's permission dialog. See [[../../technical/core/remote-sessions#Answering a dialog without a tab]]. Keys checked in scratch sessions (27 and 30 Nov). **Replies** to finished turns from the composer, sent with `reply-session` to any session, no tab needed.
- **Backend**: attention kind via `PermissionRequest`; closing message from `last_assistant_message`; transcript location from every hook (`transcript_path`, Codex `thread_id`); `get-session-messages`; `reply-session`; `[phone] tailscale-serve` setting.
- **Phone lands on the queue** (2 Dec, after Gary: "I have to enter a session just to tap the top so i can get into the queue"): startup reopens the phone's still-running tabs or attaches the queue's first session instead of showing the ATTACH menu; the splash goes on connect. Also fixed: a resumed phone (including the reload after an upgrade) never started `MobileUI` and showed a bare terminal. See [[../../technical/core/frontend-architecture#Landing]].
- **Replies confirmed** (`b83ba5c2`, after Gary on 2 Dec: "messages sent via the queue dont seem to reach the session"): the backend answers every `reply-session` with `reply-result` and logs it (`Reply to session … : typed in` or the reason in `~/.cade/logs/cade.log`); the card stays "sending" until then, else "not sent" with the reason and the text back in the box. The old path dropped replies silently when the socket was reconnecting. Paste+Enter submits in real Claude Code and Codex (pty check, 2 Dec). Whether his failed replies were that drop or something else is not yet known: the log will say on the next one.
- **Every tab's socket, and no keyboard on the terminal** (3 Dec, after Gary found typing going into the session's own input line behind the keyboard): `MobileUI.listenTo` handles every tab's socket, so answers to requests sent on the active tab arrive; in the phone layout xterm's textarea is blurred and a tap on the terminal focuses the composer. Raw typing into the terminal is gone on the phone. Both checked in a browser with two tabs on a scratch backend. See [[../../technical/core/frontend-architecture#MobileUI (`mobile.ts`)]].
- **Reply stays in the queue** (`79c6aa10`, 3 Dec): the queue’s document-level navigation no longer captures editing keys or Enter from the composer. The regression selects Open, types into the real toolbar textarea and presses Enter; it sends to the card, does not open the session and advances the queue. 89 focused tests and typecheck passed. The normal install completed and the backend upgraded in place on 3 Dec at 08:09 UTC; phone interaction remains for Gary to try. Gary later reported (3 Dec) a queue reply that reached a different session, most likely this bug before the install. Two further guards followed: the card in hand is held until dealt with, so a more urgent arrival cannot swap the reply's target, and on the queue the composer never falls back to the active tab. See [[../../technical/core/frontend-architecture#MobileUI (`mobile.ts`)]].
- **The queue over HTTP** (7 Dec, after Gary: "the queue still doesnt seem to update ... sessions needing perms but its not showing in queue" and "the prompt box says the wrong session name"). The phone's eight sockets drop together every minute or two and stayed away up to 77 s; the queue showed what it had before the phone slept. Listing, answers and replies now go over HTTP (`ui/mobile/queue-api.ts`, `GET /api/sessions?screens=true`, `POST /api/sessions/{id}/reply|answer`), the list is fetched the moment the page is visible, and the header says "updating"/"offline" while it is old. Checked with a proxy silencing the phone's sockets against a scratch backend with fake agents. Also: a reply being typed, sending or refused holds its card (a session waking mid-reply sent the text to the next card), and refreshes that change nothing no longer rebuild the queue. Earlier, no answer reached the backend between the 5 Dec install and 7 Dec 18:50; since then they do. See [[../../technical/core/remote-sessions#Why the queue uses HTTP, not the sockets]].
- **Installed 7 Dec 21:36** (backend upgraded in place, 9 sessions resumed): waiting Codex sessions keep their names (`d6f758eb`); queue rows lead with the tab's glyph, then group and name (`e57fa962`); agent replies render as markdown via mertex.md, cleaned with DOMPurify (`16d4db8a`); [open] opens a session's conversation (`832f6484`); composer prompts go through the backend reply so Codex submits them (`796b8631`). Not yet seen by Gary on the phone.
- **Richer conversations** (`f8a1ae6c`, 7 Dec, after Gary: "the new sessions could be a bit nicer, more rich, missing a lot of things we can see in the terminal"): tool calls as rows with status, expandable output, diffs and command; todo checklists; Codex read from its structured `item_completed` events; prompts tinted, Codex commentary quieter; the header names the session. Checked in the demo and on real transcripts; installed by Gary 8 Dec 11:53, and a live Codex session's messages come back with tool detail. Not yet seen by Gary on the phone.
- **Sessions open as conversations, not terminals** (7 Dec, after Gary: "the sessions seem to spaz out a bit maybe we should move away from the terminal views on mobile"): [open] opens a session's conversation from its transcript (markdown, kept current, answers and prompts), [terminal] behind it; conversation pages moved to HTTP (`GET /api/sessions/{id}/messages`). Checked in the demo; not yet on the real app.
- **Desktop guard** (`2d01aca3`): the desktop app never takes the phone layout, whatever its zoom or size. Gary hit this on 1 Dec: app zoom (Ctrl+=) shrank the CSS width to 411px.
- **Phone reaches CADE** through a Cloudflare tunnel behind an Access login, origin Tailscale Serve. Hostnames stay out of this public repo; the private memory note on phone access has them.
- Seen working by Gary on his phone 1 Dec (login and queue). Not yet seen by him: history on cards, replies, the bars-at-top layout.

## Checkout and evidence

- `/home/gary/projects/cade`, branch `main`. The repository is public: no hostnames, tailnet names or session links in commits or docs.
- Untracked files from other sessions; never stage: `AGENTS.md`, `docs/plans/padarax-gm-crossrefs.md`.

## Next actions

1. **Gary tries the phone.** First: whether the queue is current when he picks the phone up ("updating" should clear within a second or two), and replies land where typed; `Answer to session` / `Reply to session` in `~/.cade/logs/cade.log` show what arrived. Then: answers on permission cards for sessions the phone has no tab on (needs the install; on a refusal, `Answer to session` in `~/.cade/logs/cade.log` says why). Also landing, reply confirmation, every-socket listening and the terminal keyboard guard are installed. Ask whether he misses raw typing into the terminal (vim, a plain shell); if so, add an explicit toggle rather than restoring tap-to-type. On his next reply, read `Reply to session` in `~/.cade/logs/cade.log` to see whether it was typed in. Watch for: opening straight onto the queue, history on question and finished cards, replying from a finished card, the bars at the top. Act on what he reports first. `[confirm]`
2. **The terminal view is still crowded** (Gary, 1 Dec: "crowded and obtuse"): the session strip carries name, agent, dots, queue count and PR mark; the key strip has a dozen keys; the lime `send` button is loud. Declutter it in the same spirit as the queue, check in the demo, show him. `[safe]`
3. **Finished turns never leave the queue** unless someone types into the session. Give a finished card a way to be marked seen without replying, and decide with Gary whether a seen turn leaves the queue or only the count. `[confirm]`
4. **Answer gaps**: multi-select and multi-question dialogs get no buttons; Claude Code sessions started before 28 Nov lack the `PermissionRequest` hook until restarted, so their questions show no options. `[safe]`
5. **Agent field is the launch default**: with `auto-start-claude = false` Gary starts agents by hand, so a Codex session can be listed as `claude-code` (seen 30 Nov). Harmless for answers now; wrong anywhere the agent matters. `[safe]`
6. **The session strip still leads to terminals**: [open] now opens a session's conversation (7 Dec), but the strip's arrows and name, and the command menu's sessions, still switch terminal tabs. Gary chose the conversation as the phone's view, so these should open conversations too, keeping the terminal behind [terminal]. `[safe]`
7. **After each shipped item**: docs in `docs/technical/` and `docs/user/mobile-guide.md` in the same change, commit and push, shrink the roadmap's phase 5. Install when Gary is waiting to try something; it reloads every window. `[safe]`

## Verifying without a phone

- Demo: Vite dev server (`npm --prefix frontend run dev -- --port <free> --strictPort`; 5175 may belong to another session) and `?demo=mobile-remote`, scout-browse headless at 411x764 (Gary's Pixel). The demo answers `get-session-messages` with sample conversations and adds a session 12 s in to show the "new" mark. Menu and queue rows have no snapshot refs; drive them with j/k and Enter.
- Against a real backend: a throwaway one with its own home, `HOME=<scratch>/home .venv/bin/python -m backend.main serve --port <free> --host 127.0.0.1 --no-browser`, then open `/?project=<path>` to skip the picker. Never attach a test client to Gary's live sessions.
- Agent behaviour (keys, hook payloads, transcript formats): drive a scratch `claude` or `codex` through a pty with pyte in a scratch folder, project-only logging hooks, `--permission-mode default` (Gary's default is auto mode, and `echo` is allow-listed). Codex with `-s read-only -a on-request`.
- Phone-only symptoms on the desktop: a window that measures 768px or less (zoom included) used to switch layouts; the guard above ended that. A client reports its window size in `update-ready` diagnostics in `~/.cade/logs/cade.log`.

## Build and test

```bash
cd /home/gary/projects/cade && .venv/bin/python -m pytest backend/tests -q -p no:cacheprovider
cd /home/gary/projects/cade/frontend && npx tsc --noEmit -p . && npx vitest run
```

Green on 7 Dec: 1,059 frontend, 1,631 backend. Two backend tests have each failed once in a full run and pass alone: `test_session_scope.py::TestFallback::test_runs_as_a_plain_child_without_systemd` and `test_file_tools.py::TestReadFiles::test_offset_and_limit_apply_per_file`.

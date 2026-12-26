---
title: Mobile Guide
created: 2026-02-02
updated: 2026-12-26
status: active
tags: [user, mobile, guide]
---

# Mobile Guide

In a browser on a screen 768px wide or narrower, CADE switches to a phone layout (the desktop app never does, however small or zoomed its window): the terminal fills the screen, a session strip sits above it and an input bar below. You can drive any session running on the backend, including ones you started on the desktop.

## Interface Overview

| Element | Position | Purpose |
|---------|----------|---------|
| Session strip | Top | Current session and agent; ‹ › or swipe to switch; dots show other tabs' state; the queue count and the session's pull request at the right |
| Terminal | Middle | The agent or shell session |
| Composer | Above the key strip | Type a prompt, tap **send** |
| Key strip | Bottom | Keys that are awkward on a phone keyboard |

## Getting the phone connected

The phone opens the same CADE as the desktop, in a browser, over [Tailscale](https://tailscale.com): there is nothing to install on it beyond Tailscale itself.

1. Turn on `tailscale-serve` under `[phone]` in `~/.config/cade/behavior.toml` (see [[configuration#Phone Access]]). From then on CADE points Tailscale Serve at itself every time it starts.
2. On the phone, with Tailscale connected, open `https://<this machine>.<tailnet>.ts.net/`. The first visit after Serve is set up can take about 25 seconds while the certificate is issued.
3. Add the page to the home screen, then turn on **[cmd] → [notify]** for push notifications (iOS only delivers them to an installed page).

## Attaching to a session

Your tabs live in the browser, but sessions live on the backend. The phone does not ask which one to open: it reopens the tabs it had last time that are still running, or, with none, attaches the session the queue would show first (else the most recently active one), and opens the queue on top. The start screen, with its **[ATTACH name · agent]** entries, appears only when nothing is running. Every running session is in the **[cmd]** menu under its workspace, whether or not the phone has opened it before; tapping one opens its conversation. Entering a session always shows its conversation: from the queue's **[open]**, the arrows on the top strip, the menu, or by going back from the queue. The raw terminal is behind **[terminal]**.

Several devices can be attached at once. Everyone sees the same output. The device that last typed owns the terminal's size; the others shrink their text so the whole line fits.

## Typing

**Composer.** Type in the field above the key strip and press Enter or **send**. The text is pasted into the terminal as one block and submitted, so multi-line prompts work. ↑ and ↓ in an empty composer recall earlier prompts.

**Tapping the terminal** opens the composer; the keyboard never types straight into the terminal on a phone. Typed there, text went into the agent's own input line behind the keyboard, and Android keyboards repeated whole words into it. For single keys, tap **[keys]** beside **[cmd]** to open the key strip; it stays shut otherwise so a stray tap cannot press one.

**Key strip** (scrolls sideways):

| Key | Sends |
|-----|-------|
| esc, tab, ^c, ^d | The corresponding key |
| ↑ ↓ | Arrow keys (menus, history) |
| ⏎ | Enter |
| y, n | `y` or `n` followed by Enter, for yes/no prompts |
| A- A+ | Smaller or larger text |
| ⟳ | Ask the agent's screen to redraw |

A line above the box says which session your text will go to. On the queue, the card you are replying to stays while the keyboard is up, so a follow-up goes to the same session; put the keyboard away to get the next card. If you move to another session with text still in the box, the first send is held and the bar says who it was written for; send again to send it where you are now.

Opening the keyboard no longer shrinks the terminal; it scrolls instead, so the prompt line stays in view.

## Text size

Pinch the terminal with two fingers, or use **A-** / **A+**. The size is remembered on this device and applies to every tab and to the file viewer.

## Session strip dots

| Dot | Meaning |
|-----|---------|
| Green | The tab you are looking at |
| Blue | Output arrived in that tab while you were elsewhere |
| Orange, pulsing | The agent there is waiting for you: a permission prompt or a question |
| Cyan | The agent there finished its turn |

The same markers appear next to each tab in the **[cmd]** menu.

## The queue

The count in brackets on the session strip, for example **[3]**, is how many sessions want you, in any workspace: orange while one is blocked, cyan when only finished turns are waiting. Tap it to open the queue, and again to close it. **[cmd] → [queue]** opens it too.

The phone opens on the queue. When nothing is waiting, it lists your other sessions (working or quiet); tap one to open it. While a card is open, your other sessions are still there: scroll up in the lines above the card to find them. Tap the top line of the open card (its name) to fold it away and see every session as a list; tap any line to open that one.

The queue shows the sessions waiting on you as bars across the top, each led by the same mark its tab shows (orange **!** waiting on you, cyan **✓** finished its turn), then its group and name, with how long it has waited at the right. The one to deal with fills the rest of the screen: the recent conversation (your prompts marked `›`, the agent's replies, and a short line for each command it ran), then what it is asking, then its answers and **[open]** / **[next]** at the bottom. Scroll up for earlier messages. Tap a bar to bring that session to the front. A session that starts waiting while the queue is open joins the stack marked **new**; the card in your hand stays put until you answer it, reply, skip it with **[next]**, or it stops waiting, so a reply you are typing never ends up on a different card. The order is: agents waiting for permission first, then agents with a question, then agents that have finished their turn, and within each the one that has waited longest. The menu entry says how many are waiting, for example "2 blocked · 1 finished". When you pick up the phone the queue fetches straight away; until the fresh list arrives a small line at the top says **updating** (or **offline** if CADE cannot be reached), so you know what you see may be old.

A card shows the same mark, the session and its group, and how long it has waited, and what it wants (the command, or the question). The controls sit at the bottom of the screen and stay in the same place from one card to the next.

For a Claude Code or Codex session, whether or not this phone has it open, the prompt's own choices are listed above the bottom row with their numbers, worded as the prompt words them: **Yes** in green, **No** in red, and anything that allows more than this one request ("don't ask again", "switch to auto mode", "accept edits") in orange. For Codex, the card shows the command it wants to run. A question's answers are listed the same way, uncoloured. Tapping one answers the prompt and deals the next card. A newly dealt card ignores taps on its answers for half a second, so a double tap cannot answer two prompts. Answering this way does not change the size of the terminal on your desktop. If the prompt changed before your answer reached it, or the answer did not get there, the card comes back marked **not answered** with the reason, and you can answer again. A question that needs typing, or lets you pick several answers, has no answers listed: use **[open]**. A card for any other session shows the bottom of its screen and offers **[open]**.

The agent's replies on a card are shown formatted, with their tables, lists and code, the way it wrote them. A card for a finished turn shows what the agent said last. Type your reply in the box at the bottom, which says who it goes to ("reply to padarax…"), and send (or press Enter in the reply box): it goes straight into that session, even one you have never opened on the phone. The card says **sending** until CADE confirms the reply was typed in, then the queue stays open and deals the next card. If it could not be delivered (the phone was offline, or the session has ended), the card stays, says **not sent** and why, and your text is back in the box to send again. Permission and question cards are answered with their buttons instead, and the box is hidden for them. A question Codex asks is the exception: Codex often asks and carries on working, so its card repeats the question, lists its choices as buttons, and keeps the reply box for an answer in your own words. Several questions come one at a time. If you reconnect after a long run, the waiting question and its choices appear without scrolling back. While you are typing a reply, the card stays put, even if that session starts working again on its own (it is then marked **working now**): your reply goes to the session you started writing to.

Tap **[open]** to open the session as its conversation, or **[next]** to skip to the next card. A skipped card goes to the top of the stack; when nothing else is left, **[show n skipped]** brings them back. Outside the reply box, j/k move, l, space or Enter choose, and h goes back; nothing is selected on a new card, so Enter never answers a prompt by itself. A prompt answered somewhere else, on the desktop for example, leaves the queue within a few seconds.

### A session's conversation

**[open]** on a card, or a session in the list when nothing is waiting, opens that session as its conversation rather than its terminal: everything it has said and done, formatted, scrolling back as far as you like, and kept up to date while it works ("working…" at the end). If it stops on a question or a permission prompt, its answers appear at the bottom, as on a card. Type in the box to send it a prompt: whenever no prompt is up, even while it is working (the agent takes it next). Every command it ran and file it changed is a row with ✓ or ✗ (● while it is still running): tap one to see its output, its diff or the full command. Its todo list shows as a checklist. **[queue]** goes back to the queue. **[terminal]** opens the raw terminal, for anything the conversation does not show, such as a plain shell; **[convo]** beside **[cmd]** takes you back to the conversation. Entering a session any way, from the queue, the menu or the strip's arrows, opens its conversation, and the menu opened over a conversation closes back onto it. **[end]** ends the session: tap it once and it asks **[end it?]**, tap again within a few seconds to end it. The agent stops, the session is gone from every device, and its tab closes on your desktop too. If it could not be ended, a line at the top says why.

### Files in replies

Tap a file link or an image label in an agent’s reply to open it above the queue or conversation. Tap **[back]** to return. CADE looks in that session’s project, even if another project is open in the terminal. Chat can only open files inside the project while CADE still lists the session in its registry. Links in a Markdown preview open relative to that file.

Images and PDFs open in the viewer. HTML runs in a sandbox, so self-contained pages work best. Relative assets such as a neighbouring stylesheet won’t load. Web links open in a separate tab.

### Starting a session

**[new]** in the menu, under sessions, lists your projects, most recently worked on first. Pick one and the session starts there with its agent, and opens as its conversation; type in the box to give it its first prompt. With more than one agent installed, **[agent]** at the top switches which one it runs; the choice is remembered, on the desktop's new-tab picker too.

The queue covers the sessions on the backend this tab is connected to.

## Pull requests

When the session's work has a pull request, the strip shows its number and a mark at the right, coloured by how it stands. Tap it to open the pull request on GitHub.

| Mark | Meaning |
|------|---------|
| ≠ (red) | Conflicts with its base branch |
| ✗ (red) | Checks failing |
| ✎ (yellow) | Changes requested |
| … (blue) | Checks running |
| ✓ (green) | Approved |
| no mark, green | Checks passing |
| `merged` / `closed` | Merged or closed |

The **[cmd]** menu says the same in words beside each session, for example "needs you · #412 ✗ checks failing". The pull request is the one for the session's handoff when CADE knows it, otherwise the one for the branch its folder is on, the same one the line above a desktop terminal names.

## Files

From **[cmd]**:

- **[search]** finds a file by typing a few letters of its name.
- **[recent]** lists files changed on disk this session, newest first.
- **[files]** browses the tree.
- **[viewer]** reopens the last file.

For text files opened from the menu, tap **diff** (or press `d`) to see the file's changes against the last commit. New files show as all additions.

## Notifications

To be told when an agent needs you while CADE is closed:

1. Add CADE to your home screen (Share → Add to Home Screen on iOS; Install app on Android).
2. Open it from the home screen, tap **[cmd]**, then **[notify]**, and allow notifications.

While CADE is open in a background tab, the browser shows a notification without any setup.

## Staying Connected

- Switching apps briefly preserves the connection. On return CADE checks the connection and reconnects at once if it dropped, replaying only what you missed.
- **Reconnect** in the **[cmd]** menu forces a fresh connection.
- Your terminal session persists on the backend even if the page is closed.

## See Also

- [[README|User Guide]]
- [[../technical/core/remote-sessions|Remote Sessions]]
- [[../technical/core/frontend-architecture#Mobile Support|Mobile Architecture]]
- [[../future/remote-deployment|Remote Deployment]]

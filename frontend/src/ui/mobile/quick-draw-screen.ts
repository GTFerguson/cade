/**
 * The quick-draw screen: the sessions that want the user, dealt one card at
 * a time in `drawQueue` order.
 *
 * A card names the session and its workspace, says what kind of wait it is,
 * and, for a waiting agent, reads the agent's screen as the backend renders
 * it, so no tab on the session is needed. When that screen shows a dialog
 * `promptOptions` can read, and the agent is one whose keys have been
 * checked, the card offers the dialog's own options as buttons; otherwise
 * it quotes the bottom of the screen, where the prompt is drawn. "go to it"
 * opens the session; "next" puts the card aside for this showing of the
 * screen. The screen redraws whenever the sessions change, so a prompt
 * answered elsewhere drops out of the queue without anyone acting on its
 * card.
 */

import { MenuNav, escapeHtml } from "@core/ui/menu-nav";
import { renderMarkdown } from "./message-markdown";
import { STATUS_DISPLAY } from "../../tabs/tab-bar";
import type { AttentionKind, AttentionState } from "../../types";
import type { MobileScreen } from "./screen-manager";
import { setupSwipeBack } from "./swipe-back";
import { relativeTime } from "./recent-files";
import {
  answerText,
  answerTone,
  cardKind,
  drawQueue,
  promptCommand,
  promptOptions,
  screenTail,
  type CardKind,
  type PromptOption,
} from "./quick-draw";

export interface QueueCardSession {
  id: string;
  name: string;
  group?: string | null;
  groupColour?: string;
  attention?: AttentionState;
  attentionKind?: AttentionKind;
  attentionAt?: number;
  message?: string | null;
  /** The agent adapter running in the session, e.g. "claude-code". */
  agent?: string;
  /** The agent's screen as rows of text, from the backend; null when none came. */
  screen?: string[] | null;
}

/**
 * Agents whose dialogs have been seen to take a bare digit as pick and
 * confirm: Claude Code 2.1 (27 Nov 2026) and Codex 0.172 (30 Nov 2026), each
 * in a scratch session. Another agent's card offers no answers until its
 * keys have been checked the same way.
 */
export const ANSWERABLE_AGENTS = new Set(["claude-code", "codex"]);

export interface QuickDrawCallbacks {
  getSessions: () => QueueCardSession[];
  onFile?: (sessionId: string, path: string) => void;
  onGoTo: (id: string) => void;
  /**
   * Pick a dialog option in the session's agent by its key; `label` is the
   * option as the card showed it, so the pick is refused if the dialog has
   * changed. A refusal comes back through `answerFailed`.
   */
  onAnswer: (id: string, key: string, label: string) => void;
  onBack: () => void;
  /** Open the session's raw terminal: the escape hatch from the conversation view. */
  onTerminal?: (id: string) => void;
  /** End the session, wherever it is open; offered on a session opened on its own. */
  onEnd?: (id: string) => void;
  /** Ask for fresh sessions; called on a timer while the screen shows. */
  requestRefresh: () => void;
  /** The card in hand changed: the session a typed reply would go to, or null. */
  onReplyTarget?: (target: { id: string; name: string } | null) => void;
  /**
   * Ask for a page of a session's recent messages; the reply comes to
   * `setMessages`, a failure to `messagesFailed`. False when the request
   * could not be sent.
   */
  requestMessages?: (id: string, token: symbol, before?: number) => boolean;
  /** Send `text` to the session's agent as a prompt: an answer picked for a question it asked. */
  onReply?: (id: string, text: string, question?: Question) => void;
}

/** How long [end] waits for the tap that confirms it. */
export const END_CONFIRM_MS = 4_000;

/** Why the sessions on show may be out of date. */
export type QueueStatus = "updating" | "offline";

/** A tool call's detail, as the backend reads it from the transcript (backend/terminal/transcript.py). */
export interface ToolDetail {
  name: string;
  title: string;
  detail: string | null;
  command: string | null;
  status: "ok" | "error" | "running";
  output: string | null;
  diff: string | null;
  todos: { text: string; status: string }[] | null;
}

/** One message from an agent's transcript, as the backend sends it. */
export interface HistoryMessage {
  role: "user" | "assistant" | "tool";
  text: string;
  tool?: ToolDetail;
  /** Codex's "commentary" marks a note made while it works, not an answer. */
  phase?: string;
  /** Questions Codex asked in this message. */
  questions?: Question[];
  /** The titles of the questions this user message answers, given in Codex's answerer. */
  answers?: string[];
}

/** A question an agent asked in the conversation, with the choices it offered. */
export interface Question {
  title: string;
  options: string[];
}

/** What a terminal draws under a dialog that takes keys rather than text. */
const DIALOG_FOOTER = /esc to cancel|enter to confirm/i;

/**
 * What Codex draws while questions it asked wait in its queue: the hint
 * under their count while it carries on working, and the footer of its
 * answerer once that is open. The backend reads the same two lines to send
 * a reply through the answerer (backend/terminal/reply.py); Codex 0.179,
 * 19 Dec 2026.
 */
const QUESTIONS_QUEUED = /shift\+← to answer/;
const ANSWERER_FOOTER = /enter submit\s+\^\] skip/;
/** "? 2 questions" in the queue, and "1 of 2" in the answerer. */
const QUEUED_COUNT = /\?\s+(\d+)\s+questions?\b/;
const ANSWERER_PLACE = /^\s*(\d+) of (\d+)\s*$/;

/**
 * The questions Codex has queued, first to be answered first, or null when
 * its screen shows no queue. Codex asks and carries on working, so the
 * questions are somewhere back in the conversation, not at its end: they
 * are the last ones asked that no answer names, as many as the screen
 * counts. A reply answers the first of them.
 */
export function queuedQuestions(
  messages: HistoryMessage[], screen: string[] | null, confirmed?: Question[],
): Question[] | null {
  if (screen?.some((line) => DIALOG_FOOTER.test(line))) return null;
  if (!screen) return confirmed?.length ? confirmed : null;
  const answering = screen.some((line) => ANSWERER_FOOTER.test(line));
  if (!answering && !screen.some((line) => QUESTIONS_QUEUED.test(line))) return null;
  // An answerer that shows no place is on the only question.
  let waiting = 1;
  for (const line of screen) {
    const place = answering ? ANSWERER_PLACE.exec(line) : null;
    const count = answering ? null : QUEUED_COUNT.exec(line);
    if (place) waiting = Number(place[2]) - Number(place[1]) + 1;
    else if (count) waiting = Number(count[1]);
  }

  // Listings and messages refresh independently. Either could be stale.
  // Never choose a different first question based on a conflicting count.
  if (confirmed) return confirmed.length && confirmed.length === waiting ? confirmed : null;

  const unanswered: Question[] = [];
  for (const m of messages) {
    for (const q of m.questions ?? []) unanswered.push(q);
    for (const title of m.answers ?? []) {
      const at = unanswered.findIndex((q) => q.title === title);
      if (at >= 0) unanswered.splice(at, 1);
    }
  }
  const queued = unanswered.slice(-waiting);
  return queued.length > 0 ? queued : null;
}

/**
 * The questions a card's conversation ends on, when they are the ones being
 * waited on: once Codex's turn has ended its queue is gone, and the next
 * prompt answers what it asked, typed or picked. Null while the screen
 * shows a dialog, whose keys typed text would press.
 */
export function openQuestions(messages: HistoryMessage[], screen: string[] | null): Question[] | null {
  const asked = messages[messages.length - 1]?.questions;
  if (!asked || asked.length === 0) return null;
  if (screen?.some((line) => DIALOG_FOOTER.test(line))) return null;
  return asked;
}

/** Agents by their adapter id, as a person would name them. */
const AGENT_NAMES: Record<string, string> = { "claude-code": "Claude Code", codex: "Codex" };

const TOOL_STATUS_GLYPH: Record<ToolDetail["status"], string> = { ok: "\u2713", error: "\u2717", running: "\u25cf" };
const TODO_GLYPH: Record<string, string> = { completed: "\u2611", in_progress: "\u25d0" };

/** "+3 −1": the lines an edit adds and removes. */
function diffCounts(diff: string): string {
  let add = 0;
  let del = 0;
  for (const line of diff.split("\n")) {
    if (line.startsWith("+")) add++;
    else if (line.startsWith("-")) del++;
  }
  return `+${add} \u2212${del}`;
}

/** A page of a session's messages, as the backend sends it. */
export interface MessagesPage {
  queuedQuestions?: Question[];
  sessionId: string;
  messages: HistoryMessage[];
  start: number;
  total: number;
}

/** What the card has of a session's conversation: for one wait on the queue, for good on a session. */
interface History {
  // The same session can start another wait before its previous fetch returns.
  token: symbol;
  confirmedAt?: number;
  awaitingQueue?: "waiting" | "refreshing";
  queuedQuestions?: Question[];
  key: string;
  start: number;
  messages: HistoryMessage[];
  loading: boolean;
  /** A request for the latest page is on its way, and when the last one went. */
  refreshing: boolean;
  earlierRequested?: boolean;
  fetchedAt: number;
}

function cardQuestions(history: History, screen: string[] | null) {
  if (history.awaitingQueue) return null;
  if (history.queuedQuestions?.length && (history.confirmedAt === undefined ||
      Date.now() - history.confirmedAt >= 2 * FOCUS_REFRESH_MS)) return null;
  const queued = queuedQuestions(history.messages, screen, history.queuedQuestions);
  // A stale queue must not fall through to choices on the last chat message.
  if (history.queuedQuestions?.length || queued) return queued && { questions: queued, queued: true };
  const open = openQuestions(history.messages, screen);
  return open && { questions: open, queued: false };
}

/** What a card shows: a kind of wait, or "open" for a session opened while it waits on nothing. */
type ShownKind = CardKind | "open";

/**
 * How often a session opened on its own asks for its latest messages, so
 * the conversation follows the agent as it works.
 */
export const FOCUS_REFRESH_MS = 3000;

/** How near the top of the history a scroll asks for the earlier page. */
const LOAD_EARLIER_PX = 40;

/**
 * How often the sessions are asked for while the queue shows. Attention
 * changes reach this device only for sessions it has open, so the rest are
 * found by asking.
 */
export const QUEUE_REFRESH_MS = 3000;

/**
 * How long a newly dealt card ignores answer taps. Answering deals the next
 * card under the finger, so a double tap would otherwise answer that one too.
 */
export const CARD_SETTLE_MS = 500;

/** How long a session that joins the queue while it shows is marked "new". */
export const ARRIVAL_MARK_MS = 5000;

/** A waiting time in the drawn rows; it ticks on every refresh, so redraws ignore it. */
const AGE_SPAN = /<span class="quick-draw-age">[^<]*<\/span>/g;

/** MenuNav's index when no row is selected: Enter then selects nothing. */
const NO_SELECTION = -1;

const KIND_SAYS: Record<CardKind, string> = {
  permission: "wants permission",
  question: "has a question",
  finished: "finished its turn",
};

/** The tab glyph and its label for what a card shows. */
function shownState(session: QueueCardSession, kind: ShownKind): { state: keyof typeof STATUS_DISPLAY; says: string } {
  if (kind === "open") {
    return session.attention === "working" ? { state: "working", says: "working" } : { state: "none", says: "quiet" };
  }
  return { state: kind === "finished" ? "idle" : "input", says: KIND_SAYS[kind] };
}

/** One row's first line: status glyph, group and name, then `right` (already escaped HTML). */
function whoLine(
  session: QueueCardSession,
  state: keyof typeof STATUS_DISPLAY,
  says: string,
  right: string,
): HTMLElement {
  const line = document.createElement("div");
  line.className = "quick-draw-who";
  line.innerHTML =
    `<span class="quick-draw-status" data-state="${state}" title="${escapeHtml(says)}" aria-label="${escapeHtml(says)}">` +
    `${STATUS_DISPLAY[state].glyph}</span>` +
    `<span class="quick-draw-name">` +
    (session.group
      ? `<span class="quick-draw-group" style="color: ${escapeHtml(session.groupColour ?? "inherit")}">${escapeHtml(session.group)}</span> `
      : "") +
    `${escapeHtml(session.name)}</span>` +
    `<span class="quick-draw-what">${right}</span>`;
  return line;
}

/** A card is put aside for one wait only: the same session waiting again comes back. */
const waitKey = (s: QueueCardSession) => `${s.id}@${s.attentionAt ?? 0}`;

/**
 * The queue as a stack of full-width cards: the card in hand at the bottom,
 * holding what the session wants, its answers and [open] / [next] in one
 * place under the thumb, and the waiting sessions stacked above it as their
 * headers, the next one nearest. Answering or skipping snaps the next one
 * down; a session joining the queue appears in the stack marked "new".
 * Rows share the command menu's option-list CSS, and j/k/l/h drive them as
 * taps do.
 */
export class QuickDrawScreen implements MobileScreen {
  readonly element: HTMLElement;
  private header: HTMLElement;
  private body: HTMLElement;
  private skipped = new Set<string>();
  /** Waits answered from this screen: never dealt again, so never answered twice. */
  private answered = new Set<string>();
  private optionEls: HTMLElement[] = [];
  private actions: (() => void)[] = [];
  private nav: MenuNav;
  /** The wait on show, so a redraw of the same card keeps the selection. */
  private shownKey: string | null = null;
  private dealtAt = 0;
  private replyTo: { id: string; name: string } | null = null;
  /** The composer holds text: the card in hand is being replied to and must not change. */
  private composing = false;
  /** The session on the card in hand as last drawn, for holding it once it stops waiting. */
  private hand: QueueCardSession | null = null;
  /** Whether what shows may be out of date, said in the header; null when it is current. */
  private status: QueueStatus | null = null;
  /** [end] was tapped once on this session; a second tap ends it. */
  private endArmed: string | null = null;
  private endTimer: ReturnType<typeof setTimeout> | null = null;
  private endRefused: string | null = null;
  /** The focused session has been listed by the backend at least once. */
  private focusSeen = false;
  /** What the body last showed, less the waiting times, to skip redraws that change nothing. */
  private shownSignature: string | null = null;
  /** A reply on its way to a session, or one that did not get there and why. */
  private replyState = new Map<string, { sending: true } | { sending: false; reason: string }>();
  /** Why an answer picked on a session's card did not go in, by session id. */
  private answerRefused = new Map<string, string>();
  /** Tool rows the user opened, by session and place in the conversation. */
  private openTools = new Set<string>();
  /** Each session's conversation as far as it has been loaded, by session id. */
  private history = new Map<string, History>();
  /** Where the card's history was scrolled to, so a redraw keeps the place. */
  private historyScroll: { key: string; fromBottom: number } | null = null;
  /** A waiting card the user tapped to bring to the front. */
  private front: string | null = null;
  /** The card in hand was folded back into its bar by a tap on its header; a tap on any bar opens one again. */
  private collapsed = false;
  /** When each wait was first seen here, so a session joining the queue is marked. */
  private firstSeen = new Map<string, number>();
  private cleanupSwipe: (() => void) | null = null;
  private boundKeyHandler: ((e: KeyboardEvent) => void) | null = null;
  private hidden = false;
  private refreshTimer: ReturnType<typeof setInterval> | null = null;

  /** The one session this screen shows, when it was opened on a session rather than as the queue. */
  private readonly focus: string | null;

  /**
   * As the queue, or with `focus`, as one session's conversation: its card
   * whatever it is doing, kept current, with [terminal] and [queue] under it.
   */
  constructor(
    private callbacks: QuickDrawCallbacks,
    options: { focus?: string } = {},
  ) {
    this.focus = options.focus ?? null;
    this.element = document.createElement("div");
    this.element.className = "mobile-screen mobile-quick-draw";

    this.header = document.createElement("div");
    this.header.className = "mobile-screen-header";
    this.element.appendChild(this.header);

    this.body = document.createElement("div");
    this.body.className = "mobile-screen-body";
    this.element.appendChild(this.body);

    // No statusline: the header already names the screen, and the card's
    // controls take the bottom of it.

    this.nav = new MenuNav({
      getOptions: () => this.optionEls,
      onSelect: (i) => this.actions[i]?.(),
      onBack: () => this.callbacks.onBack(),
      onCancel: () => this.callbacks.onBack(),
    });
  }

  render(): void {
    if (this.hidden) return;
    const scroller = this.body.querySelector<HTMLElement>(".quick-draw-scroll");
    if (scroller && this.shownKey) {
      this.historyScroll = { key: this.shownKey, fromBottom: scroller.scrollHeight - scroller.scrollTop };
    }
    if (this.focus !== null) {
      this.renderFocused(this.focus);
      return;
    }
    const live = new Set(drawQueue(this.callbacks.getSessions()).map((c) => waitKey(c.session)));
    // Forget cards whose wait is over, so the sets cannot grow.
    for (const key of this.skipped) if (!live.has(key)) this.skipped.delete(key);
    for (const key of this.answered) if (!live.has(key)) this.answered.delete(key);
    for (const key of this.firstSeen.keys()) if (!live.has(key)) this.firstSeen.delete(key);
    if (this.front && !live.has(this.front)) this.front = null;
    for (const id of this.answerRefused.keys()) {
      if (![...live].some((key) => key.startsWith(`${id}@`))) this.answerRefused.delete(id);
    }

    const queue = drawQueue(this.callbacks.getSessions()).filter((c) => !this.answered.has(waitKey(c.session)));
    const now = Date.now();
    // Sessions already waiting when the screen opened are not news.
    const opening = this.firstSeen.size === 0;
    for (const c of queue) {
      const k = waitKey(c.session);
      if (!this.firstSeen.has(k)) this.firstSeen.set(k, opening ? 0 : now);
    }

    const dealt = queue.filter((c) => !this.skipped.has(waitKey(c.session)));
    // The card in hand stays until it is dealt with or stops waiting: a more
    // urgent session arriving joins the bars instead of swapping the card
    // under a reply being typed to it. A bar the user tapped comes first.
    const fronted = dealt.findIndex((c) => waitKey(c.session) === this.front);
    const held = fronted >= 0 ? fronted : dealt.findIndex((c) => waitKey(c.session) === this.shownKey);
    if (held > 0) dealt.unshift(...dealt.splice(held, 1));
    const skipped = queue.filter((c) => this.skipped.has(waitKey(c.session)));

    // A reply being typed, sent or refused keeps its card, whatever the queue
    // does meanwhile: the session may start working on its own (an agent
    // woken by a finished background task), and dealing the next card would
    // send the text, or put a refused reply back, against another session.
    let handMark: string | null = null;
    const handId = this.hand?.id;
    // A refused reply is held through its text, which goes back in the box:
    // emptying the box lets the card go.
    const replying =
      handId !== undefined && (this.composing || this.replyState.get(handId)?.sending === true);
    if (replying && this.replyTo && this.hand && handId === this.replyTo.id) {
      const id = this.replyTo.id;
      const still = dealt.findIndex((c) => c.session.id === id && c.kind === "finished");
      if (still >= 0) {
        dealt.unshift(...dealt.splice(still, 1));
      } else {
        const now = this.callbacks.getSessions().find((s) => s.id === id);
        handMark = now ? "working now" : "ended";
        const others = dealt.filter((c) => c.session.id !== id);
        dealt.length = 0;
        dealt.push(
          {
            session: {
              ...(now ?? this.hand),
              ...(this.hand.attentionAt !== undefined && { attentionAt: this.hand.attentionAt }),
            },
            kind: "finished",
          },
          ...others,
        );
      }
    }

    // Folded, every waiting session is a bar; a reply under way keeps its card.
    if (dealt.length === 0) this.collapsed = false;
    const top = this.collapsed && !replying ? undefined : dealt[0];
    this.renderHeader();
    this.paint(top ? waitKey(top.session) : null, (now) => {
      // The waiting sessions' bars sit at the top, the next one nearest the
      // card in hand, which fills the rest: its conversation scrolls, and
      // what to read and press stays together at the bottom.
      const stack = document.createElement("div");
      stack.className = "quick-draw-stack";
      this.body.appendChild(stack);
      this.renderOthers(stack);
      const upcoming = [...(top ? dealt.slice(1) : dealt), ...skipped];
      for (const c of [...upcoming].reverse()) {
        this.renderWaiting(stack, c.session, c.kind, this.skipped.has(waitKey(c.session)), now);
      }
      if (top) this.renderCard(top.session, top.kind, now, handMark);
      else this.renderEmpty(stack, skipped.length);
    });
    this.hand = top?.session ?? null;

    // Only a finished turn takes typed text: on a dialog, letters are the
    // dialog's own shortcuts ("y" approves in Codex), so it keeps its buttons.
    // The backend types the reply in, so no tab on the session is needed.
    // A question Codex asked in the conversation is the exception: it put
    // up no dialog, and a reply is its answer.
    this.setReplyTo(top && (top.kind === "finished" || this.asked(top.session) !== null) ? top.session : null);
  }

  /**
   * One session, whatever it is doing. It stays on screen as the session
   * moves between working, waiting and finished, and when it has ended, so
   * the place in the conversation is not lost.
   */
  private renderFocused(id: string): void {
    const live = this.callbacks.getSessions().find((s) => s.id === id) ?? null;
    const session = live ?? this.hand;
    const kind: ShownKind = live ? (cardKind(live) ?? "open") : "open";
    if (session) {
      for (const key of this.answered) if (key !== waitKey(session)) this.answered.delete(key);
    }
    if (live) this.focusSeen = true;
    this.hand = session;
    this.renderHeader();
    this.paint(session ? waitKey(session) : null, (now) => {
      if (session) {
        this.renderCard(session, kind, now, live ? null : "ended");
      } else {
        const gone = document.createElement("div");
        gone.className = "quick-draw-current quick-draw-empty";
        // A session started from the phone is not listed until its tab connects.
        gone.textContent = this.focusSeen ? "session ended" : "starting…";
        this.body.appendChild(gone);
      }
    });
    this.hand = session;
    // A prompt can be typed whenever no dialog is up; while the agent works,
    // the agent takes it as its next one.
    this.setReplyTo(live && (kind === "finished" || kind === "open" || this.asked(live) !== null) ? live : null);
  }

  private setReplyTo(session: QueueCardSession | null): void {
    const target = session ? { id: session.id, name: session.name } : null;
    if (target?.id === this.replyTo?.id) return;
    this.replyTo = target;
    this.callbacks.onReplyTarget?.(target);
  }

  /**
   * Build the body aside and swap it in only if it differs from what shows:
   * the screen is refreshed many times a minute, and rebuilding unchanged
   * rows would drop a tap in progress and reset a scroll under the finger.
   */
  private paint(key: string | null, build: (now: number) => void): void {
    const now = Date.now();
    const shown = this.body;
    const previous = { optionEls: this.optionEls, actions: this.actions };
    this.body = document.createElement("div");
    this.optionEls = [];
    this.actions = [];

    const sameCard = key === this.shownKey;
    const selected = this.nav.selectedIndex;
    if (!sameCard) this.dealtAt = now;
    this.shownKey = key;

    build(now);

    const built = this.body;
    this.body = shown;
    const oldStack = shown.querySelector<HTMLElement>(".quick-draw-stack");
    const scrolledUp = oldStack ? oldStack.scrollHeight - oldStack.clientHeight - oldStack.scrollTop : 0;
    const signature = built.innerHTML.replace(AGE_SPAN, "");
    if (signature === this.shownSignature) {
      this.optionEls = previous.optionEls;
      this.actions = previous.actions;
      const ages = built.querySelectorAll(".quick-draw-age");
      shown.querySelectorAll(".quick-draw-age").forEach((el, i) => {
        el.textContent = ages[i]?.textContent ?? el.textContent;
      });
      this.fitStack(null);
    } else {
      shown.replaceChildren(...built.childNodes);
      this.shownSignature = signature;
      // A new card is dealt with the stack back on the bars that wait.
      this.fitStack(sameCard ? scrolledUp : 0);
      void this.renderMarkdownIn(shown);
    }

    // A new card starts with nothing selected, so a stray Enter does nothing
    // and no row looks like the one to press; j/k pick one.
    this.nav.selectedIndex = sameCard ? Math.min(selected, this.optionEls.length - 1) : NO_SELECTION;
    this.nav.renderSelection();
  }

  /** A session further down the queue: its header, which brings it forward when tapped. */
  private renderWaiting(
    stack: HTMLElement,
    session: QueueCardSession,
    kind: CardKind,
    skipped: boolean,
    now: number,
  ): void {
    const el = this.addOption(stack, "", "quick-draw-waiting", () => {
      this.skipped.delete(waitKey(session));
      this.front = waitKey(session);
      this.collapsed = false;
      this.render();
    });
    el.dataset["kind"] = kind;
    el.dataset["session"] = session.id;
    el.innerHTML = "";
    const arrived = this.firstSeen.get(waitKey(session)) ?? 0;
    const isNew = arrived > 0 && now - arrived < ARRIVAL_MARK_MS;
    el.appendChild(this.headerLine(session, kind, now, skipped ? "skipped" : isNew ? "new" : null));
    if (session.message) {
      const message = document.createElement("div");
      message.className = "quick-draw-waiting-message";
      message.textContent = session.message;
      el.appendChild(message);
    }
  }

  /**
   * The tab's status glyph, then group and name, which get the width; how
   * long it has waited and any mark at the right. The kind of wait is the
   * glyph's label rather than words beside it.
   */
  private headerLine(session: QueueCardSession, kind: ShownKind, now: number, mark: string | null): HTMLElement {
    const waited = session.attentionAt ? relativeTime(session.attentionAt * 1000, now) : "";
    const { state, says } = shownState(session, kind);
    // A session opened on its own is named in the header; its card says
    // instead what it is doing and which agent it runs.
    const named =
      this.focus !== null
        ? { ...session, group: null, name: [says, AGENT_NAMES[session.agent ?? ""]].filter(Boolean).join(" · ") }
        : session;
    return whoLine(
      named,
      state,
      says,
      (mark ? `<span class="quick-draw-mark" data-mark="${mark}">${mark}</span>${waited ? " · " : ""}` : "") +
        (waited ? `<span class="quick-draw-age">${waited}</span>` : ""),
    );
  }

  /**
   * The sessions that wait on nothing, working or quiet, each opened by a
   * tap: the queue is where every session is reached from. They go first,
   * so with a card in hand they sit above the waiting bars, a scroll up away.
   */
  private renderOthers(stack: HTMLElement): void {
    const others = this.callbacks.getSessions().filter((s) => drawQueue([s]).length === 0);
    for (const session of others) {
      const el = this.addOption(stack, "", "quick-draw-waiting quick-draw-session", () =>
        this.callbacks.onGoTo(session.id),
      );
      el.dataset["session"] = session.id;
      el.innerHTML = "";
      const working = session.attention === "working";
      el.appendChild(whoLine(session, working ? "working" : "none", working ? "working" : "quiet", ""));
    }
  }

  /**
   * With a card in hand the stack is as tall as the bars that wait (or one
   * row of the others, so they can be found), resting on its last row; the
   * rest of the sessions are above, scrolled to. `fromEnd` is how far up it
   * was scrolled, kept across a redraw of the same card; null leaves it be.
   */
  private fitStack(fromEnd: number | null): void {
    const stack = this.body.querySelector<HTMLElement>(".quick-draw-stack");
    if (!stack || stack.classList.contains("quick-draw-stack-alone")) return;
    const rows = [...stack.children] as HTMLElement[];
    const waiting = rows.filter((r) => !r.classList.contains("quick-draw-session"));
    const height = (waiting.length > 0 ? waiting : rows.slice(-1)).reduce((h, r) => h + r.offsetHeight, 0);
    // Nothing is measured while the screen is hidden; the next redraw fits it.
    if (height > 0) stack.style.height = `${height}px`;
    if (fromEnd !== null) stack.scrollTop = stack.scrollHeight - stack.clientHeight - fromEnd;
  }

  /**
   * Nothing is in hand: the screen is the phone's home, so the list of
   * sessions takes it instead of ending in a blank page. `stack` already
   * holds the other sessions and the cards put aside.
   */
  private renderEmpty(stack: HTMLElement, skipped: number): void {
    if (stack.childElementCount > 0) {
      // The list is the screen: a card's place saying "nothing waiting"
      // under it took most of the phone to repeat what the list shows.
      stack.classList.add("quick-draw-stack-alone");
    } else {
      const card = document.createElement("div");
      card.className = "quick-draw-current quick-draw-empty";
      card.textContent = "nothing waiting";
      this.body.appendChild(card);
    }
    if (skipped > 0) {
      const dock = document.createElement("div");
      dock.className = "options-list quick-draw-dock";
      this.body.appendChild(dock);
      this.addOption(dock, `[show ${skipped} skipped]`, "quick-draw-again", () => {
        this.skipped.clear();
        this.render();
      });
    }
  }

  /**
   * The card in hand: who and what kind of wait, then the conversation
   * leading to it with what is asked last, then its answers and
   * [open] / [next], together.
   */
  private renderCard(session: QueueCardSession, kind: ShownKind, now: number, handMark: string | null): void {
    const current = document.createElement("div");
    current.className = "quick-draw-current";
    this.body.appendChild(current);

    const card = document.createElement("div");
    card.className = "quick-draw-card";
    card.dataset["kind"] = kind;
    card.dataset["session"] = session.id;
    const reply = this.replyState.get(session.id);
    const refused = this.answerRefused.get(session.id);
    const mark = reply ? (reply.sending ? "sending" : "not sent") : refused ? "not answered" : handMark;
    const history = this.historyFor(session);

    const lines = session.screen ?? null;
    const options = this.answerOptions(session, kind, lines);
    const prompt = options ? null : cardQuestions(history, lines);
    const asked = prompt?.questions;
    const queued = prompt?.queued ? asked : null;
    // Codex retitles its terminal the same way for a question as for an
    // approval, so the wait is only known to be a question from what it asked.
    const header = this.headerLine(session, asked && kind === "permission" ? "question" : kind, now, mark);
    // On the queue the header is the card's bar, and folds it as a tap on a
    // bar opened it. A session opened on its own has nothing to fold into.
    if (this.focus === null) {
      header.setAttribute("role", "button");
      header.setAttribute("aria-expanded", "true");
      header.addEventListener("click", () => {
        this.collapsed = true;
        this.render();
      });
    }
    card.appendChild(header);

    const scroll = document.createElement("div");
    scroll.className = "quick-draw-scroll";
    card.appendChild(scroll);
    // Codex says only that it is waiting; the command it wants to run is on
    // its screen, above the options.
    const command = options && lines ? promptCommand(lines) : null;
    // A finished turn's closing message is the last one in its history.
    // A queued question was asked some way back in the conversation, so it
    // is said again here, where the answers are.
    const said = command
      ? `$ ${command}`
      : queued
        ? queued[0]!.title
        : kind === "open" || (kind === "finished" && history.messages.length > 0)
          ? null
          : session.message;
    // The tool call being asked about is the history's last line; it is
    // said once, as the ask.
    const last = history.messages[history.messages.length - 1];
    this.renderHistory(scroll, session.id, history, last?.role === "tool" && last.text === said);
    if (said) {
      const message = document.createElement("div");
      // A finished turn's closing reply is the agent's markdown; a prompt's
      // ask is a command or a hook's words, shown as they are.
      message.className =
        kind === "finished" || queued ? "quick-draw-message quick-draw-md" : "quick-draw-message";
      message.textContent = said;
      scroll.appendChild(message);
    }

    // With the answers listed, the message already says what is asked; the
    // screen is quoted only when it is the one way to see the prompt.
    // A question asked in the conversation is already there to read.
    const tail = lines && !options && !asked ? screenTail(lines) : [];
    if (tail.length > 0) {
      const screen = document.createElement("pre");
      screen.className = "quick-draw-screen";
      screen.textContent = tail.join("\n");
      scroll.appendChild(screen);
    }
    if (kind === "open" && session.attention === "working") {
      const working = document.createElement("div");
      working.className = "quick-draw-working";
      working.textContent = "working…";
      scroll.appendChild(working);
    }
    if (reply && !reply.sending) {
      const notice = document.createElement("div");
      notice.className = "quick-draw-notice";
      notice.textContent = `Not sent: ${reply.reason}.`;
      scroll.appendChild(notice);
    } else if (refused) {
      const notice = document.createElement("div");
      notice.className = "quick-draw-notice";
      notice.textContent = `Not answered: ${refused}.`;
      scroll.appendChild(notice);
    }
    current.appendChild(card);

    // Same card: keep the reader's place. New card: show its latest.
    const kept = this.historyScroll?.key === this.shownKey ? this.historyScroll.fromBottom : null;
    requestAnimationFrame(() => {
      scroll.scrollTop = kept === null ? scroll.scrollHeight : scroll.scrollHeight - kept;
    });
    scroll.addEventListener("scroll", () => {
      if (scroll.scrollTop < LOAD_EARLIER_PX) this.loadEarlier(session);
    });

    const dock = document.createElement("div");
    dock.className = "options-list quick-draw-dock";
    current.appendChild(dock);

    for (const option of options ?? []) {
      // The prompt's own words, as it shows them: an answer is content,
      // like a tab name, so it is not bracketed or lowercased like a command.
      // A wrapped answer carries its keyboard hint on the last line, so the
      // hint comes off the whole text, not the first line.
      const text = answerText(option.detail ? `${option.label} ${option.detail}` : option.label);
      const el = this.addOption(dock, text, "quick-draw-answer", () => this.answer(session, kind, option));
      const label = el.querySelector<HTMLElement>(".option-label")!;
      label.dataset["tone"] = answerTone(option.label);
      const key = document.createElement("span");
      key.className = "quick-draw-key";
      key.textContent = option.key;
      el.insertBefore(key, label);
      el.dataset["key"] = option.key;
      el.dataset["label"] = option.label;
    }

    // One question with choices: each choice is a prompt that answers it.
    // Several questions need an answer to each, which is typed. Queued
    // questions are answered one at a time, so the first always has its own.
    const choices = !reply?.sending && asked && (queued || asked.length === 1) && this.callbacks.onReply
      ? asked[0]!.options : [];
    for (const choice of choices) {
      const el = this.addOption(dock, choice, "quick-draw-answer quick-draw-choice", () => {
        if (Date.now() - this.dealtAt < CARD_SETTLE_MS) return;
        if (history.queuedQuestions?.length) this.callbacks.onReply?.(session.id, choice, history.queuedQuestions[0]);
        else this.callbacks.onReply?.(session.id, choice);
      });
      el.dataset["choice"] = choice;
    }

    const row = document.createElement("div");
    row.className = "quick-draw-row";
    dock.appendChild(row);
    if (this.focus !== null) {
      this.addOption(row, "[terminal]", "quick-draw-terminal", () => this.callbacks.onTerminal?.(session.id));
      if (this.callbacks.onEnd && handMark !== "ended") {
        const armed = this.endArmed === session.id;
        const end = this.addOption(row, armed ? "[end it?]" : "[end]", "quick-draw-end", () => this.end(session.id));
        if (armed) end.querySelector<HTMLElement>(".option-label")!.dataset["tone"] = "bad";
      }
      this.addOption(row, "[queue]", "quick-draw-back", () => this.callbacks.onBack());
      return;
    }
    this.addOption(row, "[open]", "quick-draw-go", () => this.callbacks.onGoTo(session.id));
    this.addOption(row, "[next]", "quick-draw-next", () => {
      this.skipped.add(waitKey(session));
      if (this.front === waitKey(session)) this.front = null;
      this.render();
    });
  }

  /**
   * Swap the plain text drawn for the agent's markdown for its rendering.
   * Drawn plain first so the card is never empty while it renders, and
   * rendered after the swap so a redraw that changes nothing keeps it.
   */
  private async renderMarkdownIn(body: HTMLElement): Promise<void> {
    const pending = [...body.querySelectorAll<HTMLElement>(".quick-draw-md:not(.rendered)")];
    if (pending.length === 0) return;
    const session = body.querySelector<HTMLElement>(".quick-draw-card")?.dataset["session"];
    const open = session ? (path: string) => this.callbacks.onFile?.(session, path) : undefined;
    await Promise.all(pending.map((el) => renderMarkdown(el, el.textContent ?? "", open).catch(() => undefined)));
    // Rendering changes the heights: put the conversation back where it was.
    const scroll = body.querySelector<HTMLElement>(".quick-draw-scroll");
    if (scroll && body === this.body) {
      const kept = this.historyScroll?.key === this.shownKey ? this.historyScroll.fromBottom : null;
      scroll.scrollTop = kept === null ? scroll.scrollHeight : scroll.scrollHeight - kept;
    }
  }

  /** The questions `session`'s conversation ends on that a prompt would answer, or null. */
  private asked(session: QueueCardSession): { title: string; options: string[] }[] | null {
    const h = this.history.get(session.id);
    if (!h) return null;
    if (this.answerOptions(session, cardKind(session) ?? "open", session.screen ?? null)) return null;
    return cardQuestions(h, session.screen ?? null)?.questions ?? null;
  }

  /** The history held for a session's current wait, asking for it when there is none. */
  private historyFor(session: QueueCardSession): History {
    // On the queue a card's conversation is for one wait; a session opened
    // on its own keeps one conversation as it moves between states.
    const key = waitKey(session);
    const now = Date.now();
    let h = this.history.get(session.id);
    if (h && h.key !== key && this.focus !== null) {
      // Preserve scrollback across waits, never the preceding wait's choices.
      h.key = key;
      h.token = Symbol(key);
      h.loading = h.refreshing = false;
      h.fetchedAt = now - FOCUS_REFRESH_MS;
      if (h.queuedQuestions?.length) h.awaitingQueue = "waiting";
    }
    if (!h || h.key !== key) {
      h = { key, token: Symbol(key), start: 0, messages: [], loading: true, refreshing: false, fetchedAt: now };
      // Held only once asked for: an unsent request is tried again on the
      // next redraw rather than waited on.
      if (this.callbacks.requestMessages?.(session.id, h.token)) this.history.set(session.id, h);
    } else if (h.earlierRequested && !h.refreshing) {
      this.loadEarlier(session);
    } else if ((this.focus !== null || session.attention === "input" || h.awaitingQueue || h.queuedQuestions?.length) &&
               !h.loading && !h.refreshing && now - h.fetchedAt >= FOCUS_REFRESH_MS) {
      h.fetchedAt = now;
      h.refreshing = this.callbacks.requestMessages?.(session.id, h.token) ?? false;
      if (h.refreshing && h.awaitingQueue) h.awaitingQueue = "refreshing";
    }
    return h;
  }

  private loadEarlier(session: QueueCardSession): void {
    const h = this.history.get(session.id);
    if (this.hidden || !h || h.loading) return;
    // A scroll at the top may be the last event until older rows arrive.
    h.earlierRequested = h.refreshing;
    if (h.refreshing || h.start <= 0) return;
    h.loading = this.callbacks.requestMessages?.(session.id, h.token, h.start) ?? false;
  }

  private renderHistory(scroll: HTMLElement, sessionId: string, h: History, omitLast: boolean): void {
    if (h.start > 0) {
      const earlier = document.createElement("div");
      earlier.className = "quick-draw-earlier";
      earlier.textContent = h.loading ? "loading earlier…" : "scroll up for earlier";
      scroll.appendChild(earlier);
    }
    const shown = omitLast ? h.messages.slice(0, -1) : h.messages;
    shown.forEach((m, i) => {
      if (m.role === "tool" && m.tool) {
        scroll.appendChild(this.renderTool(m.tool, `${sessionId}#${h.start + i}`));
        return;
      }
      const el = document.createElement("div");
      // The agent's replies are markdown; the user's prompts and the tool
      // lines are shown as typed.
      el.className = m.role === "assistant" ? "quick-draw-msg quick-draw-md" : "quick-draw-msg";
      el.dataset["role"] = m.role;
      if (m.phase === "commentary") el.dataset["phase"] = "commentary";
      el.textContent = m.text;
      scroll.appendChild(el);
    });
  }

  /**
   * A tool call as one row: its status, the tool, and what it acted on,
   * with what it was for under it. A tap opens its output, diff or full
   * command; a todo list shows its items without one. Open rows are kept
   * open by their place in the conversation, across redraws.
   */
  private renderTool(tool: ToolDetail, key: string): HTMLElement {
    const el = document.createElement("div");
    el.className = "quick-draw-tool";
    el.dataset["role"] = "tool";
    el.dataset["status"] = tool.status;
    const head = document.createElement("div");
    head.className = "quick-draw-tool-head";
    // A shell command reads as one, whichever agent ran it.
    const label = tool.name === "Bash" || tool.name === "exec" ? "$" : tool.name === "TodoWrite" ? "Todos" : tool.name;
    head.innerHTML =
      `<span class="quick-draw-tool-status">${TOOL_STATUS_GLYPH[tool.status]}</span>` +
      `<span class="quick-draw-tool-name">${escapeHtml(label)}</span>` +
      `<span class="quick-draw-tool-title">${escapeHtml(tool.title)}</span>` +
      (tool.diff ? `<span class="quick-draw-tool-meta">${diffCounts(tool.diff)}</span>` : "");
    el.appendChild(head);
    if (tool.detail) {
      const detail = document.createElement("div");
      detail.className = "quick-draw-tool-detail";
      detail.textContent = tool.detail;
      el.appendChild(detail);
    }
    if (tool.todos) {
      const list = document.createElement("div");
      list.className = "quick-draw-todos";
      for (const todo of tool.todos) {
        const item = document.createElement("div");
        item.className = "quick-draw-todo";
        item.dataset["status"] = todo.status;
        item.textContent = `${TODO_GLYPH[todo.status] ?? "\u2610"} ${todo.text}`;
        list.appendChild(item);
      }
      el.appendChild(list);
    }

    const body = document.createElement("div");
    body.className = "quick-draw-tool-body";
    if (tool.command && tool.command.trim() !== tool.title) {
      const command = document.createElement("pre");
      command.className = "quick-draw-tool-command";
      command.textContent = tool.command;
      body.appendChild(command);
    }
    if (tool.diff) {
      const diff = document.createElement("pre");
      diff.className = "quick-draw-tool-diff";
      for (const line of tool.diff.split("\n")) {
        const row = document.createElement("span");
        row.className = "quick-draw-diff-line";
        row.dataset["line"] = line.startsWith("@@")
          ? "hunk"
          : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "same";
        row.textContent = line;
        diff.appendChild(row);
      }
      body.appendChild(diff);
    }
    if (tool.output) {
      const output = document.createElement("pre");
      output.className = "quick-draw-tool-output";
      output.textContent = tool.output;
      body.appendChild(output);
    }
    if (body.childElementCount > 0) {
      el.appendChild(body);
      el.dataset["expandable"] = "true";
      if (this.openTools.has(key)) el.classList.add("open");
      head.addEventListener("click", () => {
        const open = el.classList.toggle("open");
        if (open) this.openTools.add(key);
        else this.openTools.delete(key);
      });
    }
    return el;
  }

  /** A page of a session's conversation arrived: an earlier page goes in front. */
  setMessages(page: MessagesPage, token?: symbol): void {
    const h = this.history.get(page.sessionId);
    if (!h || (token && token !== h.token)) return;
    if (h.refreshing || !h.messages.length) h.fetchedAt = Date.now();
    if (page.queuedQuestions !== undefined || page.start + page.messages.length === page.total) {
      h.confirmedAt = Date.now();
      if (page.queuedQuestions) h.queuedQuestions = page.queuedQuestions;
      else delete h.queuedQuestions;
      // Only a refresh started after submission can re-enable the choices.
      if (h.awaitingQueue === "refreshing") delete h.awaitingQueue;
    }
    if (page.total < h.start + h.messages.length) {
      // Shorter than what is held: the session began another conversation
      // (/clear, /resume), and none of the old one belongs with it.
      h.messages = page.messages;
      h.start = page.start;
    } else if (h.messages.length > 0 && page.start < h.start) {
      // An earlier page: it ends where what is held begins.
      h.messages = [...page.messages, ...h.messages];
      h.start = page.start;
    } else if (h.messages.length > 0 && page.start - h.start <= h.messages.length) {
      // The latest page again: it overlaps what is held, and earlier pages
      // already loaded stay in front of it.
      h.messages = [...h.messages.slice(0, page.start - h.start), ...page.messages];
    } else {
      h.messages = page.messages;
      h.start = page.start;
    }

    h.loading = false;
    h.refreshing = false;
    this.render();
  }

  /** A page of `id`'s conversation could not be fetched: the next redraw asks again. */
  messagesFailed(id: string, token?: symbol): void {
    const h = this.history.get(id);
    if (!h || (token && token !== h.token)) return;
    if (h.messages.length === 0) this.history.delete(id);
    if (h.refreshing) h.fetchedAt = Date.now();
    h.loading = false;
    h.refreshing = false;
    if (h.queuedQuestions?.length) delete h.confirmedAt;
    if (h.messages.length && (h.queuedQuestions?.length || h.earlierRequested)) this.render();
  }

  /**
   * Say in the header that the sessions shown may be out of date: being
   * fetched again ("updating", as when the phone wakes) or unreachable
   * ("offline"). Null once a fresh list has been drawn.
   */
  setStatus(status: QueueStatus | null): void {
    this.status = status;
    this.renderHeader();
  }

  /**
   * No banner: the strip counts the queue and each card names its session.
   * The header is a line only while what shows may be out of date.
   */
  private renderHeader(): void {
    const line = this.endRefused ? `not ended: ${this.endRefused}` : this.status;
    this.header.hidden = line === null;
    this.header.textContent = line ?? "";
  }

  /** Ending the session did not go through; the header says why until [end] is tried again. */
  endFailed(reason: string): void {
    this.endRefused = reason;
    this.renderHeader();
  }

  /**
   * Ending kills the agent, so it takes a second tap; the first only asks,
   * and stops asking after a few seconds.
   */
  private end(id: string): void {
    this.endRefused = null;
    this.renderHeader();
    if (this.endTimer) clearTimeout(this.endTimer);
    this.endTimer = null;
    if (this.endArmed === id) {
      this.endArmed = null;
      this.callbacks.onEnd?.(id);
    } else {
      this.endArmed = id;
      this.endTimer = setTimeout(() => {
        this.endArmed = null;
        this.endTimer = null;
        this.render();
      }, END_CONFIRM_MS);
    }
    this.render();
  }

  /**
   * The composer started or stopped holding text. While it holds some, the
   * card in hand is the one being replied to and stays, so the reply goes
   * where it was started.
   */
  setComposing(on: boolean): void {
    if (on === this.composing) return;
    this.composing = on;
    if (!on) this.render();
  }

  /** The session a reply typed now would go to, or null when the card in hand takes none. */
  replyTarget(): { id: string; name: string } | null {
    return this.replyTo;
  }

  /** A reply to `id` is on its way; its card stays until the backend says it arrived. */
  replySending(id: string): void {
    this.replyState.set(id, { sending: true });
    this.render();
  }

  /** A reply reached the card in hand: deal the next one. */
  replied(id: string): void {
    this.replyState.delete(id);
    // A focused conversation or a raised keyboard can keep the card on
    // screen after submission. Wait for Codex to advance the queue.
    const h = this.history.get(id);
    if (h?.queuedQuestions?.length) {
      h.awaitingQueue = "waiting";
      h.fetchedAt = Date.now();
    }
    if (this.shownKey && this.shownKey.startsWith(`${id}@`)) this.answered.add(this.shownKey);
    this.render();
  }

  /** A reply did not reach `id`: its card stays and says why. */
  replyFailed(id: string, reason: string): void {
    this.replyState.set(id, { sending: false, reason });
    this.render();
  }

  /**
   * An answer picked on `id`'s card did not go in: the card comes back to
   * hand and says why, and can be answered again.
   */
  answerFailed(id: string, reason: string): void {
    const waiting = drawQueue(this.callbacks.getSessions()).find((c) => c.session.id === id);
    if (!waiting) return;
    this.answered.delete(waitKey(waiting.session));
    this.skipped.delete(waitKey(waiting.session));
    this.front = waitKey(waiting.session);
    this.collapsed = false;
    this.answerRefused.set(id, reason);
    this.render();
  }

  /** A one-line option row; long labels are cut short so every row is the same height. */
  private addOption(container: HTMLElement, label: string, className: string, action: () => void): HTMLElement {
    const el = document.createElement("div");
    el.className = `option ${className}`;
    el.innerHTML = `<span class="option-label">${escapeHtml(label)}</span>`;
    el.title = label;
    // Bound to this row's own action, not its index: after a redraw, a tap
    // on a row that has gone must not run whatever now sits in its place.
    const index = this.optionEls.length;
    el.addEventListener("click", () => {
      if (this.optionEls[index] !== el) return;
      this.nav.selectedIndex = index;
      this.nav.renderSelection();
      action();
    });
    container.appendChild(el);
    this.optionEls.push(el);
    this.actions.push(action);
    return el;
  }

  private answerOptions(
    session: QueueCardSession,
    kind: ShownKind,
    lines: string[] | null,
  ): PromptOption[] | null {
    if (kind === "finished" || kind === "open" || !lines || !ANSWERABLE_AGENTS.has(session.agent ?? "")) return null;
    const options = promptOptions(lines);
    return options && options.length > 0 ? options : null;
  }

  /**
   * Send an option's key, but only if the dialog on screen still offers
   * that option under that key: the card may have been drawn before the
   * dialog changed.
   */
  private answer(session: QueueCardSession, kind: ShownKind, option: PromptOption): void {
    if (Date.now() - this.dealtAt < CARD_SETTLE_MS) return;
    const latest = this.callbacks.getSessions().find((s) => s.id === session.id);
    const now = latest ? this.answerOptions(latest, kind, latest.screen ?? null) : null;
    const same = now?.find((o) => o.key === option.key);
    if (same && same.label === option.label && !this.answered.has(waitKey(session))) {
      this.answered.add(waitKey(session));
      this.answerRefused.delete(session.id);
      this.callbacks.onAnswer(session.id, option.key, option.label);
    }
    this.render();
  }

  onShow(): void {
    this.hidden = false;
    this.render();
    this.callbacks.requestRefresh();
    this.refreshTimer = setInterval(() => this.callbacks.requestRefresh(), QUEUE_REFRESH_MS);
    this.boundKeyHandler = (e: KeyboardEvent) => {
      // The composer must receive Enter and normal editing keys before queue navigation.
      if (e.target instanceof HTMLElement && e.target.closest("textarea, input, [contenteditable]")) return;
      if (this.nav.handleKeyDown(e)) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    document.addEventListener("keydown", this.boundKeyHandler, true);
    this.cleanupSwipe = setupSwipeBack(this.element, () => this.callbacks.onBack());
  }

  onHide(): void {
    this.hidden = true;
    // Off screen, the queue is no longer where typed text goes.
    if (this.replyTo) {
      this.replyTo = null;
      this.callbacks.onReplyTarget?.(null);
    }
    if (this.refreshTimer !== null) {
      clearInterval(this.refreshTimer);
      this.refreshTimer = null;
    }
    if (this.boundKeyHandler) {
      document.removeEventListener("keydown", this.boundKeyHandler, true);
      this.boundKeyHandler = null;
    }
    this.cleanupSwipe?.();
    this.cleanupSwipe = null;
  }

  dispose(): void {
    this.onHide();
    this.history.clear();
    if (this.endTimer) clearTimeout(this.endTimer);
    this.optionEls = [];
    this.actions = [];
  }
}

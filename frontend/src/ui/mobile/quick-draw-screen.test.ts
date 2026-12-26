// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TouchToolbar } from "../touch-toolbar";
import {
  ARRIVAL_MARK_MS,
  CARD_SETTLE_MS,
  FOCUS_REFRESH_MS,
  QuickDrawScreen,
  openQuestions,
  queuedQuestions,
  type HistoryMessage,
  type QueueCardSession,
} from "./quick-draw-screen";

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());
/** Let a newly dealt card take answers. */
const settle = () => vi.advanceTimersByTime(CARD_SETTLE_MS);

/** The sessions as the backend lists them, each waiting one with the screen it rendered. */
const withScreens = (sessions: QueueCardSession[], screens: Record<string, string[]>) =>
  sessions.map((s) => ({ ...s, screen: screens[s.id] ?? null }));

function setup(initial: QueueCardSession[], screens: Record<string, string[]> = {}) {
  let sessions = initial;
  const onGoTo = vi.fn();
  const onAnswer = vi.fn();
  const screen = new QuickDrawScreen({
    getSessions: () => withScreens(sessions, screens),
    onGoTo,
    onAnswer,
    onBack: vi.fn(),
    requestRefresh: vi.fn(),
  });
  screen.render();
  const card = () => screen.element.querySelector<HTMLElement>(".quick-draw-card");
  const click = (cls: string) => screen.element.querySelector<HTMLButtonElement>(cls)!.click();
  const set = (next: QueueCardSession[]) => {
    sessions = next;
    screen.render();
  };
  return { screen, card, click, set, onGoTo, onAnswer };
}

const perm: QueueCardSession = {
  id: "p", name: "cade", group: "Work", attention: "input", attentionKind: "permission",
  attentionAt: 10, message: "Claude needs your permission to use Bash",
};
const done: QueueCardSession = { id: "d", name: "nkrdn", attention: "idle", attentionAt: 5 };

describe("the quick-draw screen", () => {
  it("deals the blocked session first, naming it and what it wants", () => {
    const { card } = setup([done, perm]);
    expect(card()!.dataset["session"]).toBe("p");
    expect(card()!.querySelector(".quick-draw-name")!.textContent).toBe("Work cade");
    const status = card()!.querySelector<HTMLElement>(".quick-draw-status")!;
    expect(status.textContent).toBe("!");
    expect(status.getAttribute("aria-label")).toBe("wants permission");
    expect(card()!.querySelector(".quick-draw-message")!.textContent).toContain("use Bash");
  });

  it("quotes the bottom of the agent's screen when it shows no dialog to answer", () => {
    const { card } = setup([perm], { p: ["Do you want to proceed?", "❯ 1. Yes", "  2. No", "", ""] });
    expect(card()!.querySelector(".quick-draw-screen")!.textContent).toBe(
      "Do you want to proceed?\n❯ 1. Yes\n  2. No",
    );
  });

  it("quotes nothing when the backend sent no screen", () => {
    const { card } = setup([perm]);
    expect(card()!.querySelector(".quick-draw-screen")).toBeNull();
  });

  it("opens the session from its card", () => {
    const { click, onGoTo } = setup([perm]);
    click(".quick-draw-go");
    expect(onGoTo).toHaveBeenCalledWith("p");
  });

  it("puts a card aside and deals the next one", () => {
    const { card, click } = setup([perm, done]);
    click(".quick-draw-next");
    expect(card()!.dataset["session"]).toBe("d");
  });

  it("offers the put-aside cards again once the queue is dealt", () => {
    const { screen, card, click } = setup([perm]);
    click(".quick-draw-next");
    expect(card()).toBeNull();
    expect(screen.element.querySelector(".quick-draw-again")!.textContent).toBe("[show 1 skipped]");
    click(".quick-draw-again");
    expect(card()!.dataset["session"]).toBe("p");
  });

  it("deals a put-aside session again when it starts a new wait", () => {
    const { card, click, set } = setup([perm]);
    click(".quick-draw-next");
    set([{ ...perm, attentionAt: 20 }]);
    expect(card()!.dataset["session"]).toBe("p");
  });

  it("drops a card answered elsewhere without anyone acting on it", () => {
    const { card, set } = setup([perm, done]);
    set([{ ...perm, attention: "working" }, done]);
    expect(card()!.dataset["session"]).toBe("d");
  });

  it("says nothing is waiting only when there is nothing else to show", () => {
    const { screen, card } = setup([]);
    expect(card()).toBeNull();
    expect(screen.element.querySelector(".quick-draw-empty")!.textContent).toBe("nothing waiting");
  });

  it("gives the screen to the other sessions when nothing is waiting", () => {
    // The card's place took most of the screen to say "nothing waiting"
    // over a list that already showed it.
    const { screen } = setup([{ ...done, attention: "working" }]);
    expect(screen.element.querySelector(".quick-draw-empty")).toBeNull();
    expect(screen.element.querySelector(".quick-draw-stack")!.classList.contains("quick-draw-stack-alone")).toBe(true);
    expect(screen.element.querySelector(".quick-draw-session")).not.toBeNull();
  });

  it("folds the card in hand into its bar when its header is tapped, and opens it again from the bar", () => {
    const { screen, card, click } = setup([perm, done]);
    card()!.querySelector<HTMLElement>(".quick-draw-who")!.click();
    expect(card()).toBeNull();
    expect(screen.element.querySelector(".quick-draw-empty")).toBeNull();
    const bars = [...screen.element.querySelectorAll<HTMLElement>(".quick-draw-stack-alone .quick-draw-waiting")];
    expect(bars.map((b) => b.dataset["session"]).sort()).toEqual(["d", "p"]);
    click('.quick-draw-waiting[data-session="d"]');
    expect(card()!.dataset["session"]).toBe("d");
  });

  it("stays folded while the sessions are refreshed", () => {
    const { card, set } = setup([perm, done]);
    card()!.querySelector<HTMLElement>(".quick-draw-who")!.click();
    set([perm, { ...done, attentionAt: 30 }]);
    expect(card()).toBeNull();
  });

  it("lists the sessions that wait on nothing above the waiting bars, with a card in hand", () => {
    const working: QueueCardSession = { id: "w", name: "padarax", attention: "working", attentionAt: 0 };
    const quiet: QueueCardSession = { id: "q", name: "notes", attention: null, attentionAt: 0 };
    const { screen, card, onGoTo } = setup([perm, done, working, quiet]);
    expect(card()!.dataset["session"]).toBe("p");
    const rows = [...screen.element.querySelectorAll<HTMLElement>(".quick-draw-stack > *")];
    expect(rows.map((r) => r.dataset["session"])).toEqual(["w", "q", "d"]);
    expect(screen.element.querySelector(".quick-draw-stack-alone")).toBeNull();
    rows[0]!.click();
    expect(onGoTo).toHaveBeenCalledWith("w");
  });

  it("gives the screen to the put-aside cards once the queue is dealt", () => {
    const { screen, click } = setup([perm]);
    click(".quick-draw-next");
    expect(screen.element.querySelector(".quick-draw-empty")).toBeNull();
    expect(screen.element.querySelector(".quick-draw-stack-alone .quick-draw-waiting")).not.toBeNull();
  });

  it("has no banner, only a line while what it shows may be out of date", () => {
    // The strip already counts the queue and the card names its session;
    // a banner saying so again took a row of the phone for nothing.
    const { screen } = setup([perm, done]);
    const header = () => screen.element.querySelector<HTMLElement>(".mobile-screen-header")!;
    expect(header().hidden).toBe(true);
    screen.setStatus("updating");
    expect(header().hidden).toBe(false);
    expect(header().textContent).toBe("updating");
    screen.setStatus("offline");
    expect(header().textContent).toBe("offline");
    screen.setStatus(null);
    expect(header().hidden).toBe(true);
  });

  it("leads each row with the tab's status glyph, then the group and name, with only the wait's age at the right", () => {
    vi.setSystemTime(new Date(70_000));
    const { screen } = setup([{ ...perm, attentionAt: 10 }, { ...done, attentionAt: 40 }]);
    const row = screen.element.querySelector<HTMLElement>('.quick-draw-waiting[data-session="d"]')!;
    const parts = [...row.querySelector(".quick-draw-who")!.children].map((c) => c.className);
    expect(parts).toEqual(["quick-draw-status", "quick-draw-name", "quick-draw-what"]);
    expect(row.querySelector(".quick-draw-status")!.textContent).toBe("\u2713");
    expect(row.querySelector(".quick-draw-status")!.getAttribute("data-state")).toBe("idle");
    expect(row.querySelector(".quick-draw-what")!.textContent).toBe("30s");
    const card = screen.element.querySelector(".quick-draw-card")!;
    expect(card.querySelector(".quick-draw-status")!.getAttribute("data-state")).toBe("input");
    expect(card.querySelector(".quick-draw-what")!.textContent).toBe("1m");
  });

});

const DIALOG = [
  " Do you want to proceed?",
  " ❯ 1. Yes",
  "   2. Yes, and switch to auto mode",
  "   3. No",
  "",
  " Esc to cancel · Tab to amend",
];
const claude = { ...perm, agent: "claude-code" };
const answers = (screen: QuickDrawScreen) =>
  [...screen.element.querySelectorAll<HTMLElement>(".quick-draw-answer")].map((b) => [
    b.dataset["key"],
    b.dataset["label"],
  ]);
const answerRow = (screen: QuickDrawScreen, key: string) =>
  screen.element.querySelector<HTMLElement>(`.quick-draw-answer[data-key="${key}"]`)!;

describe("answering from a card", () => {
  it("offers the dialog's own options under their own keys, in its own words and coloured by meaning", () => {
    const { screen } = setup([claude], { p: DIALOG });
    expect(answers(screen)).toEqual([
      ["1", "Yes"],
      ["2", "Yes, and switch to auto mode"],
      ["3", "No"],
    ]);
    const no = answerRow(screen, "3").querySelector<HTMLElement>(".option-label")!;
    expect(no.textContent).toBe("No");
    expect(no.dataset["tone"]).toBe("bad");
    expect(answerRow(screen, "2").querySelector<HTMLElement>(".option-label")!.dataset["tone"]).toBe("warn");
    expect(answerRow(screen, "3").querySelector(".quick-draw-key")!.textContent).toBe("3");
  });

  it("does not quote the screen when the answers are listed", () => {
    const { card } = setup([claude], { p: DIALOG });
    expect(card()!.querySelector(".quick-draw-screen")).toBeNull();
  });

  it("starts a new card with nothing selected, so a stray Enter does nothing", () => {
    const { screen, onGoTo, onAnswer } = setup([claude], { p: DIALOG });
    expect(screen.element.querySelector(".option.selected")).toBeNull();
    screen.onShow();
    settle();
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
    screen.onHide();
    expect(onGoTo).not.toHaveBeenCalled();
    expect(onAnswer).not.toHaveBeenCalled();
  });

  it("ignores answers until a newly dealt card has settled", () => {
    const { screen, onAnswer } = setup([claude], { p: DIALOG });
    answerRow(screen, "1").click();
    expect(onAnswer).not.toHaveBeenCalled();
    settle();
    answerRow(screen, "1").click();
    expect(onAnswer).toHaveBeenCalledWith("p", "1", "Yes");
  });

  it("does not let a double tap answer the next card too", () => {
    const second = { ...claude, id: "q", attentionAt: 11 };
    const { screen, card, onAnswer } = setup([claude, second], { p: DIALOG, q: DIALOG });
    settle();
    answerRow(screen, "1").click();
    expect(card()!.dataset["session"]).toBe("q");
    answerRow(screen, "1").click();
    expect(onAnswer).toHaveBeenCalledTimes(1);
  });

  it("does nothing for a tap on a row a redraw has replaced", () => {
    const { screen, onAnswer, set } = setup([claude], { p: DIALOG });
    settle();
    const stale = answerRow(screen, "3");
    set([{ ...claude, message: "Bash: something else" }]);
    expect(answerRow(screen, "3")).not.toBe(stale);
    stale.click();
    expect(onAnswer).not.toHaveBeenCalled();
  });

  it("offers no answers for an agent whose keys have not been checked", () => {
    const { screen } = setup([{ ...perm, agent: "aider" }], { p: DIALOG });
    expect(answers(screen)).toEqual([]);
  });

  it("offers no answers on a finished card or without a dialog on screen", () => {
    expect(answers(setup([{ ...done, agent: "claude-code" }], { d: DIALOG }).screen)).toEqual([]);
    expect(answers(setup([claude], { p: ["● Working…"] }).screen)).toEqual([]);
  });

  it("sends the option's key with its words and deals the next card", () => {
    const { screen, card, onAnswer } = setup([claude, done], { p: DIALOG });
    settle();
    answerRow(screen, "3").click();
    expect(onAnswer).toHaveBeenCalledWith("p", "3", "No");
    expect(card()!.dataset["session"]).toBe("d");
  });

  it("brings a card back with the reason when its answer did not go in", () => {
    const { screen, card, onAnswer } = setup([claude, done], { p: DIALOG });
    settle();
    answerRow(screen, "3").click();
    expect(card()!.dataset["session"]).toBe("d");

    screen.answerFailed("p", "the prompt on the session has changed");

    expect(card()!.dataset["session"]).toBe("p");
    expect(card()!.querySelector(".quick-draw-mark")!.textContent).toBe("not answered");
    expect(card()!.querySelector(".quick-draw-notice")!.textContent).toContain("the prompt on the session has changed");
    settle();
    answerRow(screen, "1").click();
    expect(onAnswer).toHaveBeenLastCalledWith("p", "1", "Yes");
    expect(onAnswer).toHaveBeenCalledTimes(2);
  });

  it("ignores a failed answer for a session no longer waiting", () => {
    const { screen, card, set } = setup([claude, done], { p: DIALOG });
    settle();
    answerRow(screen, "1").click();
    set([done]);
    screen.answerFailed("p", "no answer from CADE");
    expect(card()!.dataset["session"]).toBe("d");
    expect(screen.element.querySelector(".quick-draw-notice")).toBeNull();
  });

  it("cannot answer the same wait twice, even before the backend hears", () => {
    const { screen, card, onAnswer, set } = setup([claude], { p: DIALOG });
    settle();
    const yes = answerRow(screen, "1");
    yes.click();
    yes.click();
    set([claude]);
    expect(onAnswer).toHaveBeenCalledTimes(1);
    expect(card()).toBeNull();
  });

  it("sends nothing when the dialog changed after the card was drawn", () => {
    const screens: Record<string, string[]> = { p: DIALOG };
    const { screen, onAnswer } = setup([claude], screens);
    settle();
    const no = answerRow(screen, "3");
    screens["p"] = DIALOG.map((l) => l.replace("3. No", "3. Yes, and always allow"));
    no.click();
    expect(onAnswer).not.toHaveBeenCalled();
    expect(answers(screen)[2]).toEqual(["3", "Yes, and always allow"]);
  });
});

describe("redrawing", () => {
  it("keeps the same rows when a refresh changes nothing on show, so a tap in progress lands", () => {
    const { screen, set } = setup([claude, done], { p: DIALOG });
    const row = answerRow(screen, "1");
    const scroll = screen.element.querySelector(".quick-draw-scroll");
    set([claude, done]);
    expect(answerRow(screen, "1")).toBe(row);
    expect(screen.element.querySelector(".quick-draw-scroll")).toBe(scroll);
  });

  it("updates how long each has waited without rebuilding the rows", () => {
    vi.setSystemTime(new Date(100_000));
    const { screen, set } = setup([{ ...claude, attentionAt: 90 }], { p: DIALOG });
    const row = answerRow(screen, "1");
    const age = () => screen.element.querySelector(".quick-draw-card .quick-draw-what")!.textContent;
    const before = age();
    vi.setSystemTime(new Date(130_000));
    set([{ ...claude, attentionAt: 90 }]);
    expect(answerRow(screen, "1")).toBe(row);
    expect(age()).not.toBe(before);
  });

  it("still taps through to the answer after an unchanged refresh", () => {
    const { screen, set, onAnswer } = setup([claude], { p: DIALOG });
    settle();
    const row = answerRow(screen, "3");
    set([claude]);
    row.click();
    expect(onAnswer).toHaveBeenCalledWith("p", "3", "No");
  });

  it("rebuilds when what is shown changes", () => {
    const { screen, set } = setup([claude], { p: DIALOG });
    const row = answerRow(screen, "1");
    set([{ ...claude, message: "Bash: rm -rf build" }]);
    expect(answerRow(screen, "1")).not.toBe(row);
    expect(screen.element.querySelector(".quick-draw-message")!.textContent).toBe("Bash: rm -rf build");
  });
});

describe("the stack of waiting sessions", () => {
  const ask: QueueCardSession = { id: "q", name: "nkrdn", attention: "input", attentionKind: "question", attentionAt: 12, message: "Red or blue?" };
  const waiting = (screen: QuickDrawScreen) =>
    [...screen.element.querySelectorAll<HTMLElement>(".quick-draw-waiting")].map((e) => e.dataset["session"]);

  it("stacks the waiting sessions above the card in hand, the next one nearest", () => {
    const { screen, card } = setup([done, ask, perm]);
    expect(card()!.dataset["session"]).toBe("p");
    // Top to bottom: last in the queue first, the next one just above the card.
    expect(waiting(screen)).toEqual(["d", "q"]);
    const next = screen.element.querySelector<HTMLElement>('.quick-draw-waiting[data-session="q"]')!;
    expect(next.querySelector(".quick-draw-name")!.textContent).toBe("nkrdn");
    expect(next.querySelector(".quick-draw-waiting-message")!.textContent).toBe("Red or blue?");
  });

  it("snaps the next one into the hand when the card is skipped", () => {
    const { screen, card, click } = setup([perm, ask, done]);
    click(".quick-draw-next");
    expect(card()!.dataset["session"]).toBe("q");
    // The skipped one goes to the top of the stack, marked.
    expect(waiting(screen)).toEqual(["p", "d"]);
    const mark = screen.element.querySelector('.quick-draw-waiting[data-session="p"] .quick-draw-mark')!;
    expect(mark.textContent).toBe("skipped");
  });

  it("keeps the card in hand when a more urgent session arrives, stacking the newcomer", () => {
    const { screen, card, set } = setup([done]);
    expect(screen.replyTarget()).toEqual({ id: "d", name: "nkrdn" });
    set([done, perm]);
    expect(card()!.dataset["session"]).toBe("d");
    expect(screen.replyTarget()).toEqual({ id: "d", name: "nkrdn" });
    expect(waiting(screen)).toEqual(["p"]);
  });

  it("deals the most urgent next once the card in hand stops waiting", () => {
    const { card, set } = setup([done]);
    set([done, ask, perm]);
    set([ask, perm]);
    expect(card()!.dataset["session"]).toBe("p");
  });

  it("brings a waiting session to the front when tapped", () => {
    const { screen, card } = setup([perm, ask, done]);
    screen.element.querySelector<HTMLElement>('.quick-draw-waiting[data-session="d"]')!.click();
    expect(card()!.dataset["session"]).toBe("d");
    expect(waiting(screen)).toEqual(["q", "p"]);
  });

  it("marks a session that joins the queue while it shows, for a while", () => {
    const { screen, set } = setup([perm]);
    set([perm, ask]);
    const mark = () => screen.element.querySelector('.quick-draw-waiting[data-session="q"] .quick-draw-mark');
    expect(mark()!.textContent).toBe("new");
    vi.advanceTimersByTime(ARRIVAL_MARK_MS);
    set([perm, ask]);
    expect(mark()).toBeNull();
  });

  it("does not mark the sessions already waiting when it opened", () => {
    const { screen } = setup([perm, ask]);
    expect(screen.element.querySelector(".quick-draw-mark")).toBeNull();
  });
});

describe("a Codex card", () => {
  const CODEX = [
    "  $ printf 'hello' > one.txt",
    "",
    "› 1. Yes, proceed (y)",
    "  2. Yes, and don't ask again for commands that start with `printf` (p)",
    "  3. No, and tell Codex what to do differently (esc)",
    "",
    "  Press enter to confirm or esc to cancel",
  ];
  const codex: QueueCardSession = {
    id: "c", name: "airplai", agent: "codex", attention: "input", attentionKind: "permission",
    attentionAt: 5, message: "Waiting for approval",
  };

  it("shows the command from the screen in place of the bare waiting message", () => {
    const { card } = setup([codex], { c: CODEX });
    expect(card()!.querySelector(".quick-draw-message")!.textContent).toBe("$ printf 'hello' > one.txt");
  });

  it("offers its answers without the keyboard hints, and sends the digit", () => {
    const { screen, onAnswer } = setup([codex], { c: CODEX });
    const labels = [...screen.element.querySelectorAll(".quick-draw-answer .option-label")].map((e) => e.textContent);
    expect(labels).toEqual([
      "Yes, proceed",
      "Yes, and don't ask again for commands that start with `printf`",
      "No, and tell Codex what to do differently",
    ]);
    settle();
    screen.element.querySelector<HTMLElement>('.quick-draw-answer[data-key="1"]')!.click();
    expect(onAnswer).toHaveBeenCalledWith("c", "1", "Yes, proceed (y)");
  });
});

describe("replying to a finished turn from the queue", () => {
  const finished: QueueCardSession = {
    id: "f", name: "padarax", attention: "idle", attentionAt: 3, message: "Tests pass; pushed the branch.",
  };

  function withTarget(initial: QueueCardSession[], screens: Record<string, string[]>) {
    let sessions = initial;
    const onReplyTarget = vi.fn();
    const screen = new QuickDrawScreen({
      getSessions: () => withScreens(sessions, screens),
      onGoTo: vi.fn(),
      onAnswer: vi.fn(),
      onBack: vi.fn(),
      requestRefresh: vi.fn(),
      onReplyTarget,
    });
    screen.render();
    const set = (next: QueueCardSession[]) => {
      sessions = next;
      screen.render();
    };
    return { screen, onReplyTarget, set };
  }

  it("shows the agent's closing message on the card", () => {
    const { screen } = withTarget([finished], { f: ["●  done"] });
    expect(screen.element.querySelector(".quick-draw-message")!.textContent).toBe("Tests pass; pushed the branch.");
  });

  it("takes a typed reply for a finished turn", () => {
    const { screen, onReplyTarget } = withTarget([finished], { f: ["●  done"] });
    expect(screen.replyTarget()).toEqual({ id: "f", name: "padarax" });
    expect(onReplyTarget).toHaveBeenLastCalledWith({ id: "f", name: "padarax" });
  });

  it("takes no typed reply on a dialog, whose letters are its shortcuts", () => {
    const { screen } = withTarget([{ ...perm, agent: "codex" }], { p: DIALOG });
    expect(screen.replyTarget()).toBeNull();
  });

  it("takes a typed reply even for a session this phone has no tab for", () => {
    const { screen } = withTarget([finished], {});
    expect(screen.replyTarget()).toEqual({ id: "f", name: "padarax" });
  });

  it("deals the next card once replied to", () => {
    const { screen } = withTarget([finished, { ...done, attentionAt: 9 }], { f: ["x"] });
    screen.replied("f");
    expect(screen.element.querySelector<HTMLElement>(".quick-draw-card")!.dataset["session"]).toBe("d");
  });

  it("keeps the card while a reply is on its way", () => {
    const { screen } = withTarget([finished, { ...done, attentionAt: 9 }], { f: ["x"] });
    screen.replySending("f");
    const card = screen.element.querySelector<HTMLElement>(".quick-draw-card")!;
    expect(card.dataset["session"]).toBe("f");
    expect(card.querySelector(".quick-draw-mark")!.textContent).toBe("sending");
  });

  it("keeps a card whose reply did not arrive and says why", () => {
    const { screen } = withTarget([finished, { ...done, attentionAt: 9 }], { f: ["x"] });
    screen.replySending("f");
    screen.replyFailed("f", "the session has ended");
    const card = screen.element.querySelector<HTMLElement>(".quick-draw-card")!;
    expect(card.dataset["session"]).toBe("f");
    expect(card.querySelector(".quick-draw-mark")!.textContent).toBe("not sent");
    expect(card.querySelector(".quick-draw-notice")!.textContent).toContain("the session has ended");
    expect(screen.replyTarget()).toEqual({ id: "f", name: "padarax" });
  });

  it("clears the not-sent mark once a retry arrives", () => {
    const { screen } = withTarget([finished, { ...done, attentionAt: 9 }], { f: ["x"] });
    screen.replyFailed("f", "no answer from CADE");
    screen.replied("f");
    expect(screen.element.querySelector(".quick-draw-notice")).toBeNull();
    expect(screen.element.querySelector<HTMLElement>(".quick-draw-card")!.dataset["session"]).toBe("d");
  });

  it("lets the composer own Enter and navigation keys without opening the session", () => {
    const { screen, onGoTo, card } = setup([done, { ...done, id: "next", attentionAt: 9 }]);
    const host = document.createElement("div");
    host.id = "touch-toolbar";
    document.body.append(host, screen.element);
    const sent = vi.fn((text: string) => {
      const target = screen.replyTarget()!;
      expect(target.id).toBe("d");
      expect(text).toBe("hello, keep working");
      screen.replied(target.id);
    });
    const toolbar = new TouchToolbar({
      sendInput: vi.fn(), sendComposed: sent, onCmd: vi.fn(), onFontStep: vi.fn(), onRepaint: vi.fn(),
    });
    toolbar.initialize();
    screen.onShow();
    try {
      // Pick Open using queue navigation, then focus the reply field.
      for (let i = 0; i < 3 && !screen.element.querySelector(".quick-draw-go.selected"); i++) {
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
      }
      expect(screen.element.querySelector(".quick-draw-go.selected")).not.toBeNull();
      const input = host.querySelector("textarea")!;
      input.focus();
      input.value = "hello, keep working";
      for (const key of ["h", "l", " ", "j", "k", "Backspace"]) {
        const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
        input.dispatchEvent(event);
        expect(event.defaultPrevented).toBe(false);
      }
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
      expect(sent).toHaveBeenCalledOnce();
      expect(onGoTo).not.toHaveBeenCalled();
      expect(card()!.dataset["session"]).toBe("next");
      expect(screen.element.isConnected).toBe(true);
    } finally {
      screen.onHide();
      toolbar.dispose();
      screen.element.remove();
      host.remove();
    }
  });

  it("keeps the card being replied to while the reply is typed, even when its session wakes", () => {
    const other = { ...done, id: "o", name: "airplai", attentionAt: 9 };
    const { screen, set } = withTarget([finished, other], {});
    screen.setComposing(true);
    // The session starts working on its own: its wait is over.
    set([{ ...finished, attention: "working", attentionAt: 50 }, other]);
    const card = screen.element.querySelector<HTMLElement>(".quick-draw-card")!;
    expect(card.dataset["session"]).toBe("f");
    expect(card.querySelector(".quick-draw-mark")!.textContent).toBe("working now");
    expect(screen.replyTarget()).toEqual({ id: "f", name: "padarax" });
  });

  it("keeps the card after its reply arrives while the keyboard is still up, for a follow-up", () => {
    // The composer is in use (keyboard up) though its box is empty: the next
    // message is for the session just replied to, not for the next card.
    const other = { ...done, id: "o", name: "airplai", attentionAt: 9 };
    const { screen } = withTarget([finished, other], {});
    screen.setComposing(true);
    screen.replySending("f");
    screen.replied("f");
    expect(screen.element.querySelector<HTMLElement>(".quick-draw-card")!.dataset["session"]).toBe("f");
    expect(screen.replyTarget()).toEqual({ id: "f", name: "padarax" });
    // Keyboard put away: now the next card is dealt.
    screen.setComposing(false);
    expect(screen.element.querySelector<HTMLElement>(".quick-draw-card")!.dataset["session"]).toBe("o");
    expect(screen.replyTarget()).toEqual({ id: "o", name: "airplai" });
  });

  it("keeps the card being replied to when a more urgent session arrives", () => {
    const { screen, set } = withTarget([finished], {});
    screen.setComposing(true);
    set([finished, perm]);
    expect(screen.element.querySelector<HTMLElement>(".quick-draw-card")!.dataset["session"]).toBe("f");
    expect(screen.replyTarget()).toEqual({ id: "f", name: "padarax" });
  });

  it("keeps the card while its reply is on the way and when it fails, even if its session woke", () => {
    const other = { ...done, id: "o", name: "airplai", attentionAt: 9 };
    const { screen, set } = withTarget([finished, other], {});
    screen.setComposing(true);
    screen.replySending("f");
    screen.setComposing(false);
    set([{ ...finished, attention: "working", attentionAt: 50 }, other]);
    expect(screen.replyTarget()).toEqual({ id: "f", name: "padarax" });
    // The refused text goes back in the box, then the refusal is shown.
    screen.setComposing(true);
    screen.replyFailed("f", "no answer from CADE");
    const card = screen.element.querySelector<HTMLElement>(".quick-draw-card")!;
    expect(card.dataset["session"]).toBe("f");
    expect(card.querySelector(".quick-draw-notice")!.textContent).toContain("no answer from CADE");
    expect(screen.replyTarget()).toEqual({ id: "f", name: "padarax" });
    // Sent again from the box, which empties it; this time it gets there.
    screen.replySending("f");
    screen.setComposing(false);
    expect(screen.replyTarget()).toEqual({ id: "f", name: "padarax" });
    screen.replied("f");
    expect(screen.replyTarget()).toEqual({ id: "o", name: "airplai" });
  });

  it("does not hold a card for a refused reply once the box is emptied", () => {
    const other = { ...done, id: "o", name: "airplai", attentionAt: 9 };
    const { screen, set } = withTarget([finished, other], {});
    screen.replySending("f");
    screen.replyFailed("f", "the session has ended");
    set([{ ...finished, attention: "working", attentionAt: 50 }, other]);
    expect(screen.replyTarget()).toEqual({ id: "o", name: "airplai" });
  });

  it("lets the card go once the reply box is empty again", () => {
    const other = { ...done, id: "o", name: "airplai", attentionAt: 9 };
    const { screen, set } = withTarget([finished, other], {});
    screen.setComposing(true);
    set([{ ...finished, attention: "working", attentionAt: 50 }, other]);
    screen.setComposing(false);
    expect(screen.element.querySelector<HTMLElement>(".quick-draw-card")!.dataset["session"]).toBe("o");
    expect(screen.replyTarget()).toEqual({ id: "o", name: "airplai" });
  });

  it("stops taking replies when it is closed", () => {
    const { screen, onReplyTarget } = withTarget([finished], { f: ["x"] });
    screen.onShow();
    screen.onHide();
    expect(screen.replyTarget()).toBeNull();
    expect(onReplyTarget).toHaveBeenLastCalledWith(null);
  });
});

describe("the queue as the phone's home", () => {
  it("lists the other sessions to open when nothing waits", () => {
    const busy: QueueCardSession = { id: "b", name: "nkrdn", attention: "working" };
    const quiet: QueueCardSession = { id: "q", name: "airplai", attention: null };
    const { screen, onGoTo } = setup([busy, quiet]);
    const rows = [...screen.element.querySelectorAll<HTMLElement>(".quick-draw-session")];
    expect(rows.map((r) => [r.dataset["session"], r.querySelector(".quick-draw-status")!.textContent])).toEqual([
      ["b", "\u25cf"],
      ["q", "\u00b7"],
    ]);
    rows[1]!.click();
    expect(onGoTo).toHaveBeenCalledWith("q");
  });

  it("lists the other sessions while something waits too", () => {
    const { screen } = setup([perm, { id: "b", name: "nkrdn", attention: "working" }]);
    expect(screen.element.querySelector<HTMLElement>(".quick-draw-session")!.dataset["session"]).toBe("b");
  });
});

describe("the conversation on the card in hand", () => {
  function withHistory(sessions: QueueCardSession[], connected = true) {
    const onFile = vi.fn();
    const requestMessages = vi.fn(() => connected);
    const screen = new QuickDrawScreen({
      getSessions: () => sessions,
      onGoTo: vi.fn(),
      onAnswer: vi.fn(),
      onBack: vi.fn(),
      requestRefresh: vi.fn(),
      requestMessages,
      onFile,
    });
    screen.render();
    const texts = () =>
      [...screen.element.querySelectorAll<HTMLElement>(".quick-draw-msg")].map((m) => [m.dataset["role"], m.textContent]);
    return { screen, requestMessages, texts, onFile };
  }
  const finished: QueueCardSession = { id: "f", name: "padarax", attention: "idle", attentionAt: 3, message: "Pushed." };
  const asking: QueueCardSession = {
    id: "q", name: "nkrdn", attention: "input", attentionKind: "question", attentionAt: 4, message: "Red or blue?",
  };

  it("renders the agent's replies as markdown, and leaves prompts and tool lines as they are", async () => {
    const { screen } = withHistory([asking]);
    screen.setMessages({
      sessionId: "q", start: 0, total: 3,
      messages: [
        { role: "user", text: "use **bold**" },
        { role: "assistant", text: "Two options:\n\n- **timer** at 03:00\n- `on merge`" },
        { role: "tool", text: "Bash: ls *.md" },
      ],
    });
    await vi.waitFor(() => {
      expect(screen.element.querySelector('.quick-draw-msg[data-role="assistant"] li strong')!.textContent).toBe("timer");
    });
    expect(screen.element.querySelector('.quick-draw-msg[data-role="assistant"] code')!.textContent).toBe("on merge");
    expect(screen.element.querySelector('.quick-draw-msg[data-role="user"]')!.innerHTML).toBe("use **bold**");
    expect(screen.element.querySelector('.quick-draw-msg[data-role="tool"]')!.innerHTML).toBe("Bash: ls *.md");
  });

  it("opens local links and image references on the card's session", async () => {
    const { screen, onFile } = withHistory([{ ...finished,
      message: "[page](docs/a%20b.html#top) ![plot](/project/chart.png) [site](https://example.org/x.html)",
    }]);
    await vi.waitFor(() => expect(screen.element.querySelector(".quick-draw-md.rendered")).toBeTruthy());
    const message = screen.element.querySelector(".quick-draw-md")!;
    expect(message.querySelector("img")).toBeNull();
    message.querySelectorAll<HTMLAnchorElement>("a:not([target])").forEach((button) => button.click());
    expect(onFile.mock.calls).toEqual([["f", "docs/a b.html"], ["f", "/project/chart.png"]]);
    expect(message.querySelector("a[target=_blank]")?.getAttribute("href")).toBe("https://example.org/x.html");
  });

  it("links paths in history without treating code examples or identifiers as files", async () => {
    const { screen, onFile } = withHistory([asking]);
    screen.setMessages({
      sessionId: "q", start: 0, total: 1,
      messages: [{ role: "assistant", text: "See docs/a.md:42 and `shot.png` in `Room.enter`.\n\n    docs/example.html" }],
    });
    await vi.waitFor(() => expect(screen.element.querySelector(".quick-draw-msg.rendered")).toBeTruthy());
    screen.element.querySelectorAll<HTMLElement>("a, .chat-file-link").forEach((link) => link.click());
    expect(onFile.mock.calls).toEqual([["q", "docs/a.md"], ["q", "shot.png"]]);
  });

  it("renders a finished turn's closing reply as markdown", async () => {
    const { screen } = withHistory([{ ...finished, message: "## Done\n\nTests pass." }]);
    await vi.waitFor(() => {
      expect(screen.element.querySelector(".quick-draw-message h2")!.textContent).toBe("Done");
    });
  });

  it("keeps the markdown when a refresh changes nothing", async () => {
    const { screen } = withHistory([{ ...finished, message: "**Pushed.**" }]);
    await vi.waitFor(() => expect(screen.element.querySelector(".quick-draw-message strong")).not.toBeNull());
    screen.render();
    expect(screen.element.querySelector(".quick-draw-message strong")!.textContent).toBe("Pushed.");
  });

  it("does not let HTML in an agent's text run", async () => {
    const { screen } = withHistory([
      { ...finished, message: 'Look: <img src="x" onerror="window.__ran = 1"><script>window.__ran = 2</script> **done**' },
    ]);
    await vi.waitFor(() => expect(screen.element.querySelector(".quick-draw-message strong")).not.toBeNull());
    const html = screen.element.querySelector(".quick-draw-message")!.innerHTML;
    expect(html).not.toMatch(/onerror|<script/i);
    expect((window as unknown as { __ran?: number }).__ran).toBeUndefined();
  });

  it("asks for the latest messages of the card dealt", () => {
    const { requestMessages } = withHistory([finished]);
    expect(requestMessages).toHaveBeenCalledWith("f", expect.any(Symbol));
  });

  it("shows the messages leading to the wait, the question still asked last", () => {
    const { screen, texts } = withHistory([asking]);
    screen.setMessages({
      sessionId: "q", start: 0, total: 2,
      messages: [{ role: "user", text: "pick a colour" }, { role: "assistant", text: "Which one suits the map?" }],
    });
    expect(texts()).toEqual([["user", "pick a colour"], ["assistant", "Which one suits the map?"]]);
    const scroll = screen.element.querySelector(".quick-draw-scroll")!;
    expect(scroll.lastElementChild!.textContent).toBe("Red or blue?");
  });

  it("says the tool call asked about once, as the ask", () => {
    const { screen, texts } = withHistory([{ ...asking, message: "Bash: ls" }]);
    screen.setMessages({
      sessionId: "q", start: 0, total: 2,
      messages: [{ role: "assistant", text: "Listing." }, { role: "tool", text: "Bash: ls" }],
    });
    expect(texts()).toEqual([["assistant", "Listing."]]);
    expect(screen.element.querySelector(".quick-draw-message")!.textContent).toBe("Bash: ls");
  });

  it("does not repeat a finished turn's closing message under its history", () => {
    const { screen } = withHistory([finished]);
    expect(screen.element.querySelector(".quick-draw-message")!.textContent).toBe("Pushed.");
    screen.setMessages({ sessionId: "f", start: 0, total: 1, messages: [{ role: "assistant", text: "Pushed." }] });
    expect(screen.element.querySelector(".quick-draw-message")).toBeNull();
  });

  it("serves a scroll to the top before another slow refresh", () => {
    const { screen, requestMessages } = withHistory([asking]);
    const page = { sessionId: "q", start: 33, total: 53, messages: [{ role: "assistant" as const, text: "late" }] };
    screen.setMessages(page);
    vi.advanceTimersByTime(FOCUS_REFRESH_MS);
    screen.render();
    screen.element.querySelector(".quick-draw-scroll")!.dispatchEvent(new Event("scroll"));
    vi.advanceTimersByTime(FOCUS_REFRESH_MS + 200);
    screen.setMessages(page);
    expect(requestMessages).toHaveBeenLastCalledWith("q", expect.any(Symbol), 33);
  });

  it("stops fetching when a slow response arrives after disposal", () => {
    const { screen, requestMessages } = withHistory([asking]);
    screen.dispose();
    vi.advanceTimersByTime(FOCUS_REFRESH_MS + 200);
    screen.setMessages({ sessionId: "q", start: 33, total: 53, messages: [{ role: "assistant", text: "late" }] });
    expect(requestMessages).toHaveBeenCalledTimes(1);
  });

  it("puts an earlier page in front, and asks for it only once", () => {
    const { screen, requestMessages, texts } = withHistory([finished]);
    screen.setMessages({ sessionId: "f", start: 20, total: 40, messages: [{ role: "assistant", text: "late" }] });
    expect(screen.element.querySelector(".quick-draw-earlier")!.textContent).toBe("scroll up for earlier");
    const scroll = screen.element.querySelector<HTMLElement>(".quick-draw-scroll")!;
    scroll.dispatchEvent(new Event("scroll"));
    scroll.dispatchEvent(new Event("scroll"));
    expect(requestMessages).toHaveBeenLastCalledWith("f", expect.any(Symbol), 20);
    expect(requestMessages).toHaveBeenCalledTimes(2);
    screen.setMessages({ sessionId: "f", start: 0, total: 40, messages: [{ role: "user", text: "early" }] });
    expect(texts()).toEqual([["user", "early"], ["assistant", "late"]]);
  });

  it("drops the conversation held when the session starts a new one", () => {
    // After /clear the latest page starts again from nothing; taken for an
    // earlier page it was put in front of the conversation that was cleared.
    const { screen, texts } = withHistory([finished]);
    screen.setMessages({ sessionId: "f", start: 20, total: 40, messages: [{ role: "assistant", text: "old" }] });
    screen.setMessages({ sessionId: "f", start: 0, total: 1, messages: [{ role: "user", text: "fresh" }] });
    expect(texts()).toEqual([["user", "fresh"]]);
    expect(screen.element.querySelector(".quick-draw-earlier")).toBeNull();
    screen.setMessages({ sessionId: "f", start: 0, total: 0, messages: [] });
    expect(texts()).toEqual([]);
  });

  it("asks again on the next redraw when the request could not be sent", () => {
    const { screen, requestMessages } = withHistory([finished], false);
    screen.render();
    expect(requestMessages).toHaveBeenCalledTimes(2);
  });

  it("asks again when the session starts a new wait", () => {
    const sessions = [finished];
    const { screen, requestMessages } = withHistory(sessions);
    sessions[0] = { ...finished, attentionAt: 9 };
    screen.render();
    expect(requestMessages).toHaveBeenCalledTimes(2);
  });
});

describe("a session opened on its own", () => {
  function focused(initial: QueueCardSession[], id: string, screens: Record<string, string[]> = {}) {
    let sessions = initial;
    const requestMessages = vi.fn(() => true);
    const onTerminal = vi.fn();
    const onBack = vi.fn();
    const onAnswer = vi.fn();
    const onEnd = vi.fn();
    const screen = new QuickDrawScreen(
      {
        getSessions: () => withScreens(sessions, screens),
        onGoTo: vi.fn(),
        onAnswer,
        onBack,
        onTerminal,
        onEnd,
        requestRefresh: vi.fn(),
        requestMessages,
      },
      { focus: id },
    );
    screen.render();
    const set = (next: QueueCardSession[]) => {
      sessions = next;
      screen.render();
    };
    const card = () => screen.element.querySelector<HTMLElement>(".quick-draw-card");
    return { screen, set, card, requestMessages, onTerminal, onBack, onAnswer, onEnd };
  }
  const working: QueueCardSession = { id: "w", name: "nkrdn", attention: "working", attentionAt: 5 };

  it("says on the card what the session is doing and which agent it runs", () => {
    const { card } = focused([{ ...working, agent: "codex" }], "w");
    expect(card()!.querySelector(".quick-draw-name")!.textContent).toBe("working · Codex");
  });

  it("ends the session on a second tap of [end], and not on the first", () => {
    const { screen, onEnd } = focused([working], "w");
    const end = () => screen.element.querySelector<HTMLElement>(".quick-draw-end")!;
    end().click();
    expect(onEnd).not.toHaveBeenCalled();
    expect(end().textContent).toBe("[end it?]");
    end().click();
    expect(onEnd).toHaveBeenCalledWith("w");
  });

  it("says why when ending did not go through", () => {
    const { screen } = focused([working], "w");
    screen.endFailed("the phone could not reach CADE");
    const header = screen.element.querySelector<HTMLElement>(".mobile-screen-header")!;
    expect(header.hidden).toBe(false);
    expect(header.textContent).toBe("not ended: the phone could not reach CADE");
    screen.element.querySelector<HTMLElement>(".quick-draw-end")!.click();
    expect(header.hidden).toBe(true);
  });

  it("disarms [end] when the second tap does not come", () => {
    const { screen, onEnd } = focused([working], "w");
    const end = () => screen.element.querySelector<HTMLElement>(".quick-draw-end")!;
    end().click();
    vi.advanceTimersByTime(10_000);
    expect(end().textContent).toBe("[end]");
    end().click();
    expect(onEnd).not.toHaveBeenCalled();
  });

  it("says a session just started is starting, not ended, until the backend lists it", () => {
    const { screen, card, set } = focused([], "new");
    expect(screen.element.querySelector(".quick-draw-empty")!.textContent).toBe("starting…");
    set([{ id: "new", name: "cade", attention: null, attentionAt: 0 }]);
    expect(card()!.dataset["session"]).toBe("new");
    set([]);
    expect(screen.element.querySelector(".quick-draw-empty")).toBeNull();
    expect(card()!.dataset["session"]).toBe("new");
  });

  it("shows its conversation whatever it is doing, with no queue around it", () => {
    const { screen, card } = focused([working, perm, done], "w");
    expect(card()!.dataset["session"]).toBe("w");
    expect(card()!.querySelector(".quick-draw-status")!.getAttribute("data-state")).toBe("working");
    expect(screen.element.querySelector(".quick-draw-waiting")).toBeNull();
    const dock = [...screen.element.querySelectorAll(".quick-draw-dock .option-label")].map((e) => e.textContent);
    expect(dock).toEqual(["[terminal]", "[end]", "[queue]"]);
  });

  it("takes a prompt while working or finished, but not while a dialog is up", () => {
    const { screen, set } = focused([working], "w", { w: DIALOG });
    expect(screen.replyTarget()).toEqual({ id: "w", name: "nkrdn" });
    set([{ ...working, attention: "idle", attentionAt: 9 }]);
    expect(screen.replyTarget()).toEqual({ id: "w", name: "nkrdn" });
    set([{ ...working, attention: "input", attentionKind: "permission", attentionAt: 12, agent: "claude-code" }]);
    expect(screen.replyTarget()).toBeNull();
    expect(answers(screen)).toEqual([["1", "Yes"], ["2", "Yes, and switch to auto mode"], ["3", "No"]]);
  });

  it("stays on its session when others start waiting", () => {
    const { card, set } = focused([working], "w");
    set([working, perm, done]);
    expect(card()!.dataset["session"]).toBe("w");
  });

  it("keeps fetching the latest messages and adds them after the ones already loaded", () => {
    vi.setSystemTime(new Date(1_000_000));
    const { screen, requestMessages } = focused([working], "w");
    expect(requestMessages).toHaveBeenCalledTimes(1);
    screen.setMessages({ sessionId: "w", start: 10, total: 12, messages: [{ role: "user", text: "a" }, { role: "assistant", text: "b" }] });
    screen.setMessages({ sessionId: "w", start: 8, total: 12, messages: [{ role: "user", text: "early" }, { role: "assistant", text: "earlier" }] });
    vi.setSystemTime(new Date(1_000_000 + FOCUS_REFRESH_MS));
    screen.render();
    expect(requestMessages).toHaveBeenCalledTimes(2);
    expect(requestMessages).toHaveBeenLastCalledWith("w", expect.any(Symbol));
    screen.setMessages({ sessionId: "w", start: 11, total: 13, messages: [{ role: "assistant", text: "b" }, { role: "assistant", text: "c" }] });
    const texts = [...screen.element.querySelectorAll<HTMLElement>(".quick-draw-msg")].map((m) => m.textContent);
    expect(texts).toEqual(["early", "earlier", "a", "b", "c"]);
  });

  it("asks again after a page could not be fetched", () => {
    const { screen, requestMessages } = focused([working], "w");
    screen.messagesFailed("w");
    screen.render();
    expect(requestMessages).toHaveBeenCalledTimes(2);
  });

  it("opens the raw terminal, or goes back to the queue", () => {
    const { screen, onTerminal, onBack } = focused([working], "w");
    screen.element.querySelector<HTMLElement>(".quick-draw-terminal")!.click();
    expect(onTerminal).toHaveBeenCalledWith("w");
    screen.element.querySelector<HTMLElement>(".quick-draw-back")!.click();
    expect(onBack).toHaveBeenCalled();
  });

  it("answers a dialog the same way a queue card does", () => {
    const { screen, onAnswer } = focused([{ ...claude, id: "w" }], "w", { w: DIALOG });
    settle();
    answerRow(screen, "3").click();
    expect(onAnswer).toHaveBeenCalledWith("w", "3", "No");
  });
});

describe("tool calls in a conversation", () => {
  function shown(messages: import("./quick-draw-screen").HistoryMessage[]) {
    const s: QueueCardSession = { id: "w", name: "nkrdn", attention: "working", attentionAt: 5 };
    const screen = new QuickDrawScreen(
      { getSessions: () => [s], onGoTo: vi.fn(), onAnswer: vi.fn(), onBack: vi.fn(), requestRefresh: vi.fn(), requestMessages: () => true },
      { focus: "w" },
    );
    screen.render();
    screen.setMessages({ sessionId: "w", start: 0, total: messages.length, messages });
    return screen;
  }
  const tool = (t: Partial<NonNullable<import("./quick-draw-screen").HistoryMessage["tool"]>>) => ({
    role: "tool" as const,
    text: t.title ?? "",
    tool: { name: "Bash", title: "", detail: null, command: null, status: "ok" as const, output: null, diff: null, todos: null, ...t },
  });

  it("shows each call as a row: its status, the command, and what it is for", () => {
    const screen = shown([tool({ title: "npm test", command: "npm test", detail: "Run the tests", status: "error", output: "1 failed" })]);
    const row = screen.element.querySelector<HTMLElement>(".quick-draw-tool")!;
    expect(row.dataset["status"]).toBe("error");
    expect(row.querySelector(".quick-draw-tool-status")!.textContent).toBe("✗");
    expect(row.querySelector(".quick-draw-tool-name")!.textContent).toBe("$");
    expect(row.querySelector(".quick-draw-tool-title")!.textContent).toBe("npm test");
    expect(row.querySelector(".quick-draw-tool-detail")!.textContent).toBe("Run the tests");
  });

  it("opens a call's output on a tap, and keeps it open when the conversation grows", () => {
    const first = tool({ title: "npm test", command: "npm test", output: "12 passed" });
    const screen = shown([first]);
    const row = () => screen.element.querySelector<HTMLElement>(".quick-draw-tool")!;
    expect(row().classList.contains("open")).toBe(false);
    row().querySelector<HTMLElement>(".quick-draw-tool-head")!.click();
    expect(row().classList.contains("open")).toBe(true);
    expect(row().querySelector(".quick-draw-tool-output")!.textContent).toBe("12 passed");
    screen.setMessages({ sessionId: "w", start: 0, total: 2, messages: [first, { role: "assistant", text: "All green." }] });
    expect(row().classList.contains("open")).toBe(true);
  });

  it("shows an edit's diff with its lines marked, and counts them on the row", () => {
    const screen = shown([tool({ name: "Edit", title: "/p/a.py", diff: "@@ -1,2 +1,2 @@\n x = 1\n-y = 2\n+y = 3" })]);
    const row = screen.element.querySelector<HTMLElement>(".quick-draw-tool")!;
    expect(row.querySelector(".quick-draw-tool-name")!.textContent).toBe("Edit");
    expect(row.querySelector(".quick-draw-tool-meta")!.textContent).toBe("+1 −1");
    const kinds = [...row.querySelectorAll<HTMLElement>(".quick-draw-diff-line")].map((l) => l.dataset["line"]);
    expect(kinds).toEqual(["hunk", "same", "del", "add"]);
  });

  it("lists a todo list's items with their state, without a tap", () => {
    const screen = shown([tool({ name: "TodoWrite", title: "1/2 done", todos: [
      { text: "Read the test", status: "completed" },
      { text: "Fix it", status: "in_progress" },
    ] })]);
    const items = [...screen.element.querySelectorAll<HTMLElement>(".quick-draw-todo")];
    expect(items.map((i) => [i.dataset["status"], i.textContent])).toEqual([
      ["completed", "☑ Read the test"],
      ["in_progress", "◐ Fix it"],
    ]);
  });

  it("shows a call still running as running", () => {
    const screen = shown([tool({ title: "sleep 60", status: "running" })]);
    expect(screen.element.querySelector<HTMLElement>(".quick-draw-tool")!.dataset["status"]).toBe("running");
  });

  it("sets an agent's notes while it works apart from its replies", () => {
    const screen = shown([
      { role: "assistant", text: "Checking the folder.", phase: "commentary" },
      { role: "assistant", text: "Done.", phase: "final_answer" },
    ]);
    const msgs = [...screen.element.querySelectorAll<HTMLElement>('.quick-draw-msg[data-role="assistant"]')];
    expect(msgs.map((m) => m.dataset["phase"] ?? null)).toEqual(["commentary", null]);
  });
});

describe("a question Codex asked in the conversation", () => {
  // Codex's question tool prints the questions and retitles the terminal as
  // for an approval, with no dialog on screen (Codex 0.175, 11 December 2026).
  const waiting: QueueCardSession = {
    id: "q", name: "airplai", agent: "codex", attention: "input", attentionKind: "permission",
    attentionAt: 7, message: "Waiting for approval",
  };
  const codexScreen = ["? Which colour?", "  • Red", "  • Green", "", "› Ask Codex to do anything", "  ← for agents · ? for shortcuts"];

  function asking(questions: { title: string; options: string[] }[], lines = codexScreen) {
    const onReply = vi.fn();
    const onReplyTarget = vi.fn();
    const screen = new QuickDrawScreen({
      getSessions: () => [{ ...waiting, screen: lines }],
      onGoTo: vi.fn(),
      onAnswer: vi.fn(),
      onBack: vi.fn(),
      requestRefresh: vi.fn(),
      requestMessages: () => true,
      onReply,
      onReplyTarget,
    });
    screen.render();
    screen.setMessages({
      sessionId: "q", start: 0, total: 2,
      messages: [{ role: "user", text: "pick" }, { role: "assistant", text: "Which colour?\n- Red\n- Green", questions }],
    });
    return { screen, onReply, onReplyTarget };
  }

  it("offers one question's choices as answers, sent as a prompt", () => {
    const { screen, onReply } = asking([{ title: "Which colour?", options: ["Red", "Green"] }]);
    const choices = [...screen.element.querySelectorAll<HTMLElement>(".quick-draw-choice")];
    expect(choices.map((c) => c.dataset["choice"])).toEqual(["Red", "Green"]);
    settle();
    choices[1]!.click();
    expect(onReply).toHaveBeenCalledWith("q", "Green");
  });

  it("takes a typed answer and does not quote the terminal", () => {
    const { screen, onReplyTarget } = asking([{ title: "Which colour?", options: [] }, { title: "Which size?", options: ["S", "L"] }]);
    expect(onReplyTarget).toHaveBeenLastCalledWith({ id: "q", name: "airplai" });
    expect(screen.element.querySelector(".quick-draw-screen")).toBeNull();
    // Several questions need an answer each: no one tap covers them.
    expect(screen.element.querySelector(".quick-draw-choice")).toBeNull();
  });

  it("leaves a dialog on screen to its own keys", () => {
    const dialog = ["Would you like to run the following command?", "› 1. Yes, proceed (y)", "  2. No (esc)", "", "  Press enter to confirm or esc to cancel"];
    const { screen, onReplyTarget } = asking([{ title: "Which colour?", options: ["Red"] }], dialog);
    expect(screen.element.querySelector(".quick-draw-choice")).toBeNull();
    expect(onReplyTarget).not.toHaveBeenCalledWith({ id: "q", name: "airplai" });
    expect(screen.element.querySelectorAll(".quick-draw-answer")).toHaveLength(2);
  });
});

describe("a question Codex queued while it carries on working", () => {
  // Codex 0.179 queues what its question tool asks and keeps working; the
  // questions are back in the conversation, under whatever it did since.
  // Screens drawn in a scratch session on 19 Dec 2026.
  const waiting: QueueCardSession = {
    id: "q", name: "airplai", agent: "codex", attention: "input", attentionKind: "permission",
    attentionAt: 7, message: "Waiting for approval",
  };
  const queuedScreen = (count: string) => [
    "    ▸ Running sleep 45",
    "",
    "• Working (21s • esc to interrupt) · 1 background terminal running",
    "",
    "• Queued follow-up inputs",
    `  ? ${count} · 12s`,
    "    shift+← to answer",
    "",
    "› Ask Codex to do anything",
  ];
  const colour = { title: "Which colour?", options: ["Red", "Green"] };
  const size = { title: "Which size?", options: ["S", "L"] };
  const name = { title: "What name?", options: [] };
  const working: HistoryMessage = {
    role: "tool", text: "sleep 45",
    tool: { name: "exec", title: "sleep 45", detail: null, command: "sleep 45", status: "running", output: null, diff: null, todos: null },
  };

  function card(messages: HistoryMessage[], lines: string[]) {
    const onReply = vi.fn();
    const onReplyTarget = vi.fn();
    const screen = new QuickDrawScreen({
      getSessions: () => [{ ...waiting, screen: lines }],
      onGoTo: vi.fn(),
      onAnswer: vi.fn(),
      onBack: vi.fn(),
      requestRefresh: vi.fn(),
      requestMessages: () => true,
      onReply,
      onReplyTarget,
    });
    screen.render();
    screen.setMessages({ sessionId: "q", start: 0, total: messages.length, messages });
    return { screen, onReply, onReplyTarget };
  }

  it("disables cached choices on wake and after a failed refresh without a screen", () => {
    const screen = new QuickDrawScreen({
      getSessions: () => [{ ...waiting, attention: "working" }], onGoTo: vi.fn(), onAnswer: vi.fn(),
      onBack: vi.fn(), requestRefresh: vi.fn(), requestMessages: () => true, onReply: vi.fn(),
    }, { focus: "q" });
    screen.render();
    const page = { sessionId: "q", start: 52, total: 53, messages: [working] };
    screen.setMessages({ ...page, queuedQuestions: [colour] });
    const choice = () => screen.element.querySelector(".quick-draw-choice")?.textContent;
    expect(choice()).toContain("Red");
    vi.advanceTimersByTime(3600000);
    screen.render();
    expect(choice()).toBeUndefined();
    screen.messagesFailed("q");
    screen.render();
    expect(choice()).toBeUndefined();
    vi.advanceTimersByTime(FOCUS_REFRESH_MS);
    screen.render();
    screen.setMessages({ ...page, queuedQuestions: [size] });
    expect(choice()).toContain("S");
    vi.advanceTimersByTime(FOCUS_REFRESH_MS);
    screen.render();
    screen.messagesFailed("q");
    expect(choice()).toBeUndefined();
  });

  it("hides stale answers when the desktop advances before a focused refresh succeeds", () => {
    let session = { ...waiting, screen: queuedScreen("2 questions") };
    const screen = new QuickDrawScreen({
      getSessions: () => [session], onGoTo: vi.fn(), onAnswer: vi.fn(), onBack: vi.fn(),
      requestRefresh: vi.fn(), requestMessages: () => true, onReply: vi.fn(),
    }, { focus: "q" });
    const page = { sessionId: "q", start: 0, total: 1,
      messages: [{ role: "assistant" as const, text: colour.title, questions: [colour] }] };
    screen.render();
    screen.setMessages({ ...page, queuedQuestions: [colour, size] });
    const choice = () => screen.element.querySelector(".quick-draw-choice")?.textContent;
    expect(choice()).toContain("Red");
    session = { ...session, screen: ["  2 of 2", "Which size?", "enter submit  ^] skip"] };
    vi.advanceTimersByTime(FOCUS_REFRESH_MS);
    screen.render();
    expect(choice()).toBeUndefined();
    screen.messagesFailed("q");
    screen.render();
    expect(choice()).toBeUndefined();
    screen.setMessages({ ...page, queuedQuestions: [size] });
    expect(choice()).toContain("S");
    session = { ...session, attentionAt: 24, screen: queuedScreen("1 question") };
    screen.render();
    expect(choice()).toBeUndefined();
  });

  it("ignores a delayed history page and failure from the previous wait", () => {
    let session = { ...waiting, screen: queuedScreen("1 question") };
    const requests: symbol[] = [];
    const screen = new QuickDrawScreen({
      getSessions: () => [session], onGoTo: vi.fn(), onAnswer: vi.fn(), onBack: vi.fn(),
      requestRefresh: vi.fn(), requestMessages: (_id, token) => { requests.push(token); return true; },
      onReply: vi.fn(),
    });
    const page = { sessionId: "q", start: 52, total: 53, messages: [working] };
    screen.render();
    screen.setMessages({ ...page, queuedQuestions: [colour] }, requests[0]);
    vi.advanceTimersByTime(FOCUS_REFRESH_MS);
    screen.render();
    screen.replySending("q");
    screen.replied("q");
    session = { ...session, attentionAt: 22 };
    screen.render();
    expect(requests).toHaveLength(3);
    screen.messagesFailed("q", requests[1]);
    screen.setMessages({ ...page, queuedQuestions: [size] }, requests[2]);
    screen.setMessages({ ...page, queuedQuestions: [colour] }, requests[1]);
    expect(screen.element.querySelector(".quick-draw-choice")?.textContent).toContain("S");
  });

  it.each([true, false])("retires submitted choices until the next refresh (focus %s)", (focus) => {
    let session: QueueCardSession = { ...waiting, screen: queuedScreen("1 question") };
    const screen = new QuickDrawScreen({
      getSessions: () => [session], onGoTo: vi.fn(), onAnswer: vi.fn(), onBack: vi.fn(),
      requestRefresh: vi.fn(), requestMessages: () => true, onReply: vi.fn(),
    }, focus ? { focus: "q" } : {});
    screen.render();
    const page = { sessionId: "q", start: 52, total: 53, messages: [working] };
    screen.setMessages({ ...page, queuedQuestions: [colour] });
    const choices = () => screen.element.querySelector(".quick-draw-choice");
    expect(choices()).not.toBeNull();
    screen.setComposing(true);
    vi.advanceTimersByTime(FOCUS_REFRESH_MS);
    screen.render();
    screen.replySending("q");
    expect(choices()).toBeNull();
    session = { ...waiting, attention: "working" };
    screen.replied("q");
    expect(choices()).toBeNull();
    // The refresh started before submission and still shows the old queue.
    screen.setMessages({ ...page, queuedQuestions: [colour] });
    expect(choices()).toBeNull();
    vi.advanceTimersByTime(FOCUS_REFRESH_MS);
    screen.render();
    screen.setMessages({ ...page, queuedQuestions: [size] });
    expect(choices()?.textContent).toContain("S");
  });

  it("uses the live queue while the working session listing omits its screen", () => {
    expect(queuedQuestions([working], null, [colour])).toEqual([colour]);
    expect(queuedQuestions([working], queuedScreen("1 question"), [colour, size])).toBeNull();
    expect(queuedQuestions([working], null, [])).toBeNull();
    expect(queuedQuestions([working], ["enter to confirm"], [colour])).toBeNull();
  });

  it("shows a queued question outside the loaded page after reconnecting", () => {
    const { screen, onReply } = card([working], queuedScreen("1 question"));
    screen.setMessages({ sessionId: "q", start: 52, total: 53, messages: [working], queuedQuestions: [colour] });
    expect(screen.element.querySelector(".quick-draw-message")?.textContent).toBe(colour.title);
    expect(screen.replyTarget()?.id).toBe("q");
    screen.setMessages({ sessionId: "q", start: 51, total: 53, messages: [working] });
    settle();
    screen.element.querySelector<HTMLElement>('[data-choice="Green"]')!.click();
    expect(onReply).toHaveBeenCalledWith("q", "Green", colour.options);
    screen.setMessages({ sessionId: "q", start: 53, total: 54, messages: [working], queuedQuestions: [] });
    expect(screen.element.querySelector(".quick-draw-choice")).toBeNull();
  });

  it("finds the question under the work done since it was asked", () => {
    const messages: HistoryMessage[] = [{ role: "assistant", text: "Which colour?", questions: [colour] }, working];
    expect(queuedQuestions(messages, queuedScreen("1 question"))).toEqual([colour]);
    // The conversation no longer ends on the question, so nothing else finds it.
    expect(openQuestions(messages, queuedScreen("1 question"))).toBeNull();
    expect(queuedQuestions(messages, ["› Ask Codex to do anything"])).toBeNull();
    expect(queuedQuestions(messages, null)).toBeNull();
  });

  it("offers its choices, takes a typed answer and says it is a question", () => {
    const { screen, onReply, onReplyTarget } = card(
      [{ role: "assistant", text: "Which colour?", questions: [colour] }, working],
      queuedScreen("1 question"),
    );
    expect(screen.element.querySelector(".quick-draw-message")?.textContent).toBe("Which colour?");
    expect(screen.element.querySelector(".quick-draw-card .quick-draw-status")?.getAttribute("title")).toBe("has a question");
    expect(screen.element.querySelector(".quick-draw-screen")).toBeNull();
    expect(onReplyTarget).toHaveBeenLastCalledWith({ id: "q", name: "airplai" });
    const choices = [...screen.element.querySelectorAll<HTMLElement>(".quick-draw-choice")];
    expect(choices.map((c) => c.dataset["choice"])).toEqual(["Red", "Green"]);
    settle();
    choices[0]!.click();
    expect(onReply).toHaveBeenCalledWith("q", "Red");
  });

  it("deals several questions one at a time, the first unanswered first", () => {
    const asked: HistoryMessage = { role: "assistant", text: "Two things", questions: [colour, size] };
    const first = card([asked, working], queuedScreen("2 questions"));
    expect(first.screen.element.querySelector(".quick-draw-message")?.textContent).toBe("Which colour?");
    expect([...first.screen.element.querySelectorAll<HTMLElement>(".quick-draw-choice")].map((c) => c.dataset["choice"])).toEqual(["Red", "Green"]);

    const answered: HistoryMessage = { role: "user", text: "Green", answers: ["Which colour?"] };
    expect(queuedQuestions([asked, working, answered], queuedScreen("1 question"))).toEqual([size]);
  });

  it("leaves out questions asked earlier that the queue no longer holds", () => {
    const messages: HistoryMessage[] = [
      { role: "assistant", text: "Which colour?", questions: [colour] },
      { role: "user", text: "never mind that, carry on" },
      { role: "assistant", text: "What name?", questions: [name] },
      working,
    ];
    expect(queuedQuestions(messages, queuedScreen("1 question"))).toEqual([name]);
  });

  it("reads the open answerer's place among the questions", () => {
    const asked: HistoryMessage = { role: "assistant", text: "Three things", questions: [colour, size, name] };
    const answerer = (place: string[]) => [
      "• Queued follow-up inputs", "", ...place, "  Which size?", "", "  › 1. S", "    2. L", "    3. Other", "",
      "  enter submit   ^] skip   shift+→ main prompt   shift+← next question",
    ];
    expect(queuedQuestions([asked, working], answerer(["  2 of 3"]))).toEqual([size, name]);
    expect(queuedQuestions([asked, working], answerer([]))).toEqual([name]);
  });
});

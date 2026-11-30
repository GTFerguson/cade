import { describe, expect, it } from "vitest";
import { answerText, answerTone, cardKind, drawQueue, promptCommand, promptOptions, queueSummary, screenTail, type QueueSession } from "./quick-draw";

const s = (id: string, over: Partial<QueueSession> = {}): QueueSession => ({ id, ...over });

describe("the card a session gets", () => {
  it("is a permission card only when the agent said it wants permission", () => {
    expect(cardKind(s("a", { attention: "input", attentionKind: "permission" }))).toBe("permission");
    expect(cardKind(s("a", { attention: "input", attentionKind: "question" }))).toBe("question");
  });

  it("is a question when a waiting agent did not say what it wants", () => {
    expect(cardKind(s("a", { attention: "input" }))).toBe("question");
    expect(cardKind(s("a", { attention: "input", attentionKind: null }))).toBe("question");
  });

  it("is a finished card for a finished turn, and none for a working or quiet session", () => {
    expect(cardKind(s("a", { attention: "idle" }))).toBe("finished");
    expect(cardKind(s("a", { attention: "working" }))).toBeNull();
    expect(cardKind(s("a", { attention: null }))).toBeNull();
    expect(cardKind(s("a"))).toBeNull();
  });
});

describe("the quick-draw queue", () => {
  it("deals permission prompts, then questions, then finished turns", () => {
    const queue = drawQueue([
      s("done", { attention: "idle", attentionAt: 1 }),
      s("ask", { attention: "input", attentionKind: "question", attentionAt: 2 }),
      s("busy", { attention: "working", attentionAt: 0 }),
      s("perm", { attention: "input", attentionKind: "permission", attentionAt: 3 }),
    ]);
    expect(queue.map((c) => [c.session.id, c.kind])).toEqual([
      ["perm", "permission"],
      ["ask", "question"],
      ["done", "finished"],
    ]);
  });

  it("deals the longest waiting first within a kind", () => {
    const queue = drawQueue([
      s("new", { attention: "input", attentionKind: "permission", attentionAt: 30 }),
      s("old", { attention: "input", attentionKind: "permission", attentionAt: 10 }),
      s("mid", { attention: "input", attentionKind: "permission", attentionAt: 20 }),
    ]);
    expect(queue.map((c) => c.session.id)).toEqual(["old", "mid", "new"]);
  });

  it("is empty when nothing wants the user", () => {
    expect(drawQueue([s("a", { attention: "working" }), s("b")])).toEqual([]);
  });
});

describe("the bottom of an agent's screen", () => {
  it("ends at the last row with text and keeps the rows above it", () => {
    expect(screenTail(["a", "b", "c", "", "  "], 2)).toEqual(["b", "c"]);
  });

  it("keeps everything when the screen is short, and nothing when it is blank", () => {
    expect(screenTail(["a", "b"], 5)).toEqual(["a", "b"]);
    expect(screenTail(["", ""], 5)).toEqual([]);
  });

  it("drops trailing spaces from each row", () => {
    expect(screenTail(["❯ 1. Yes   "])).toEqual(["❯ 1. Yes"]);
  });
});

describe("the queue's size in words", () => {
  it("counts blocked and finished apart", () => {
    expect(queueSummary(["permission", "question", "finished"])).toBe("2 blocked · 1 finished");
    expect(queueSummary(["finished"])).toBe("1 finished");
    expect(queueSummary([])).toBe("nothing waiting");
  });
});

// Screens as Claude Code 2.1.332 drew them in a scratch session, 27 Nov 2026.
const PERMISSION_SCREEN = [
  " touch probe-four.txt",
  "╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
  " Do you want to proceed?",
  " ❯ 1. Yes",
  "   2. Yes, and always allow access to",
  "      /tmp/cc-probe from this",
  "      project",
  "   3. Yes, and switch to auto mode · auto mode handles these prompts for you",
  "   4. No",
  "",
  " Esc to cancel · Tab to amend",
];
const QUESTION_SCREEN = [
  " ☐ Colour",
  "",
  "Red or blue?",
  "",
  "❯ 1. Red",
  "     Choose red",
  "  2. Blue",
  "     Choose blue",
  "  3. Type something.",
  "────────────────────────────────────────",
  "  4. Chat about this",
  "",
  "Enter to select · ↑/↓ to navigate · Esc to cancel",
];

describe("the options of the dialog on screen", () => {
  it("reads a permission dialog's options and keys, wrapped lines included", () => {
    const options = promptOptions(PERMISSION_SCREEN)!;
    expect(options.map((o) => [o.key, o.label])).toEqual([
      ["1", "Yes"],
      ["2", "Yes, and always allow access to"],
      ["3", "Yes, and switch to auto mode · auto mode handles these prompts for you"],
      ["4", "No"],
    ]);
    expect(options[1]!.detail).toBe("/tmp/cc-probe from this project");
  });

  it("reads a question's answers and leaves out those a key cannot finish", () => {
    const options = promptOptions(QUESTION_SCREEN)!;
    expect(options.map((o) => [o.key, o.label, o.detail])).toEqual([
      ["1", "Red", "Choose red"],
      ["2", "Blue", "Choose blue"],
    ]);
  });

  it("offers nothing when no dialog is on screen", () => {
    expect(promptOptions(["● Done.", "❯ ", "  ⏸ manual mode on · ? for shortcuts"])).toBeNull();
    expect(promptOptions(["1. a list in the agent's reply", "2. not a dialog"])).toBeNull();
  });

  it("offers nothing for a multi-select or multi-question dialog", () => {
    const multi = QUESTION_SCREEN.map((l) => l.replace("1. Red", "1. [ ] Red").replace("2. Blue", "2. [ ] Blue"));
    expect(promptOptions(multi)).toBeNull();
    const tabs = [" ←  ☐ Colour  ☐ Size  ✔ Submit  →", ...QUESTION_SCREEN.slice(1)];
    expect(promptOptions(tabs)).toBeNull();
  });

  it("does not take numbered lines above the dialog as options", () => {
    const options = promptOptions(["1. step one from the reply", "2. step two", ...PERMISSION_SCREEN])!;
    expect(options[0]!.label).toBe("Yes");
    expect(options).toHaveLength(4);
  });
});


describe("the colour of an answer", () => {
  it("is red for no, green for yes, and orange for anything granting more than this call", () => {
    expect(answerTone("No")).toBe("bad");
    expect(answerTone("Yes")).toBe("good");
    expect(answerTone("Yes, and don't ask again for npx vitest commands in")).toBe("warn");
    expect(answerTone("Yes, and always allow access to")).toBe("warn");
    expect(answerTone("Yes, and switch to auto mode · auto mode handles these prompts for you")).toBe("warn");
  });

  it("is plain for a question's own answers", () => {
    expect(answerTone("Red")).toBe("plain");
    expect(answerTone("Nobody")).toBe("plain");
  });
});

// Write and Edit dialogs as Claude Code 2.1.332 drew them, 30 Nov 2026.
const WRITE_SCREEN = [
  " Create file",
  " notes.txt",
  "╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
  "  1 hello",
  "╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
  " Do you want to create notes.txt?",
  " ❯ 1. Yes",
  "   2. Yes, and switch to accept edits (auto-approve file edits and common file commands) for this session (shift+tab)",
  "   3. No",
  "",
  " Esc to cancel · Tab to amend",
];
const EDIT_SCREEN = [
  " Edit file",
  " notes.txt",
  "╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
  " 1 -hello",
  " 1 +goodbye",
  "╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌",
  " Do you want to make this edit to notes.txt?",
  " ❯ 1. Yes",
  "   2. Yes, and switch to accept edits (auto-approve file edits and common file commands) for this session (shift+tab)",
  "   3. No",
  "",
  " Esc to cancel · Tab to amend",
];

describe("the options of a file write or edit dialog", () => {
  it("reads a Write dialog's options", () => {
    expect(promptOptions(WRITE_SCREEN)!.map((o) => o.label)).toEqual([
      "Yes",
      "Yes, and switch to accept edits (auto-approve file edits and common file commands) for this session (shift+tab)",
      "No",
    ]);
  });

  it("reads an Edit dialog's options past the diff", () => {
    expect(promptOptions(EDIT_SCREEN)!.map((o) => o.key)).toEqual(["1", "2", "3"]);
  });

  it("marks accepting all edits as granting more than this call", () => {
    expect(answerTone(promptOptions(EDIT_SCREEN)![1]!.label)).toBe("warn");
  });
});

// Codex 0.172's approval dialog, drawn in a scratch session on 30 Nov 2026.
const CODEX_SCREEN = [
  "• I’ll create one.txt with the single line hello.",
  "",
  "• Running printf 'hello\\n' > one.txt",
  "",
  "  Would you like to run the following command?",
  "",
  "  Environment: local",
  "",
  "  Reason: Allow creating one.txt with the single line hello?",
  "",
  "  $ printf 'hello\\n' > one.txt",
  "",
  "› 1. Yes, proceed (y)",
  "  2. Yes, and don't ask again for commands that start with `printf 'hello\\n' > one.txt` (p)",
  "  3. No, and tell Codex what to do differently (esc)",
  "",
  "  Press enter to confirm or esc to cancel",
];

describe("a Codex approval dialog", () => {
  it("reads its options and keys", () => {
    expect(promptOptions(CODEX_SCREEN)!.map((o) => [o.key, o.label])).toEqual([
      ["1", "Yes, proceed (y)"],
      ["2", "Yes, and don't ask again for commands that start with `printf 'hello\\n' > one.txt` (p)"],
      ["3", "No, and tell Codex what to do differently (esc)"],
    ]);
  });

  it("names the command it asks to run", () => {
    expect(promptCommand(CODEX_SCREEN)).toBe("printf 'hello\\n' > one.txt");
  });

  it("names no command for a dialog without a command line, or no dialog", () => {
    expect(promptCommand(PERMISSION_SCREEN)).toBeNull();
    expect(promptCommand(["$ ls", "nothing else"])).toBeNull();
  });
});

describe("an answer as a card shows it", () => {
  it("drops the keyboard hint the terminal puts after it", () => {
    expect(answerText("Yes, proceed (y)")).toBe("Yes, proceed");
    expect(answerText("No, and tell Codex what to do differently (esc)")).toBe("No, and tell Codex what to do differently");
    expect(answerText("Yes, and switch to accept edits for this session (shift+tab)")).toBe(
      "Yes, and switch to accept edits for this session",
    );
  });

  it("keeps brackets that are part of the answer", () => {
    expect(answerText("Yes (for now)")).toBe("Yes (for now)");
    expect(answerText("Red")).toBe("Red");
  });
});

import { describe, it, expect } from "vitest";
import { sessionToEnter, phoneLanding, type LandingSession } from "./landing";

const session = (id: string, extra: Partial<LandingSession> = {}): LandingSession => ({
  id,
  alive: true,
  ...extra,
});

describe("phoneLanding", () => {
  it("shows the menu when nothing is running", () => {
    expect(phoneLanding(["a"], [])).toBeNull();
    expect(phoneLanding(["a"], [session("a", { alive: false })])).toBeNull();
  });

  it("reopens the phone's own tabs that are still running, and only those", () => {
    const landing = phoneLanding(["a", "gone", "b"], [session("b"), session("a"), session("c")]);
    expect(landing).toEqual({ kind: "resume", keep: new Set(["a", "b"]) });
  });

  it("reopens its own tabs the backend can bring back, even with nothing running yet", () => {
    // After the backend restarts, a session started from this phone has no
    // other tab anywhere to ask for it.
    expect(phoneLanding(["mine", "gone"], [], ["mine", "someone-elses"])).toEqual({
      kind: "resume",
      keep: new Set(["mine"]),
    });
  });

  it("reopens them alongside the tabs that are still running", () => {
    const landing = phoneLanding(["a", "mine"], [session("a"), session("c")], ["mine"]);
    expect(landing).toEqual({ kind: "resume", keep: new Set(["a", "mine"]) });
  });

  it("does not reopen a saved tab whose session has ended", () => {
    const landing = phoneLanding(["a"], [session("a", { alive: false }), session("c")]);
    expect(landing).toEqual({ kind: "attach", session: session("c") });
  });

  it("with no tabs of its own, attaches the session the queue deals first", () => {
    const live = [
      session("recent"),
      session("finished", { attention: "idle", attentionAt: 1 }),
      session("blocked", { attention: "input", attentionKind: "permission", attentionAt: 5 }),
    ];
    expect(phoneLanding([], live)).toEqual({ kind: "attach", session: live[2] });
  });

  it("with nothing waiting, attaches the most recently active session", () => {
    expect(phoneLanding([], [session("recent"), session("older")])).toEqual({
      kind: "attach",
      session: session("recent"),
    });
  });
});

describe("entering a session", () => {
  const live = [{ id: "a", alive: true }, { id: "b", alive: false }];

  it("shows the conversation of a session the backend is running", () => {
    expect(sessionToEnter("a", live)).toBe("a");
  });

  it("leaves an ended or unlisted session to its terminal", () => {
    expect(sessionToEnter("b", live)).toBeNull();
    expect(sessionToEnter("c", live)).toBeNull();
    expect(sessionToEnter("a", [])).toBeNull();
  });
});

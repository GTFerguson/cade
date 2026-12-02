import { describe, it, expect } from "vitest";
import { phoneLanding, type LandingSession } from "./landing";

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

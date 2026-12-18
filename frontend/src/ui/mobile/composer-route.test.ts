import { describe, expect, it } from "vitest";
import { ComposerRoute, composerInUse } from "./composer-route";

const COURT = { id: "court", name: "Court preset bench rework" };
const HLS = { id: "hls", name: "1716 HLS fixtures" };

describe("where composed text goes", () => {
  it("goes to the session showing when it was typed there", () => {
    const route = new ComposerRoute();
    route.textChanged(true, COURT);
    expect(route.decide(COURT)).toEqual({ kind: "send", target: COURT });
  });

  it("is held when the screen has moved to another session since typing began", () => {
    // Typed in one session's conversation, then back to the queue, whose
    // card in hand is another session.
    const route = new ComposerRoute();
    route.textChanged(true, COURT);
    expect(route.decide(HLS)).toEqual({ kind: "held", writtenFor: COURT, showing: HLS });
  });

  it("goes where it is showing once the user sends held text again", () => {
    // Held text is put back in the box, which reports it as typed afresh.
    const route = new ComposerRoute();
    route.textChanged(true, COURT);
    route.decide(HLS);
    route.textChanged(false, HLS);
    route.textChanged(true, HLS);
    expect(route.decide(HLS)).toEqual({ kind: "send", target: HLS });
  });

  it("forgets who text was for once the box is emptied", () => {
    const route = new ComposerRoute();
    route.textChanged(true, COURT);
    route.textChanged(false, COURT);
    route.textChanged(true, HLS);
    expect(route.decide(HLS)).toEqual({ kind: "send", target: HLS });
  });

  it("sends nowhere when nothing on screen takes typed text", () => {
    const route = new ComposerRoute();
    route.textChanged(true, COURT);
    expect(route.decide(null)).toEqual({ kind: "send", target: null });
  });

  it("goes to what is showing when typing began with no target", () => {
    const route = new ComposerRoute();
    route.textChanged(true, null);
    expect(route.decide(COURT)).toEqual({ kind: "send", target: COURT });
  });
});

describe("whether the composer is in use", () => {
  it("is while it holds text", () => {
    expect(composerInUse(true, false, false)).toBe(true);
  });

  it("is while the keyboard is up on it, with nothing typed yet", () => {
    expect(composerInUse(false, true, true)).toBe(true);
  });

  it("is not once the keyboard is put away, though the box keeps focus", () => {
    // Android hides the keyboard without taking focus from the field.
    expect(composerInUse(false, true, false)).toBe(false);
  });
});

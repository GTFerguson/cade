import { describe, expect, it } from "vitest";
import { attachOptionLabel, reopenOptionLabel } from "./splash-attach";

describe("attachOptionLabel", () => {
  it("names the session, agent and attention", () => {
    expect(attachOptionLabel({ label: "cade", projectPath: "/p/cade", agent: "claude-code", attention: "input" }))
      .toBe("ATTACH cade · claude-code · needs you");
  });

  it("falls back to the project folder", () => {
    expect(attachOptionLabel({ label: null, projectPath: "/p/nkrdn", agent: "codex", attention: null }))
      .toBe("ATTACH nkrdn · codex");
  });
});

describe("reopenOptionLabel", () => {
  it("names the session by what its agent called it, and the agent", () => {
    expect(
      reopenOptionLabel({
        label: null, title: "Review court preset feedback", projectPath: "/p/airplai", agent: "codex",
      }),
    ).toBe("REOPEN Review court preset feedback · codex");
  });

  it("falls back to the project folder", () => {
    expect(reopenOptionLabel({ label: null, projectPath: "/p/airplai", agent: "claude-code" })).toBe(
      "REOPEN airplai · claude-code",
    );
  });
});

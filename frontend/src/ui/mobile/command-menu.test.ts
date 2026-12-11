import { describe, expect, it } from "vitest";
import { menuSessions, sessionMeta } from "./command-menu";
import type { LiveSessionInfo } from "../../types";

const pr = { number: 41, title: "Phone PR state", url: "https://example.test/41", checks: "failing" as const };

describe("what a session's row says", () => {
  it("says whether the agent wants the user, then the pull request in its tone", () => {
    expect(sessionMeta("input", pr, "/repo")).toEqual([
      { text: "needs you" },
      { text: " · " },
      { text: "#41 ✗ checks failing", tone: "bad" },
    ]);
  });

  it("gives the pull request alone when the agent wants nothing", () => {
    expect(sessionMeta(null, { ...pr, state: "merged" }, "/repo")).toEqual([
      { text: "#41 merged", tone: "good" },
    ]);
  });

  it("falls back when there is neither", () => {
    expect(sessionMeta(null, null, "/repo")).toEqual([{ text: "/repo" }]);
    expect(sessionMeta("idle", undefined, "/repo")).toEqual([{ text: "done" }]);
  });
});

describe("the menu's sessions", () => {
  const live = (id: string, over: Partial<LiveSessionInfo> = {}): LiveSessionInfo => ({
    id,
    label: null,
    title: `title ${id}`,
    labelCustom: false,
    projectPath: `/p/${id}`,
    agent: "codex",
    createdAt: 0,
    lastActivity: 0,
    alive: true,
    clients: 1,
    terminals: {},
    ...over,
  });
  const tab = (id: string, over: object = {}) => ({ id, name: `tab ${id}`, projectPath: `/p/${id}`, isActive: false, ...over });

  it("lists every running session under its workspace, tab here or not", () => {
    const rows = menuSessions(
      [tab("a", { group: "Work", groupColour: "red", isActive: true }), tab("b")],
      [live("a", { group: "Work" }), live("b"), live("c", { group: "Work", attention: "input" }), live("d", { group: "Play" })],
    );
    expect(rows.map((r) => [r.id, r.group])).toEqual([["a", "Work"], ["c", "Work"], ["b", null], ["d", "Play"]]);
    expect(rows[1]).toMatchObject({ name: "title c", attention: "input", groupColour: "red", live: true, isActive: false });
    expect(rows[0]).toMatchObject({ name: "title a", isActive: true });
  });

  it("keeps a tab the backend does not list, and leaves out ended sessions", () => {
    const rows = menuSessions([tab("a")], [live("z", { alive: false })]);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ id: "a", name: "tab a", live: false });
  });
});

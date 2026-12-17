// @vitest-environment happy-dom
import { describe, it, expect, beforeEach, vi } from "vitest";
import { isFrozenAgentTitle, liveSessionName, sessionTitleFromTerminal, tabDisplayName } from "./session-title";
import { TabManager } from "./tab-manager";

describe("sessionTitleFromTerminal", () => {
  it.each([
    ["\u2733 Light theme work", "Light theme work"],
    ["\u2802 Light theme work", "Light theme work"],
    ["\u2810 Light theme work", "Light theme work"],
    ["  Fix flaky upload test  ", "Fix flaky upload test"],
    ["* cade: review tabs", "cade: review tabs"],
  ])("reads %j as %j", (raw, expected) => {
    expect(sessionTitleFromTerminal(raw)).toBe(expected);
  });

  it.each([
    ["Action Required | Review maker shots", "Review maker shots"],
    ["Action Required: Review maker shots", "Review maker shots"],
    ["action required - Review maker shots", "Review maker shots"],
  ])("drops the waiting marker Codex puts in front: %j", (raw, expected) => {
    expect(sessionTitleFromTerminal(raw)).toBe(expected);
  });

  it("keeps a thread that is merely named with those words", () => {
    expect(sessionTitleFromTerminal("Action required items for launch")).toBe("Action required items for launch");
  });

  it("names the session the same while it waits as while it works", () => {
    expect(sessionTitleFromTerminal("Action Required | Cvhq vault handoff")).toBe(
      sessionTitleFromTerminal("Cvhq vault handoff"),
    );
  });

  it("gives every spinner frame the same name, so the tab does not flicker", () => {
    const frames = ["\u2802", "\u2810", "\u2808", "\u2733"].map((g) => sessionTitleFromTerminal(`${g} Refactor auth`));
    expect(new Set(frames).size).toBe(1);
  });

  it.each([
    "",
    "   ",
    "gary@workstation: ~/projects/cade",
    "gary@workstation:~/projects/cade",
    "~/projects/cade",
    "/home/gary/projects/cade",
    "C:\\Users\\gary",
    "claude",
    "\u2733 Claude Code",
    "codex",
    "bash",
  ])("does not take %j for a session name", (raw) => {
    expect(sessionTitleFromTerminal(raw)).toBeNull();
  });

  it("shortens a very long title", () => {
    const title = sessionTitleFromTerminal("x".repeat(200))!;
    expect(title.length).toBeLessThanOrEqual(60);
    expect(title.endsWith("\u2026")).toBe(true);
  });
});

describe("tabDisplayName", () => {
  it("uses the folder name when nothing else is known", () => {
    expect(tabDisplayName({ name: "cade" })).toBe("cade");
  });

  it("uses the agent's session title on an unnamed tab", () => {
    expect(tabDisplayName({ name: "cade", agentTitle: "Light theme work" })).toBe("Light theme work");
  });

  it("keeps the user's own name over the agent's title", () => {
    expect(tabDisplayName({ name: "mine", customName: true, agentTitle: "Light theme work" })).toBe("mine");
  });
});

describe("TabManager.setAgentTitle", () => {
  let manager: TabManager;

  beforeEach(() => {
    localStorage.clear();
    manager = new TabManager();
  });

  it("renames an unnamed tab and announces it", () => {
    const tab = manager.createTab("/home/me/projects/cade");
    const changed = vi.fn();
    manager.on("tabs-changed", changed);
    expect(manager.setAgentTitle(tab.id, "Light theme work")).toBe(tab);
    expect(tabDisplayName(tab)).toBe("Light theme work");
    expect(changed).toHaveBeenCalledTimes(1);
  });

  it("stays quiet when the title has not changed", () => {
    const tab = manager.createTab("/home/me/projects/cade");
    manager.setAgentTitle(tab.id, "Light theme work");
    expect(manager.setAgentTitle(tab.id, "Light theme work")).toBeNull();
  });

  it("falls back to the folder name when the agent stops reporting one", () => {
    const tab = manager.createTab("/home/me/projects/cade");
    manager.setAgentTitle(tab.id, "Light theme work");
    manager.setAgentTitle(tab.id, null);
    expect(tabDisplayName(tab)).toBe("cade");
  });

  it("does not rename a tab the user named, but remembers the title", () => {
    const tab = manager.createTab("/home/me/projects/cade");
    manager.renameTab(tab.id, "mine");
    expect(manager.setAgentTitle(tab.id, "Light theme work")).toBeNull();
    expect(tabDisplayName(tab)).toBe("mine");
    expect(tab.agentTitle).toBe("Light theme work");
  });

  it("does not save the agent's title as the tab's own name", () => {
    const tab = manager.createTab("/home/me/projects/cade");
    manager.setAgentTitle(tab.id, "Light theme work");
    manager.moveTab(tab.id, 0);
    manager.renameTab(manager.createTab("/x/other").id, "force a save");
    const saved = JSON.parse(localStorage.getItem(Object.keys(localStorage)[0]!)!).tabs;
    expect(saved.find((t: { id: string }) => t.id === tab.id).name).toBe("cade");
  });
});

describe("a tab's agent title across a restart", () => {
  const PROMPT = "gary@desk: ~/projects/cade";

  /** A tab named by its agent, saved, and brought back by a new page. */
  function reopened(): { manager: TabManager; id: string } {
    localStorage.clear();
    const before = new TabManager();
    const tab = before.createTab("/home/me/projects/cade");
    before.reportTerminalTitle(tab.id, "✳ Light theme work");
    const manager = new TabManager();
    void manager.restoreSession();
    return { manager, id: tab.id };
  }
  const nameOf = (m: TabManager, id: string) => tabDisplayName(m.getTabs().find((t) => t.id === id)!);

  it("comes back with the tab", () => {
    const { manager, id } = reopened();
    expect(nameOf(manager, id)).toBe("Light theme work");
  });

  it("is kept through the shell prompt and the agent's bare name when the conversation was reopened", () => {
    const { manager, id } = reopened();
    manager.holdAgentTitle(id);
    manager.reportTerminalTitle(id, PROMPT);
    manager.reportTerminalTitle(id, "✳ Claude Code");
    expect(nameOf(manager, id)).toBe("Light theme work");
  });

  it("gives way to the name the agent sets next", () => {
    const { manager, id } = reopened();
    manager.holdAgentTitle(id);
    manager.reportTerminalTitle(id, "✳ Claude Code");
    manager.reportTerminalTitle(id, "✳ Dark theme work");
    expect(nameOf(manager, id)).toBe("Dark theme work");
  });

  it("is dropped when the reopened agent exits to the shell", () => {
    const { manager, id } = reopened();
    manager.holdAgentTitle(id);
    manager.reportTerminalTitle(id, PROMPT);
    manager.reportTerminalTitle(id, "✳ Claude Code");
    manager.reportTerminalTitle(id, PROMPT);
    expect(nameOf(manager, id)).toBe("cade");
  });

  it("is dropped by the first shell prompt when nothing was reopened", () => {
    const { manager, id } = reopened();
    manager.reportTerminalTitle(id, PROMPT);
    expect(nameOf(manager, id)).toBe("cade");
  });

  it("is saved as the agent's title, never as the tab's own name", () => {
    const { manager, id } = reopened();
    const tab = manager.getTabs().find((t) => t.id === id)!;
    expect(tab.name).toBe("cade");
    expect(tab.customName).toBeUndefined();
  });
});

describe("liveSessionName", () => {
  const base = { id: "s1", projectPath: "/p/airplai", label: null as string | null };

  it("is the name the user typed, whatever the agent calls it", () => {
    expect(liveSessionName({ ...base, label: "mine", labelCustom: true, title: "Review shots" })).toBe("mine");
  });

  it("is the backend's reading of the title over a label a device reported", () => {
    expect(
      liveSessionName({ ...base, label: "Action Required | Old thread | airplai", labelCustom: false, title: "New thread | airplai" }),
    ).toBe("New thread | airplai");
  });

  it("never shows the approval marker, wherever the name came from", () => {
    expect(liveSessionName({ ...base, label: "Action Required | Review shots | airplai", labelCustom: false })).toBe(
      "Review shots | airplai",
    );
    expect(liveSessionName({ ...base, label: null, title: "[ ! ] Action Required | Review shots" })).toBe("Review shots");
    expect(liveSessionName({ ...base, label: "Action Required | Review shots" }, "Action Required | Review shots")).toBe(
      "Review shots",
    );
  });

  it("falls back to the project folder", () => {
    expect(liveSessionName({ ...base, labelCustom: false, title: null })).toBe("airplai");
  });
});

describe("isFrozenAgentTitle", () => {
  const tab = (name: string, customName = true) => ({ name, customName, projectPath: "/p/airplai" });

  it("spots a Codex title that was saved as a typed name", () => {
    expect(isFrozenAgentTitle(tab("Action Required | Review shots | airplai"))).toBe(true);
    expect(isFrozenAgentTitle(tab("Review shots | airplai"))).toBe(true);
  });

  it("leaves typed names and unnamed tabs alone", () => {
    expect(isFrozenAgentTitle(tab("release prep"))).toBe(false);
    expect(isFrozenAgentTitle(tab("Review shots | airplai", false))).toBe(false);
  });
});

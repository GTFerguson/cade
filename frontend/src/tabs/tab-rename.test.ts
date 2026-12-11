// @vitest-environment happy-dom
import { describe, it, expect, beforeEach, vi } from "vitest";
import { TabManager } from "./tab-manager";
import { tabDisplayName } from "./session-title";

const savedTabs = () =>
  (JSON.parse(localStorage.getItem(Object.keys(localStorage)[0]!)!) as {
    tabs: { id: string; name: string; customName?: boolean }[];
  }).tabs;

describe("renaming a tab", () => {
  let manager: TabManager;

  beforeEach(() => {
    localStorage.clear();
    manager = new TabManager();
  });

  it("names a new tab after its project folder", () => {
    expect(manager.createTab("/home/me/projects/cade").name).toBe("cade");
  });

  it("applies and persists the chosen name", () => {
    const tab = manager.createTab("/home/me/projects/cade");
    expect(manager.renameTab(tab.id, "  cade: theme work  ")?.name).toBe("cade: theme work");
    const saved = savedTabs().find((t) => t.id === tab.id)!;
    expect(saved.name).toBe("cade: theme work");
    expect(saved.customName).toBe(true);
  });

  it("announces the change so the tab bar redraws", () => {
    const tab = manager.createTab("/home/me/projects/cade");
    const changed = vi.fn();
    manager.on("tabs-changed", changed);
    manager.renameTab(tab.id, "renamed");
    expect(changed).toHaveBeenCalled();
  });

  it.each(["", "   ", "cade"])("ignores a blank or unchanged name (%j)", (name) => {
    const tab = manager.createTab("/home/me/projects/cade");
    expect(manager.renameTab(tab.id, name)).toBeNull();
    expect(tab.name).toBe("cade");
    expect(tab.customName).toBeUndefined();
  });

  it("keeps a chosen name when the server confirms a different path", () => {
    const tab = manager.createTab("/home/me/projects/cade");
    manager.renameTab(tab.id, "my name");
    manager.updateTabPath(tab.id, "/home/me/projects/other");
    expect(tab.name).toBe("my name");
    expect(tab.projectPath).toBe("/home/me/projects/other");
  });

  it("still follows the path for a tab that was never renamed", () => {
    const tab = manager.createTab("/home/me/projects/cade");
    manager.updateTabPath(tab.id, "/home/me/projects/other");
    expect(tab.name).toBe("other");
  });

  it("keeps a name someone typed for an adopted session", () => {
    const tab = manager.adoptSession("s1", "/home/me/projects/cade", "release prep", null, { labelCustom: true });
    manager.updateTabPath(tab.id, "/home/me/projects/other");
    expect(tab.name).toBe("release prep");
    expect(tab.customName).toBe(true);
  });

  it("does not take an adopted session's agent title as a typed name", () => {
    // Taken as typed, the tab stopped following its agent for good and
    // reported the old title back to the backend on every reconnect.
    const tab = manager.adoptSession("s2", "/home/me/projects/cade", "Action Required | Review shots | cade", null, {
      labelCustom: false,
    });
    expect(tab.customName).toBeUndefined();
    expect(tabDisplayName(tab)).toBe("Review shots | cade");
    manager.setAgentTitle(tab.id, "Fix latency | cade");
    expect(tabDisplayName(tab)).toBe("Fix latency | cade");
  });

  it("prefers the title the backend read over a label for an adopted session", () => {
    const tab = manager.adoptSession("s3", "/home/me/projects/cade", "old name", null, { title: "New name" });
    expect(tabDisplayName(tab)).toBe("New name");
  });

  it("drops a typed name when it is cleared, and follows the agent again", () => {
    const tab = manager.createTab("/home/me/projects/cade");
    manager.renameTab(tab.id, "mine");
    manager.setAgentTitle(tab.id, "Fix latency");
    expect(tabDisplayName(tab)).toBe("mine");
    expect(manager.renameTab(tab.id, "  ")).toBe(tab);
    expect(tab.customName).toBeUndefined();
    expect(tabDisplayName(tab)).toBe("Fix latency");
  });
});

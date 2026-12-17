// @vitest-environment happy-dom
/**
 * What a tab was showing is saved with it and put back when it returns.
 */

import { beforeEach, describe, expect, it } from "vitest";
import type { RemoteProfile } from "../remote/types";
import { TabManager } from "./tab-manager";
import { cleanTabView, viewToSave } from "./tab-view";

const SHOWING_NOTHING = { viewMode: "workspace", terminal: "claude", rightPane: "markdown" };

describe("viewToSave", () => {
  it("is empty for a tab that looks like a new one", () => {
    expect(viewToSave(SHOWING_NOTHING, {})).toEqual({});
  });

  it("records the dashboard, the second terminal and the plans pane", () => {
    expect(
      viewToSave({ viewMode: "dashboard", terminal: "manual", rightPane: "plans" }, {}),
    ).toEqual({ viewMode: "dashboard", terminal: "manual", rightPane: "plans" });
  });

  it("leaves out right-pane modes that cannot be put back on their own", () => {
    expect(viewToSave({ ...SHOWING_NOTHING, rightPane: "neovim" }, {})).toEqual({});
    expect(viewToSave({ ...SHOWING_NOTHING, rightPane: "memory-symbol" }, {})).toEqual({});
  });

  it("keeps a saved part that has not been put back yet", () => {
    // The dashboard waits for its config; switching terminal meanwhile must
    // not save the tab as showing no dashboard.
    expect(
      viewToSave({ ...SHOWING_NOTHING, terminal: "manual" }, { viewMode: "dashboard" }),
    ).toEqual({ viewMode: "dashboard", terminal: "manual" });
  });
});

describe("cleanTabView", () => {
  it("keeps what it understands and drops the rest", () => {
    expect(cleanTabView({ viewMode: "dashboard", terminal: "sideways", rightPane: "neovim" })).toEqual({
      viewMode: "dashboard",
    });
  });

  it("is nothing for a view with nothing in it, or for junk", () => {
    expect(cleanTabView({})).toBeUndefined();
    expect(cleanTabView("dashboard")).toBeUndefined();
    expect(cleanTabView(null)).toBeUndefined();
  });
});

describe("a tab's view across a restart", () => {
  beforeEach(() => localStorage.clear());

  function reopened(view: Parameters<TabManager["setView"]>[1]) {
    const before = new TabManager();
    const tab = before.createTab("/home/me/projects/cade");
    before.setView(tab.id, view);
    const manager = new TabManager();
    void manager.restoreSession();
    return manager.getTabs().find((t) => t.id === tab.id)!;
  }

  it("comes back with the tab", () => {
    expect(reopened({ viewMode: "dashboard", terminal: "manual" }).view).toEqual({
      viewMode: "dashboard",
      terminal: "manual",
    });
  });

  it("is not stored for a tab back at its defaults", () => {
    const manager = new TabManager();
    const tab = manager.createTab("/home/me/projects/cade");
    manager.setView(tab.id, { rightPane: "plans" });
    manager.setView(tab.id, {});
    const saved = JSON.parse(localStorage.getItem("cade-app-state")!).tabs[0];
    expect("view" in saved).toBe(false);
  });

  it("drops a saved view this build does not understand", () => {
    const manager = new TabManager();
    const tab = manager.createTab("/home/me/projects/cade");
    const state = JSON.parse(localStorage.getItem("cade-app-state")!);
    state.tabs[0].view = { viewMode: "split-three-ways" };
    localStorage.setItem("cade-app-state", JSON.stringify(state));
    const next = new TabManager();
    void next.restoreSession();
    expect(next.getTabs().find((t) => t.id === tab.id)!.view).toBeUndefined();
  });
});

describe("a remote tab brought back", () => {
  beforeEach(() => localStorage.clear());

  const profile = {
    id: "p1",
    name: "box",
    url: "http://box:3030",
    connectionType: "direct",
  } as unknown as RemoteProfile;

  it("keeps its id, so the remote backend finds its session", async () => {
    const manager = new TabManager();
    const tab = await manager.createRemoteTab(profile, "/srv/app", "work", {
      id: "tab-from-before",
      projectPath: "/srv/app",
      name: "box: app",
      agent: "codex",
      agentTitle: "Fix billing",
      view: { terminal: "manual" },
    });
    expect(tab.id).toBe("tab-from-before");
    expect(tab.agent).toBe("codex");
    expect(tab.agentTitle).toBe("Fix billing");
    expect(tab.view).toEqual({ terminal: "manual" });
    expect(tab.group).toBe("work");
  });

  it("keeps a name the user typed", async () => {
    const manager = new TabManager();
    const tab = await manager.createRemoteTab(profile, "/srv/app", undefined, {
      id: "t1",
      projectPath: "/srv/app",
      name: "billing box",
      customName: true,
    });
    expect(tab.name).toBe("billing box");
    expect(tab.customName).toBe(true);
  });

  it("still gets a new id when it is a new tab", async () => {
    const manager = new TabManager();
    const a = await manager.createRemoteTab(profile, "/srv/app");
    const b = await manager.createRemoteTab(profile, "/srv/app");
    expect(a.id).not.toBe(b.id);
  });
});

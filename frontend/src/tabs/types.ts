/**
 * Type definitions for multi-project tab support.
 */

import type { AgentManager } from "../agents";
import type { PaneKeyHandler, PaneType } from "../input/keybindings";
import type { Layout } from "../ui/layout";
import type { MarkdownViewer } from "../markdown/markdown";
import type { RightPaneManager, RightPaneMode } from "../right-pane";
import type { CustomKeyHandler } from "../terminal/terminal";
import type { TerminalManager } from "../terminal/terminal-manager";
import type { WebSocketClient } from "../platform/websocket";
import type { TabView } from "./tab-view";

/**
 * Persistent tab information stored in localStorage.
 */
export interface TabInfo {
  id: string;
  projectPath: string;
  name: string;
  /** The user renamed the tab; the name no longer follows the project path. */
  customName?: boolean;
  /**
   * Session name the agent set as its terminal title. Shown while the user
   * has not named the tab. Saved so a tab reads the same when it comes back;
   * whether it is still true of the session is settled when the tab
   * connects (see TabManager.holdAgentTitle).
   */
  agentTitle?: string;
  /**
   * Name of the tab group the tab is in. The session on the backend decides
   * it; this copy lets tabs come back in their groups after the backend
   * restarts and has forgotten them.
   */
  group?: string;
  /**
   * Adapter id of the CLI agent the tab was opened with ("claude-code",
   * "codex"). Absent for the backend's default. Saved so a session recreated
   * after a backend restart starts the same agent.
   */
  agent?: string;
  /**
   * The handoff brief the tab was opened on, as a path inside its project.
   * Kept with the tab and sent on every connect, so that what the tab is
   * working on survives the backend forgetting its session.
   */
  handoff?: string;
  /** What the tab was showing, where that differs from a new tab. */
  view?: TabView;
  isRemote?: boolean;
  remoteProfileId?: string;
  remoteUrl?: string;
  // One-shot seeds for a tab spawned from the Plans pane. Consumed on first
  // connect and never persisted to localStorage.
  initialPrompt?: string;
  chatHandoff?: string;
  /**
   * The tab was opened from the project picker, so its agent should start
   * even where the user has asked for idle shells. Like the seeds above, it
   * applies to the tab's first session and is never persisted: a tab brought
   * back after a restart must not launch an agent nobody asked for.
   */
  startAgent?: boolean;
}

/**
 * Runtime tab state with active connections.
 */
export interface TabState extends TabInfo {
  ws: WebSocketClient;
  context: ProjectContext | null;
  isConnected: boolean;
  tunnelPid?: number;
  /**
   * Set while `agentTitle` is one carried over from before the backend
   * stopped: "waiting" until the relaunched agent has set a title of its
   * own, "agent-seen" after that.
   */
  titleHeld?: "waiting" | "agent-seen";
}

/**
 * App state persisted to localStorage.
 */
export interface AppState {
  version: number;
  tabs: TabInfo[];
  activeTabId: string;
  /** Groups shown as a chip only. Per browser, unlike the groups themselves. */
  collapsedGroups: string[];
}

/**
 * Project context interface for per-tab component management.
 */
export interface ProjectContext {
  readonly id: string;
  readonly projectPath: string;
  readonly name: string;
  readonly container: HTMLElement;
  initialize(skipSplash?: boolean): Promise<void>;
  show(): void;
  hide(): void;
  focus(): void;
  dispose(): void;
  getFocusedPane(): PaneType;
  focusPane(pane: PaneType): void;
  cycleFocus(direction: "left" | "right"): void;
  getPaneHandler(pane: PaneType): PaneKeyHandler | null;
  getLayout(): Layout | null;
  getViewer(): MarkdownViewer | null;
  getTerminalManager(): TerminalManager | null;
  getRightPane(): RightPaneManager | null;
  setOnLaunchPlan(cb: (relPath: string, kind: "cli" | "chat") => void): void;
  setOnAgentTitle(cb: (title: string) => void): void;
  restoreView(view: TabView): void;
  setOnViewChange(cb: (view: TabView) => void): void;
  setTerminalKeyHandler(handler: CustomKeyHandler | null): void;
  toggleTerminal(): void;

  setRightPaneMode(mode: RightPaneMode): void;
  toggleViewMode(): void;
  getViewMode(): import("./project-context").TabViewMode;
  hasDashboard(): boolean;
  getDashboardFullContainer(): HTMLElement | null;
  switchToAgent(agentId: string | null): void;
  cycleAgent(direction: "next" | "prev"): void;
  getAgentManager(): AgentManager | null;
  handleAgentApprove(): void;
  handleAgentReject(): void;
}

/**
 * Tab manager events.
 */
export interface TabManagerEvents {
  "tab-created": TabState;
  "tab-closed": string;
  "tab-switched": TabState;
  "tabs-changed": TabState[];
}

/**
 * Tab bar events.
 */
export interface TabBarEvents {
  "tab-select": string;
  "tab-close": string;
  "tab-reorder": { tabId: string; toIndex: number };
  "tab-rename": { tabId: string; name: string };
  "tab-add": void;
  "tab-add-remote": void;
  /** Load the newer interface the backend now serves. */
  "update-reload": void;
  /** Open a tab's pull request, by its address, in the browser. */
  "pr-open": string;
  /** Move a tab to a group, or out of its group with null. */
  "tab-set-group": { tabId: string; group: string | null };
  /** Start a new group holding this tab. */
  "tab-new-group": string;
  "group-toggle": string;
  "group-solo": string;
  "group-rename": { group: string; name: string };
  "group-colour": { group: string; colour: string };
  "group-ungroup": string;
  "group-auto-add": { group: string; folder: string; enabled: boolean };
}

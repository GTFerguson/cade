/**
 * Per-project component container.
 *
 * Manages the DOM structure and components (Terminal, FileTree, MarkdownViewer)
 * for a single project tab.
 */

import { AgentManager, type AgentState } from "../agents";
import { FileTree } from "../file-tree";
import { MemoryGraphTree } from "../memory";
import { MemoryPresenceIndex } from "../memory/presence-index";
import { buildPromotePrompt } from "../memory/promote-prompt";
import type { MemoryEntry, MemorySymbol } from "../memory/types";
import type { PaneKeyHandler, PaneType } from "../input/keybindings";
import { wrapIndex } from "@core/nav";
import { Layout } from "../ui/layout";
import { MarkdownViewer } from "../markdown/markdown";
import { RightPaneManager, type RightPaneMode } from "../right-pane";
import { Splash } from "../ui/splash";
import { McpAuthNudge } from "../chat/mcp-auth-nudge";
import { ContextStrip } from "./context-strip";
import { apiBase } from "../config/config";
import { TerminalManager } from "../terminal/terminal-manager";
import type { CustomKeyHandler } from "../terminal/terminal";
import { ErrorCode, SessionKey } from "@core/platform/protocol";
import { openExternal } from "@core/platform/tauri-bridge";
import type { ConnectedMessage, PtyExitedMessage, SessionState } from "../types";
import type { WebSocketClient } from "../platform/websocket";
import type { ProjectContext as IProjectContext } from "./types";
import { viewToSave, type TabView } from "./tab-view";

const PANE_ORDER: PaneType[] = ["file-tree", "terminal", "viewer"];

export type TabViewMode = "workspace" | "dashboard";

export class ProjectContextImpl implements IProjectContext {
  readonly container: HTMLElement;
  private layout: Layout | null = null;
  private terminalManager: TerminalManager | null = null;
  private agentManager: AgentManager | null = null;
  private fileTree: FileTree | null = null;
  private memoryGraphTree: MemoryGraphTree | null = null;
  private memoryPresenceIndex: MemoryPresenceIndex | null = null;
  private rightPane: RightPaneManager | null = null;
  private splash: Splash | null = null;
  private saveTimeout: number | null = null;
  private pendingSession: SessionState | null = null;
  private contextStrip: ContextStrip | null = null;
  private mcpAuthNudge = new McpAuthNudge((name, serverUrl) => this.showAuthToast(name, serverUrl));
  private isVisible = false;
  private focusedPane: PaneType = "terminal";
  private viewMode: TabViewMode = "workspace";
  connectionId = "";
  private dashboardFullContainer: HTMLElement | null = null;
  private dashboardFullPane: import("../dashboard").DashboardPane | null = null;
  // Set by main.ts so the Plans pane can spawn a primed tab (CLI or chat).
  private onAgentTitleCb: ((title: string) => void) | null = null;
  private onViewChangeCb: ((view: TabView) => void) | null = null;
  // Parts of a saved view not yet put back (see restoreView).
  private pendingView: TabView = {};
  private onLaunchPlanCb: ((relPath: string, kind: "cli" | "chat") => void) | null = null;
  private boundHandlers = {
    startupStatus: (_msg: any) => {
      // Progress bar handles visual feedback; no per-message status updates
    },
    sessionRestored: (msg: any) => {
      console.log(`[${this.name}] Session restored:`, msg.sessionId, msg.sessionKey);
    },
    connected: (msg: ConnectedMessage) => {
      console.log(`[${this.name}] Connected to server:`, msg.workingDir);
      if (msg.connectionId) {
        this.connectionId = msg.connectionId;
        this.terminalManager?.getChatPane()?.setConnectionId(msg.connectionId);
      }
      if (msg.cliAgent) {
        this.terminalManager?.setCliAgentLabel(msg.cliAgent.displayName);
      }
      if (msg.session != null) {
        this.pendingSession = msg.session;
      }
      if (this.splash?.isVisible()) {
        this.splash.setProgress(3, "starting shell");
      }

      // Default landing view is the CLI coding agent terminal. The API
      // "enhanced chat" is opt-in via the Alt+e enhanced-mode toggle (or the
      // ?enhanced=1 URL param) rather than taking over the view on connect.
      // Seed the chat pane's mode so it renders correctly whenever the user
      // switches to it.
      const chatMode = msg.chatMode ?? "code";
      this.terminalManager?.getChatPane()?.setMode(chatMode);

      // Seed the chat `/` completion list before the first chat turn.
      // The provider's SystemInfo event refreshes this on stream start,
      // but without seeding here there would be no hints until then.
      if (msg.slashCommands) {
        this.terminalManager?.getChatPane()?.setSlashCommands(msg.slashCommands);
      }

      // Push MCP auth state to the statusline icon and warn on first connect.
      // The plug icon (bottom-right of chat) holds the actual auth instructions —
      // toast just nudges the user toward it, and only once the chat is on
      // screen (McpAuthNudge). Warning toasts persist until dismissed (see
      // showNotificationLink).
      if (msg.mcpStatus) {
        this.terminalManager?.getChatPane()?.setMcpStatus(msg.mcpStatus);
        this.mcpAuthNudge.report(msg.mcpStatus, !msg.sessionRestored);
      }
    },
    fileTree: () => {
      if (this.pendingSession != null) {
        this.restoreSession(this.pendingSession);
        this.pendingSession = null;
      }
      this.applyPendingView(false);
    },
    disconnected: () => {
      console.log(`[${this.name}] Disconnected from server`);
    },
    error: (msg: any) => {
      console.error(`[${this.name}] Server error:`, msg.code, msg.message);
      if (
        msg.code === ErrorCode.PTY_SPAWN_FAILED ||
        msg.code === ErrorCode.PTY_READ_FAILED ||
        msg.code === ErrorCode.PTY_EXITED
      ) {
        // Dismiss splash if still showing so the error is visible
        this.splash?.hide();
        this.terminalManager?.write(
          `\r\n\x1b[1;31mError: ${msg.message}\x1b[0m\r\n`
        );
        this.terminalManager?.focusAtBottom();
      }
      if (msg.code === ErrorCode.DASHBOARD_PATCH_ERROR) {
        this.rightPane?.getDashboardPane()?.showError(msg.message);
        this.dashboardFullPane?.showError(msg.message);
      }
    },
    ptyExited: (msg: PtyExitedMessage) => {
      console.error(`[${this.name}] PTY exited:`, msg.message);
    },
    authFailed: () => {
      console.warn(`[${this.name}] Authentication failed`);
      if (this.splash?.isVisible()) {
        this.splash.setProgress(0, "auth failed");
      }
    },
  };

  constructor(
    readonly id: string,
    readonly projectPath: string,
    readonly name: string,
    private ws: WebSocketClient,
    private parentContainer: HTMLElement
  ) {
    this.container = document.createElement("div");
    this.container.className = "project-context";
    this.container.dataset["projectId"] = id;
  }

  /**
   * Initialize the project context and its components.
   * @param skipSplash - Don't create a per-tab splash (start splash is already showing)
   */
  async initialize(skipSplash = false): Promise<void> {
    this.container.innerHTML = `
      <div class="app-container project-container">
        <div class="pane file-tree-pane"></div>
        <div class="resize-handle resize-handle-left"></div>
        <div class="pane terminal-pane"></div>
        <div class="resize-handle resize-handle-right"></div>
        <div class="pane viewer-pane"></div>
      </div>
      <div class="dashboard-full-container" style="display:none"></div>
    `;

    this.parentContainer.appendChild(this.container);

    this.dashboardFullContainer = this.container.querySelector(
      ".dashboard-full-container",
    ) as HTMLElement;

    const appContainer = this.container.querySelector(
      ".app-container"
    ) as HTMLElement;

    this.layout = new Layout(appContainer);
    this.layout.initialize();

    const fileTreeEl = this.container.querySelector(
      ".file-tree-pane"
    ) as HTMLElement;
    const terminalEl = this.container.querySelector(
      ".terminal-pane"
    ) as HTMLElement;
    const viewerEl = this.container.querySelector(
      ".viewer-pane"
    ) as HTMLElement;

    this.terminalManager = new TerminalManager(terminalEl, this.ws);
    this.terminalManager.onModeChange((mode) => {
      // The chat pane is created on first use, after the connect that
      // reported the servers' state, so it is handed that state here.
      if (mode === "chat") {
        this.terminalManager?.getChatPane()?.setMcpStatus(this.mcpAuthNudge.status());
      }
      this.mcpAuthNudge.setChatVisible(mode === "chat");
    });
    // Above the terminal, inside its pane, so it is as wide as the terminal
    // and belongs to this tab.
    this.contextStrip = new ContextStrip({
      onOpenUrl: (url) => void openExternal(url),
      onOpenFile: (relPath) => this.openInViewer(relPath),
    });
    terminalEl.insertBefore(this.contextStrip.element, terminalEl.querySelector(".terminal-content"));
    this.ws.on("session-pr", (msg) => this.contextStrip?.setPullRequest(msg.pr));
    this.ws.on("session-context", (msg) => this.contextStrip?.setContext(msg.context));
    this.terminalManager.setOnAgentTitle((title) => this.onAgentTitleCb?.(title));
    this.terminalManager.onTerminalSwitch(() => this.reportView());
    this.terminalManager.initialize();

    // Create agent manager for worker agent terminals
    this.agentManager = new AgentManager(terminalEl, this.ws, null);
    this.agentManager.initialize();
    this.terminalManager.setAgentManager(this.agentManager);

    // Coordinate visibility when switching between primary and agents
    this.agentManager.onAgentSwitch((agentId) => {
      if (agentId != null) {
        this.terminalManager?.hidePrimary();
      } else {
        this.terminalManager?.showPrimary();
      }
      this.terminalManager?.updateStatusIndicator();
      this.rightPane?.getAgentPane()?.setActiveAgent(agentId);
    });

    // Create splash overlay in terminal pane (skipped when start splash is active)
    if (!skipSplash) {
      this.splash = new Splash(terminalEl);
      this.splash.setLoading();

      // Dismiss on first shell output, chat stream, or file tree load
      // (enhanced mode doesn't emit output until user sends a message)
      const dismissSplash = () => {
        this.ws.off("output", dismissSplash);
        this.ws.off("chat-stream", dismissSplash);
        this.ws.off("file-tree", dismissSplash);
        this.splash?.setProgress(4, "ready");
        this.splash?.hide();

        if (this.terminalManager?.getMode() === "chat") {
          this.terminalManager?.getChatPane()?.focus();
        } else {
          this.terminalManager?.focusAtBottom();
        }

        // PTY spawn on Windows can steal OS-level focus from the WebView2.
        // Reclaim it once the shell is ready.
        if ((window as any).__TAURI__ === true) {
          import("@tauri-apps/api/window").then(({ getCurrentWindow }) => {
            getCurrentWindow().setFocus();
          }).catch(() => {});
        }
      };
      this.ws.on("output", dismissSplash);
      this.ws.on("chat-stream", dismissSplash);
      this.ws.on("file-tree", dismissSplash);
    }

    // Sync focusedPane when user clicks on a pane (fixes desync where
    // focusedPane stays on file-tree/viewer after clicking the terminal)
    fileTreeEl.addEventListener("mousedown", () => this.focusPane("file-tree"));
    terminalEl.addEventListener("mousedown", () => this.focusPane("terminal"));
    viewerEl.addEventListener("mousedown", () => this.focusPane("viewer"));

    // Build a layered structure inside the file-tree pane so FileTree and
    // MemoryGraphTree each own a sub-container and don't stomp each other.
    fileTreeEl.innerHTML = `
      <div class="memory-pane-toggle"></div>
      <div class="memory-pane-files" style="display:flex;flex-direction:column;flex:1;min-height:0;overflow:hidden"></div>
      <div class="memory-pane-graph" style="display:none;flex-direction:column;flex:1;min-height:0;overflow:hidden"></div>
    `;
    fileTreeEl.style.display = "flex";
    fileTreeEl.style.flexDirection = "column";

    const filesWrap = fileTreeEl.querySelector<HTMLElement>(".memory-pane-files")!;
    const graphWrap = fileTreeEl.querySelector<HTMLElement>(".memory-pane-graph")!;
    const toggleEl  = fileTreeEl.querySelector<HTMLElement>(".memory-pane-toggle")!;

    toggleEl.innerHTML = `
      <button class="memory-tree-tab memory-tree-tab--active" data-mode="files">files</button>
      <span class="memory-tree-tab-sep"></span>
      <button class="memory-tree-tab" data-mode="graph">graph</button>
    `;
    toggleEl.className = "memory-tree-toggle memory-pane-toggle";
    toggleEl.addEventListener("click", (e) => {
      const btn = (e.target as HTMLElement).closest("[data-mode]") as HTMLElement | null;
      if (!btn) return;
      const mode = btn.dataset["mode"];
      toggleEl.querySelectorAll<HTMLElement>("[data-mode]").forEach(b => {
        b.classList.toggle("memory-tree-tab--active", b.dataset["mode"] === mode);
      });
      filesWrap.style.display = mode === "files" ? "flex" : "none";
      graphWrap.style.display = mode === "graph" ? "flex" : "none";
    });

    this.fileTree = new FileTree(filesWrap, this.ws);
    this.fileTree.initialize();

    this.memoryGraphTree = new MemoryGraphTree(graphWrap, this.ws, this.projectPath);
    this.memoryGraphTree.initialize();
    this.memoryGraphTree.mount();

    this.memoryPresenceIndex = new MemoryPresenceIndex(this.ws);
    this.memoryPresenceIndex.initialize();
    this.memoryPresenceIndex.setProjectRoot(this.projectPath);

    this.rightPane = new RightPaneManager(viewerEl, this.ws);
    this.rightPane.initialize();
    this.rightPane.getViewer().setProjectPath(this.projectPath);
    this.rightPane.setMemoryProjectPath(this.projectPath);
    this.terminalManager?.setProjectPath(this.projectPath);

    const presenceLookup = (path: string) =>
      this.memoryPresenceIndex?.getCountsForFile(path) ?? null;
    const showMemoryForFile = (path: string) => this.openMemoryForFile(path);
    this.rightPane.setMemoryPresenceLookup(presenceLookup);
    this.rightPane.setOnShowMemoryForFile(showMemoryForFile);
    this.terminalManager?.setMemoryPresenceLookup(presenceLookup);
    this.terminalManager?.setOnShowMemoryForFile(showMemoryForFile);
    this.memoryPresenceIndex.subscribe(() => {
      this.rightPane?.getNeovimPane()?.refreshMemoryBadge();
    });

    // Wire agent overview pane in the right pane
    this.rightPane.setAgentManager(this.agentManager);
    this.rightPane.setOnAgentSelect((agentId) => {
      this.agentManager?.switchToAgent(agentId);
    });

    // Wire dashboard pane in the right pane
    const { DashboardPane } = await import("../dashboard");
    const dashboardPane = new DashboardPane(
      (this.rightPane as any).dashboardContainer,
      this.ws,
    );
    dashboardPane.initialize();
    this.rightPane.setDashboardPane(dashboardPane);

    // Full-width dashboard pane (for dashboard tab mode)
    if (this.dashboardFullContainer) {
      this.dashboardFullPane = new DashboardPane(
        this.dashboardFullContainer,
        this.ws,
      );
      this.dashboardFullPane.initialize();

      // Click file in dashboard → switch to workspace, open in viewer
      this.dashboardFullPane.onViewFile(async (path, meta) => {
        this.setViewMode("workspace");
        this.rightPane?.setMode("markdown");
        const viewer = this.rightPane?.getViewer();
        if (viewer) {
          viewer.setDashboardReturn(() => {
            viewer.setDashboardReturn(null);
            viewer.setPreview(null);
            this.setViewMode("dashboard");
          });
          const { filePath, viewMeta } = splitRoomFragment(path, meta);
          const mapMeta = await loadMapSibling(filePath, this.ws);
          const finalMeta = mapMeta ? { ...viewMeta, ...mapMeta } : viewMeta;
          viewer.loadFile(filePath, finalMeta);
        }
      });
    }

    // Also wire the right-pane dashboard's view-file handler
    dashboardPane.onViewFile(async (path, meta) => {
      this.rightPane?.setMode("markdown");
      const viewer = this.rightPane?.getViewer();
      if (viewer) {
        viewer.setDashboardReturn(() => {
          viewer.setDashboardReturn(null);
          viewer.setPreview(null);
          this.rightPane?.setMode("dashboard");
        });
        const { filePath, viewMeta } = splitRoomFragment(path, meta);
        const mapMeta = await loadMapSibling(filePath, this.ws);
        const finalMeta = mapMeta ? { ...viewMeta, ...mapMeta } : viewMeta;
        viewer.loadFile(filePath, finalMeta);
      }
    });

    this.fileTree.on("file-select", (path) => {
      this.rightPane?.setMode("markdown");
      const viewer = this.rightPane?.getViewer();
      if (viewer) {
        viewer.setDashboardReturn(null);
        viewer.loadFile(path, undefined, this.fileTree?.currentRoot ?? null);
      }
      this.scheduleSave();
    });

    // Plans & Handoffs pane (right-pane "plans" mode): open a doc in the
    // viewer, inject its path into the active input, or hand the launch
    // request up to main.ts to spawn a primed tab.
    const plansPane = this.rightPane.getPlansPane();
    plansPane.onOpen((relPath) => {
      this.rightPane?.setMode("markdown");
      const viewer = this.rightPane?.getViewer();
      if (viewer) {
        // Reuse the viewer's return affordance (the dashboard's [← dash]
        // back button + Esc): offer [← plans] back to the Plans pane.
        viewer.setDashboardReturn(() => {
          viewer.setDashboardReturn(null);
          this.rightPane?.setMode("plans");
        }, "plans");
        viewer.loadFile(relPath, undefined, null);
      }
      this.fileTree?.revealFile(relPath);
      this.scheduleSave();
    });
    plansPane.onInject((relPath) => {
      // Insert the path into whichever input is live, without submitting.
      if (this.terminalManager?.isEnhanced()) {
        const chat = this.terminalManager.getChatPane();
        chat?.prefillInput(relPath);
        chat?.focus();
      } else {
        this.ws.sendInput(relPath, SessionKey.CLAUDE);
        this.focusPane("terminal");
      }
    });
    plansPane.onLaunchCli((relPath) => this.onLaunchPlanCb?.(relPath, "cli"));
    plansPane.onLaunchChat((relPath) => this.onLaunchPlanCb?.(relPath, "chat"));

    this.memoryGraphTree.onSelect((sym) => {
      const detail = this.rightPane?.getSymbolDetailPane();
      if (sym && detail) {
        this.rightPane?.setMode("memory-symbol");
        detail.showSymbol(sym);
      } else if (!sym) {
        detail?.clear();
        this.rightPane?.setMode("markdown");
      }
    });

    this.rightPane.getSymbolDetailPane()?.setOnPromote((memory, symbol) => {
      this.promoteDecisionToDocs(memory, symbol);
    });

    this.fileTree.onExpandChange(() => {
      this.scheduleSave();
    });

    this.terminalManager.setOnOpenFile((rawPath) => this.openInViewer(rawPath));

    this.rightPane.getViewer().on("link-click", async (path) => {
      this.rightPane?.setMode("markdown");
      const { filePath, viewMeta } = splitRoomFragment(path, undefined);
      const mapMeta = await loadMapSibling(filePath, this.ws);
      const meta = mapMeta ? { ...viewMeta, ...mapMeta } : viewMeta;
      this.rightPane?.getViewer().loadFile(filePath, meta);
      this.fileTree?.revealFile(filePath);
      this.scheduleSave();
    });

    this.rightPane.getViewer().on("edit-in-neovim", (path) => {
      this.rightPane?.editFileInNeovim(path);
    });

    this.rightPane.onModeChange(() => this.reportView());
    this.rightPane.onModeChange(() => {
      this.scheduleSave();
    });

    this.layout.onChange(() => {
      this.scheduleSave();
    });

    this.ws.on("startup-status", this.boundHandlers.startupStatus);
    this.ws.on("session-restored", this.boundHandlers.sessionRestored);
    this.ws.on("connected", this.boundHandlers.connected);
    this.ws.on("file-tree", this.boundHandlers.fileTree);
    this.ws.on("disconnected", this.boundHandlers.disconnected);
    this.ws.on("error", this.boundHandlers.error);
    this.ws.on("pty-exited", this.boundHandlers.ptyExited);
    this.ws.on("auth-failed", this.boundHandlers.authFailed);

    // Agent lifecycle events
    this.ws.on("agent-spawned", (msg) => {
      this.agentManager?.createAgent(msg.agentId, msg.name, "worker", msg.task, msg.parentAgentId ?? null);
      // Auto-switch to the new agent tab (fires after user approved the spawn)
      this.agentManager?.switchToAgent(msg.agentId);
      this.terminalManager?.updateStatusIndicator();
      this.rightPane?.getAgentPane()?.render();
      // Show agent overview in right pane
      this.rightPane?.setMode("agents");
    });
    this.ws.on("agent-killed", (msg) => {
      this.agentManager?.destroyAgent(msg.agentId);
      this.terminalManager?.updateStatusIndicator();
      this.rightPane?.getAgentPane()?.render();
    });
    this.ws.on("agent-state-changed", (msg) => {
      this.agentManager?.updateAgentState(msg.agentId, msg.state as AgentState);
      this.terminalManager?.updateStatusIndicator();
      this.rightPane?.getAgentPane()?.render();
    });

    // Dashboard events — feed both right-pane and full-width dashboard
    this.ws.on("dashboard-config", (msg) => {
      this.rightPane?.getDashboardPane()?.setConfig(msg.config);
      this.dashboardFullPane?.setConfig(msg.config);
      this.applyPendingView(true);
    });
    this.ws.on("dashboard-data", (msg) => {
      this.rightPane?.getDashboardPane()?.setData(msg.sources);
      this.dashboardFullPane?.setData(msg.sources);
    });
    this.ws.on("dashboard-cleared", () => {
      this.rightPane?.getDashboardPane()?.clearConfig();
      this.dashboardFullPane?.clearConfig();
    });
    this.ws.on("dashboard-focus-view", (msg) => {
      this.rightPane?.getDashboardPane()?.focusView(msg.view_id);
      this.dashboardFullPane?.focusView(msg.view_id);
    });
    this.ws.on("dashboard-hide-view", (msg) => {
      this.rightPane?.getDashboardPane()?.hideView(msg.view_id);
      this.dashboardFullPane?.hideView(msg.view_id);
    });

    // Agent-pushed panels
    this.ws.on("dashboard-push-panel", (msg) => {
      this.rightPane?.getDashboardPane()?.pushAgentPanel(msg.panel, msg.data);
      this.dashboardFullPane?.pushAgentPanel(msg.panel, msg.data);
    });

    // Stream-source events — agent appends a row to a `type: stream` source
    this.ws.on("dashboard-stream-event", (msg) => {
      this.rightPane?.getDashboardPane()?.appendStreamEvent(msg.channel, msg.event);
      this.dashboardFullPane?.appendStreamEvent(msg.channel, msg.event);
    });

    // Notifications
    this.ws.on("notification", (msg) => {
      this.showNotification(msg.message, msg.style);
    });

    // MCP auth status push (e.g. after a successful OAuth callback). Refreshes
    // the plug icon and surfaces a one-time toast so the user knows tools are
    // available after a reload.
    this.ws.on("mcp-status", (msg: { mcpStatus?: Array<{ name: string; authenticated: boolean; serverUrl?: string; reason?: string }> }) => {
      if (!msg.mcpStatus) return;
      this.terminalManager?.getChatPane()?.setMcpStatus(msg.mcpStatus);
      this.mcpAuthNudge.amend(msg.mcpStatus);
      for (const mcp of msg.mcpStatus) {
        if (mcp.authenticated) {
          this.showNotification(`${mcp.name} authenticated — tools live`, "success");
        }
      }
    });

    this.hide();
  }

  /** Show a project file in the viewer and point the file tree at it. */
  private openInViewer(rawPath: string): void {
    const path = this.resolveAndFindFile(rawPath);
    this.rightPane?.setMode("markdown");
    const viewer = this.rightPane?.getViewer();
    if (viewer) {
      viewer.setDashboardReturn(null);
      viewer.loadFile(path);
      this.fileTree?.revealFile(path);
    }
  }

  /**
   * Show this project context.
   */
  show(): void {
    this.container.style.display = "block";
    this.isVisible = true;

    this.layout?.syncProportions();

    window.dispatchEvent(new Event("resize"));
  }

  /**
   * Hide this project context.
   */
  hide(): void {
    this.container.style.display = "none";
    this.isVisible = false;
  }

  /**
   * Focus the terminal (default focus action).
   */
  focus(): void {
    if (this.isVisible) {
      this.focusPane("terminal");
    }
  }

  /**
   * Get the currently focused pane type.
   * Returns "chat" instead of "terminal" when enhanced CC mode is active
   * so keystrokes are delegated to the chat pane's handler.
   */
  getFocusedPane(): PaneType {
    if (this.focusedPane === "terminal" &&
        this.terminalManager?.isEnhanced() &&
        this.terminalManager?.getMode() === "chat") {
      return "chat";
    }
    return this.focusedPane;
  }

  /**
   * Focus a specific pane.
   */
  focusPane(pane: PaneType): void {
    // "chat" is a derived pane type — store as "terminal" internally
    this.focusedPane = pane === "chat" ? "terminal" : pane;
    this.updatePaneFocusVisual();

    if (pane === "terminal" || pane === "chat") {
      this.terminalManager?.focus();
    } else {
      // Blur terminal and chat so keystrokes reach the newly focused pane
      this.terminalManager?.blurTerminal();
      this.terminalManager?.blurChat();
      if (pane === "file-tree") {
        this.fileTree?.focus();
      }
    }
  }

  /**
   * Cycle focus to an adjacent pane.
   * Direction "left" moves focus left, "right" moves right.
   */
  cycleFocus(direction: "left" | "right"): void {
    const currentIndex = PANE_ORDER.indexOf(this.focusedPane);
    const delta = direction === "left" ? -1 : 1;
    const newIndex = wrapIndex(currentIndex, delta, PANE_ORDER.length);
    const newPane = PANE_ORDER[newIndex];
    if (newPane) {
      this.focusPane(newPane);
    }
  }

  /**
   * Update visual indicators for focused pane.
   */
  private updatePaneFocusVisual(): void {
    const fileTreePane = this.container.querySelector(".file-tree-pane");
    const terminalPane = this.container.querySelector(".terminal-pane");
    const viewerPane = this.container.querySelector(".viewer-pane");

    fileTreePane?.classList.toggle("pane-focused", this.focusedPane === "file-tree");
    terminalPane?.classList.toggle("pane-focused", this.focusedPane === "terminal");
    viewerPane?.classList.toggle("pane-focused", this.focusedPane === "viewer");
  }

  /**
   * Get the keyboard handler for a specific pane.
   */
  getPaneHandler(pane: PaneType): PaneKeyHandler | null {
    switch (pane) {
      case "file-tree":
        return this.fileTree;
      case "viewer":
        return this.rightPane;
      case "chat":
        return this.terminalManager?.getChatPane() ?? null;
      default:
        return null;
    }
  }

  /**
   * Get the layout instance for resize operations.
   */
  getLayout(): Layout | null {
    return this.layout;
  }

  /**
   * Get the markdown viewer instance.
   */
  getViewer(): MarkdownViewer | null {
    return this.rightPane?.getViewer() ?? null;
  }

  /**
   * Get the right pane manager.
   */
  getRightPane(): RightPaneManager | null {
    return this.rightPane;
  }

  /**
   * Register the handler that spawns a new tab primed on a plan/handoff.
   */
  setOnAgentTitle(cb: (title: string) => void): void {
    this.onAgentTitleCb = cb;
  }

  setOnLaunchPlan(cb: (relPath: string, kind: "cli" | "chat") => void): void {
    this.onLaunchPlanCb = cb;
  }


  /**
   * Set the right pane mode directly.
   */
  setRightPaneMode(mode: RightPaneMode): void {
    this.rightPane?.setMode(mode);
  }

  /**
   * Get the current tab view mode.
   */
  getViewMode(): TabViewMode {
    return this.viewMode;
  }

  /**
   * Toggle between workspace (3-pane) and full-width dashboard mode.
   */
  setViewMode(mode: TabViewMode): void {
    if (mode === this.viewMode) return;
    this.viewMode = mode;

    const workspace = this.container.querySelector(".app-container") as HTMLElement | null;

    if (mode === "dashboard") {
      if (workspace) workspace.style.display = "none";
      if (this.dashboardFullContainer) this.dashboardFullContainer.style.display = "";
    } else {
      if (workspace) workspace.style.display = "";
      if (this.dashboardFullContainer) this.dashboardFullContainer.style.display = "none";
      // Re-sync layout after showing workspace
      this.layout?.syncProportions();
      window.dispatchEvent(new Event("resize"));
    }
    this.reportView();
  }

  /**
   * Put back what the tab was showing when it was saved.
   *
   * Nothing is ready when this is called, so the view is applied in two
   * steps: the terminal and the plans pane once the project has loaded, the
   * dashboard only when its config arrives, since a project whose dashboard
   * has gone would otherwise open on an empty one.
   */
  restoreView(view: TabView): void {
    this.pendingView = { ...view };
  }

  setOnViewChange(cb: (view: TabView) => void): void {
    this.onViewChangeCb = cb;
  }

  private applyPendingView(dashboardReady: boolean): void {
    const pending = this.pendingView;
    if (pending.terminal) {
      delete pending.terminal;
      this.terminalManager?.switchTo(SessionKey.MANUAL);
    }
    if (pending.rightPane === "plans") {
      delete pending.rightPane;
      this.rightPane?.setMode("plans");
    }
    if (!dashboardReady) return;
    if (pending.rightPane === "dashboard") {
      delete pending.rightPane;
      this.rightPane?.setMode("dashboard");
    }
    if (pending.viewMode) {
      delete pending.viewMode;
      this.setViewMode("dashboard");
    }
  }

  private reportView(): void {
    this.onViewChangeCb?.(
      viewToSave(
        {
          viewMode: this.viewMode,
          terminal: this.terminalManager?.getActiveTerminal() ?? "",
          rightPane: this.rightPane?.getMode() ?? "",
        },
        this.pendingView,
      ),
    );
  }

  /**
   * Toggle between workspace and dashboard view modes.
   */
  toggleViewMode(): void {
    const hasDashboard = this.dashboardFullPane?.hasConfig() ?? false;
    if (!hasDashboard) return;
    this.setViewMode(this.viewMode === "workspace" ? "dashboard" : "workspace");
  }

  /**
   * Check if full-width dashboard is available.
   */
  hasDashboard(): boolean {
    return this.dashboardFullPane?.hasConfig() ?? false;
  }

  /**
   * The WS-synced full-width dashboard container, for the mobile screen to
   * borrow. Null when no dashboard config has loaded.
   */
  getDashboardFullContainer(): HTMLElement | null {
    if (!this.hasDashboard()) return null;
    return this.dashboardFullContainer;
  }

  /**
   * Show a toast notification.
   */
  /**
   * Persistent warning toast for an unauthenticated MCP server. Short
   * label + inline Authenticate button that fires the OAuth flow on
   * the same /api/mcp/oauth/start endpoint the plug flyout uses.
   */
  private showAuthToast(serverName: string, serverUrl: string): void {
    const toast = document.createElement("div");
    toast.className = "dash-notification dash-notification--warning dash-notification--auth";

    const label = document.createElement("span");
    label.textContent = `${serverName}: not authenticated`;
    toast.appendChild(label);

    const action = document.createElement("button");
    action.className = "dash-notification__action";
    action.textContent = "Authenticate";
    action.addEventListener("click", async () => {
      action.disabled = true;
      action.textContent = "Opening…";
      try {
        const res = await fetch(`${apiBase()}/api/mcp/oauth/start`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "include",
          body: JSON.stringify({ server: serverName, serverUrl }),
        });
        if (!res.ok) throw new Error(await res.text().catch(() => `HTTP ${res.status}`));
        const data = await res.json();
        if (!data.authUrl) throw new Error("backend did not return authUrl");
        void openExternal(data.authUrl);
        label.textContent = `${serverName}: continue in browser`;
        action.style.display = "none";
      } catch (err) {
        action.disabled = false;
        action.textContent = "Authenticate";
        label.textContent = `${serverName}: ${err instanceof Error ? err.message : String(err)}`;
      }
    });
    toast.appendChild(action);

    const close = document.createElement("button");
    close.className = "dash-notification__close";
    close.textContent = "×";
    close.title = "Dismiss";
    close.addEventListener("click", () => {
      toast.style.opacity = "0";
      setTimeout(() => toast.remove(), 200);
    });
    toast.appendChild(close);

    this.container.appendChild(toast);
  }

  private showNotification(message: string, style: string = "info"): void {
    const toast = document.createElement("div");
    toast.className = `dash-notification dash-notification--${style}`;
    toast.textContent = message;
    this.container.appendChild(toast);

    setTimeout(() => {
      toast.style.opacity = "0";
      setTimeout(() => toast.remove(), 300);
    }, 3000);
  }

  /**
   * Get the terminal manager for scroll operations.
   */
  getTerminalManager(): TerminalManager | null {
    return this.terminalManager;
  }

  /**
   * Set a custom key handler for the terminal.
   */
  setTerminalKeyHandler(handler: CustomKeyHandler | null): void {
    this.terminalManager?.setCustomKeyHandler(handler);
  }

  /**
   * Toggle between Claude and Manual terminals.
   */
  toggleTerminal(): void {
    this.terminalManager?.toggle();
  }

  /**
   * Switch center pane to a specific agent, or null for primary.
   */
  switchToAgent(agentId: string | null): void {
    this.agentManager?.switchToAgent(agentId);
  }

  /**
   * Cycle through agents.
   */
  cycleAgent(direction: "next" | "prev"): void {
    this.agentManager?.cycleAgent(direction);
  }

  /**
   * Get the agent manager.
   */
  getAgentManager(): AgentManager | null {
    return this.agentManager;
  }

  /**
   * Handle keyboard-triggered agent approval (prefix+y).
   * Context-dependent: approves an agent report if viewing that agent,
   * otherwise approves the most recent pending spawn in the primary chat.
   */
  handleAgentApprove(): void {
    // If viewing an agent in "review" state, approve its report
    const activeState = this.agentManager?.getActiveAgentState();
    const activeId = this.agentManager?.getActiveAgentId();
    if (activeId && activeState === "review") {
      this.ws.sendAgentApproveReport(activeId);
      return;
    }

    const chatPane = this.terminalManager?.getChatPane();
    if (!chatPane) return;

    // Check for pending report review first
    const reportAgentId = chatPane.getPendingReportAgentId();
    if (reportAgentId) {
      chatPane.approveReport(reportAgentId);
      return;
    }

    // Otherwise, approve pending spawn
    const spawnAgentId = chatPane.getPendingApprovalAgentId();
    if (spawnAgentId) {
      chatPane.approveSpawn(spawnAgentId);
    }
  }

  /**
   * Handle keyboard-triggered agent rejection (prefix+n).
   */
  handleAgentReject(): void {
    const activeState = this.agentManager?.getActiveAgentState();
    const activeId = this.agentManager?.getActiveAgentId();
    if (activeId && activeState === "review") {
      this.ws.sendAgentRejectReport(activeId);
      return;
    }

    const chatPane = this.terminalManager?.getChatPane();
    if (!chatPane) return;

    const reportAgentId = chatPane.getPendingReportAgentId();
    if (reportAgentId) {
      chatPane.rejectReport(reportAgentId);
      return;
    }

    const spawnAgentId = chatPane.getPendingApprovalAgentId();
    if (spawnAgentId) {
      chatPane.rejectSpawn(spawnAgentId);
    }
  }

  /**
   * Restore session state.
   */
  private async restoreSession(session: SessionState): Promise<void> {
    if (session.expandedPaths != null && this.fileTree != null) {
      this.fileTree.setExpandedPaths(session.expandedPaths);
      await this.fileTree.loadExpandedChildren();
    }

    if (session.layout != null && this.layout != null) {
      this.layout.setProportions(session.layout);
    }

    if (session.viewerPath != null && this.rightPane != null) {
      // Older sessions saved the viewer path absolute; the tree and the
      // backend both want it relative to the project.
      const viewerPath = this.resolveAndFindFile(session.viewerPath);
      this.rightPane.getViewer().loadFile(viewerPath);
      this.fileTree?.revealFile(viewerPath);
    }
  }

  /**
   * Build current session state.
   */
  private buildSessionState(): Partial<SessionState> {
    return {
      expandedPaths: this.fileTree?.getExpandedPaths() ?? [],
      viewerPath: this.rightPane?.getViewer().getCurrentPath() ?? null,
      layout: this.layout?.getProportions() ?? null,
    };
  }

  /**
   * Resolve a raw file path from a chat link to the best loadable path.
   *
   * Handles: absolute paths within the project (strips prefix), relative paths,
   * and fuzzy recovery when the file isn't in the known file tree.
   */
  private openMemoryForFile(path: string): void {
    const sym = this.memoryPresenceIndex?.getFirstSymbolForFile(path);
    const detail = this.rightPane?.getSymbolDetailPane();
    if (!sym || !detail) return;
    this.rightPane?.setMode("memory-symbol");
    detail.showSymbol(sym);
  }

  private promoteDecisionToDocs(memory: MemoryEntry, symbol: MemorySymbol): void {
    const prompt = buildPromotePrompt(memory, symbol);
    this.terminalManager?.setMode("chat");
    const chatPane = this.terminalManager?.getChatPane();
    chatPane?.prefillInput(prompt);
    chatPane?.focus();
  }

  private resolveAndFindFile(rawPath: string): string {
    // Normalize: strip projectPath prefix from absolute paths
    let normalized = rawPath;
    const base = this.projectPath.endsWith("/")
      ? this.projectPath
      : this.projectPath + "/";
    if (rawPath.startsWith(base)) {
      normalized = rawPath.slice(base.length);
    } else if (rawPath.startsWith("./")) {
      normalized = rawPath.slice(2);
    }

    const knownPaths = this.fileTree?.getFilePaths() ?? [];
    if (knownPaths.length === 0) return normalized;

    // Exact match first
    if (knownPaths.some((p) => p === normalized || p === rawPath)) {
      return knownPaths.find((p) => p === normalized || p === rawPath)!;
    }

    // Fuzzy: find paths that end with the normalized suffix
    const matches = knownPaths.filter((p) => {
      const rel = p.startsWith(base) ? p.slice(base.length) : p;
      return rel === normalized || rel.endsWith("/" + normalized);
    });

    if (matches.length === 1) return matches[0]!;
    if (matches.length > 1) {
      // Prefer the shortest path (fewest extra parent dirs)
      return matches.reduce((a, b) => (a.length <= b.length ? a : b));
    }

    return normalized;
  }

  /**
   * Schedule a debounced session save.
   */
  private scheduleSave(): void {
    if (this.saveTimeout != null) {
      window.clearTimeout(this.saveTimeout);
    }
    this.saveTimeout = window.setTimeout(() => {
      this.saveTimeout = null;
      this.saveSessionNow();
    }, 500);
  }

  /**
   * Save session immediately.
   */
  private saveSessionNow(): void {
    if (this.saveTimeout != null) {
      window.clearTimeout(this.saveTimeout);
      this.saveTimeout = null;
    }
    this.ws.saveSession(this.buildSessionState());
  }

  /**
   * Dispose of all components and resources.
   */
  dispose(): void {
    if (this.saveTimeout != null) {
      window.clearTimeout(this.saveTimeout);
    }
    this.contextStrip?.dispose();

    this.saveSessionNow();

    // Unregister WebSocket handlers
    this.ws.off("startup-status", this.boundHandlers.startupStatus);
    this.ws.off("session-restored", this.boundHandlers.sessionRestored);
    this.ws.off("connected", this.boundHandlers.connected);
    this.ws.off("file-tree", this.boundHandlers.fileTree);
    this.ws.off("disconnected", this.boundHandlers.disconnected);
    this.ws.off("error", this.boundHandlers.error);
    this.ws.off("pty-exited", this.boundHandlers.ptyExited);
    this.ws.off("auth-failed", this.boundHandlers.authFailed);

    try {
      this.agentManager?.dispose();
      this.terminalManager?.dispose();
    } catch (e) {
      // xterm throws if terminal was never fully initialized (e.g. auth
      // failed before the terminal attached to the DOM)
      console.warn(`[${this.name}] Error disposing terminal:`, e);
    }
    this.fileTree?.dispose();
    this.rightPane?.dispose();
    this.dashboardFullPane?.dispose();
    this.layout?.dispose();

    this.container.remove();
  }
}

function splitRoomFragment(
  path: string,
  meta: Record<string, unknown> | undefined,
): { filePath: string; viewMeta: Record<string, unknown> | undefined } {
  const hashIdx = path.indexOf("#room=");
  if (hashIdx === -1) return { filePath: path, viewMeta: meta };
  const roomId = path.slice(hashIdx + 6);
  const filePath = path.slice(0, hashIdx);
  return { filePath, viewMeta: { ...meta, room_id: roomId } };
}

async function loadMapSibling(
  path: string,
  ws: WebSocketClient,
): Promise<Record<string, unknown> | undefined> {
  // Padarax: .../maps/X.json → .../maps/generated/X-map.json
  const mapsM = path.match(/^(.*\/maps\/)(?!generated\/)([^/]+)\.json$/);
  if (mapsM) {
    try {
      const data = JSON.parse(await ws.readFileAsync(`${mapsM[1]}generated/${mapsM[2]}-map.json`));
      return { preview: { component: "graph", data } };
    } catch { /* no sibling */ }
  }
  // Generic: .../worlds/X.json → .../worlds/X-map.json
  if (/\/worlds\/[^/]+\.json$/.test(path)) {
    try {
      const data = JSON.parse(await ws.readFileAsync(path.replace(/\.json$/, "-map.json")));
      return { preview: { component: "graph", data } };
    } catch { /* no sibling */ }
  }
  return undefined;
}


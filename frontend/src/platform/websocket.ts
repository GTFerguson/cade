/**
 * CADE WebSocket client. Wraps the generic BaseWSClient primitive with
 * CADE-specific protocol methods, typed event signatures, and the CADE
 * auth path (remote token, Google id_token, /login redirect).
 */

import { BaseWSClient, type WSAuthFailedEvent } from "@core/platform/ws-client";
import { appendTokenToUrl } from "../auth/tokenManager";
import { getStoredIdToken } from "../auth/googleAuth";
import { apiBase, basePath, config, isRemoteBrowserAccess, isTauri } from "../config/config";
import type { TabGroupDef } from "../tabs/tab-groups";
import { ErrorCode, MessageType, type AnySessionKey } from "@core/platform/protocol";
import type {
  AgentKilledMessage,
  AgentSpawnedMessage,
  AgentStateChangedMessage,
  ChatCompactMessage,
  CompactPreviewMessage,
  ChatHistoryMessage,
  ChatModeChangeMessage,
  ChatStreamMessage,
  ClientMessage,
  ConnectedMessage,
  DashboardClearedMessage,
  DashboardConfigMessage,
  DashboardDataMessage,
  ErrorMessage,
  EventHandler,
  FileDiffMessage,
  FileListMessage,
  LiveSessionInfo,
  PongMessage,
  PtySizeMessage,
  SessionAttentionMessage,
  SessionPrMessage,
  SessionContextMessage,
  GroupChangedMessage,
  SessionListMessage,
  SessionMessagesMessage,
  ReplyResultMessage,
  AnswerResultMessage,
  FileChangesMessage,
  FileChildrenMessage,
  FileContentMessage,
  FileTreeMessage,
  NeovimDiffAvailableMessage,
  NeovimExitedMessage,
  NeovimOutputMessage,
  NeovimOpenDiffMessage,
  NeovimReadyMessage,
  NeovimRpcResponseMessage,
  OutputMessage,
  ProviderListMessage,
  PtyExitedMessage,
  SessionRestoredMessage,
  SessionState,
  SetProjectMessage,
  StartupStatusMessage,
  ViewFileMessage,
} from "../types";

// Must match HANDSHAKE_QUERY_FLAG in backend/websocket.py.
const HANDSHAKE_QUERY_FLAG = "handshake=1";

interface WebSocketEvents {
  connected: ConnectedMessage;
  disconnected: void;
  output: OutputMessage;
  "file-tree": FileTreeMessage;
  "file-children": FileChildrenMessage;
  "browse-children": FileChildrenMessage;
  "file-changes": FileChangesMessage;
  "file-content": FileContentMessage;
  "file-written": { path: string };
  "file-created": { path: string };
  "view-file": ViewFileMessage;
  "session-restored": SessionRestoredMessage;
  "startup-status": StartupStatusMessage;
  "pty-exited": PtyExitedMessage;
  "neovim-ready": NeovimReadyMessage;
  "neovim-output": NeovimOutputMessage;
  "neovim-rpc-response": NeovimRpcResponseMessage;
  "neovim-exited": NeovimExitedMessage;
  "neovim-diff-available": NeovimDiffAvailableMessage;
  "chat-stream": ChatStreamMessage;
  "chat-history": ChatHistoryMessage;
  "chat-mode-change": ChatModeChangeMessage;
  "chat-compact": ChatCompactMessage;
  "compact-preview": CompactPreviewMessage;
  "provider-list": ProviderListMessage;
  "agent-spawned": AgentSpawnedMessage;
  "agent-killed": AgentKilledMessage;
  "agent-state-changed": AgentStateChangedMessage;
  "dashboard-config": DashboardConfigMessage;
  "dashboard-data": DashboardDataMessage;
  "dashboard-cleared": DashboardClearedMessage;
  "dashboard-focus-view": { type: string; view_id: string };
  "dashboard-hide-view": { type: string; view_id: string };
  "dashboard-push-panel": {
    type: string;
    panel: { id: string; title: string; component: string };
    data: Record<string, unknown>[];
  };
  "dashboard-stream-event": {
    type: string;
    channel: string;
    event: Record<string, unknown>;
  };
  "nkrdn-graph": import("../memory/types").NkrdnGraphMessage;
  "nkrdn-select": import("../memory/types").NkrdnSelectMessage;
  "notification": { type: string; message: string; style: string };
  "mcp-status": {
    type: string;
    mcpStatus: Array<{
      name: string;
      authenticated: boolean;
      serverUrl?: string;
      reason?: string;
    }>;
  };
  "pty-size": PtySizeMessage;
  pong: PongMessage;
  "session-list": SessionListMessage;
  "session-messages": SessionMessagesMessage;
  "reply-result": ReplyResultMessage;
  "answer-result": AnswerResultMessage;
  "session-attention": SessionAttentionMessage;
  "session-pr": SessionPrMessage;
  "session-context": SessionContextMessage;
  "group-changed": GroupChangedMessage;
  "file-list": FileListMessage;
  "file-diff": FileDiffMessage;
  error: ErrorMessage;
  "auth-failed": { code: number };
  "google-auth-required": { client_id: string };
  "connection-lost": void;
  "connection-failed": void;
}

// Message types that the base primitive already dispatches by `type`. Events
// in WebSocketEvents that don't map to a wire message type (connection-level
// signals, derived events) need manual bridging — tracked below.
type BridgedEventKey =
  | "connected"
  | "disconnected"
  | "auth-failed"
  | "google-auth-required"
  | "connection-lost"
  | "connection-failed";

// MessageType enum value → WebSocketEvents key mapping for protocol messages
// whose base-primitive dispatch type does not match our event name.
const EVENT_ALIAS: Partial<Record<string, keyof WebSocketEvents>> = {
  [MessageType.BROWSE_CHILDREN]: "browse-children",
};

/** What a tab asks for along with its project. Everything is optional. */
export interface ProjectHandshake {
  /** The session to attach to; a new one is made under this id if none exists. */
  sessionId?: string;
  /** Tab name, shown to other devices listing this backend's sessions. */
  label?: string;
  /** The workspace the tab was last in; null once it has been taken out of one. */
  group?: string | null;
  /** Adapter id of the agent the tab runs. */
  agent?: string;
  /** Start the agent even where the user has asked for idle shells. */
  startAgent?: boolean;
  /** The handoff brief the tab was opened on, as a path inside its project. */
  handoff?: string;
  dashboardFile?: string;
  providerOverride?: string;
  /** What a new session's agent is started with. */
  initialPrompt?: string;
  /** A brief the API chat is primed with. */
  chatHandoff?: string;
}

export class WebSocketClient extends BaseWSClient {
  private remoteAuthToken: string | null;
  private googleIdToken: string | null = null;
  private pendingGoogleAuth: { client_id: string } | null = null;
  // What this tab asks the backend for when it connects: its project and
  // everything about the session it wants there. Kept so that a reconnect
  // asks again for the same thing.
  private project: ({ path: string } & ProjectHandshake) | null = null;

  // Last output sequence seen per terminal, handed back on reconnect so the
  // server replays only the gap. Cleared when the session id changes.
  private lastSeq: Record<string, number> = {};

  // Liveness probe: a backgrounded phone's socket can die without the
  // browser ever firing onclose. On foreground/online we ping, and treat
  // silence as a dead socket.
  private static readonly PONG_TIMEOUT_MS = 3000;
  private pongTimer: number | null = null;
  private livenessArmed = false;
  private readonly onVisibilityChange = () => {
    if (typeof document !== "undefined" && document.visibilityState === "visible") {
      this.probeLiveness();
    }
  };
  private readonly onOnline = () => this.probeLiveness();

  // Bridged subscribers for events that aren't just message-type passthrough.
  private connectedHandlers = new Set<EventHandler<ConnectedMessage>>();
  private disconnectedHandlers = new Set<EventHandler<void>>();
  private authFailedHandlers = new Set<EventHandler<{ code: number }>>();
  private googleAuthHandlers = new Set<EventHandler<{ client_id: string }>>();
  private connectionLostHandlers = new Set<EventHandler<void>>();
  private connectionFailedHandlers = new Set<EventHandler<void>>();

  constructor(url?: string, authToken?: string, maxReconnectAttempts?: number) {
    super({
      ...(url !== undefined && { url }),
      getUrl: () => config.wsUrl,
      isUrlPending: () => config.wsUrlPending,
      maxReconnectAttempts: maxReconnectAttempts ?? config.reconnectMaxAttempts,
      reconnectBaseDelay: config.reconnectBaseDelay,
      reconnectMaxDelay: config.reconnectMaxDelay,
      transformUrl: (resolvedUrl) => this.buildAuthedUrl(resolvedUrl),
    });

    this.remoteAuthToken = authToken ?? null;

    if (typeof document !== "undefined" && typeof window !== "undefined") {
      document.addEventListener("visibilitychange", this.onVisibilityChange);
      window.addEventListener("online", this.onOnline);
    }

    // Route connection-level signals from the base primitive into the
    // CADE-style typed event handlers.
    this.onConnectionLost(() => this.fireBridged("connection-lost", undefined));
    this.onConnectionFailed(() =>
      this.fireBridged("connection-failed", undefined)
    );
    this.onDisconnected(() => this.fireBridged("disconnected", undefined));
  }

  // ---------------------------------------------------------------------
  // Typed event API — layered on top of BaseWSClient.on/off
  // ---------------------------------------------------------------------

  on<K extends keyof WebSocketEvents>(
    event: K,
    handler: EventHandler<WebSocketEvents[K]>
  ): () => void;
  on<T = unknown>(event: string, handler: EventHandler<T>): () => void;
  on(event: string, handler: EventHandler<any>): () => void {
    const bridged = this.bridgedRegister(event, handler);
    if (bridged !== null) {
      return bridged;
    }
    return super.on(event, handler);
  }

  off<K extends keyof WebSocketEvents>(
    event: K,
    handler: EventHandler<WebSocketEvents[K]>
  ): void;
  off<T = unknown>(event: string, handler: EventHandler<T>): void;
  off(event: string, handler: EventHandler<any>): void {
    if (this.bridgedUnregister(event, handler)) {
      return;
    }
    super.off(event, handler);
  }

  private bridgedRegister(
    event: string,
    handler: EventHandler<any>
  ): (() => void) | null {
    switch (event as BridgedEventKey) {
      case "connected":
        this.connectedHandlers.add(handler);
        return () => this.connectedHandlers.delete(handler);
      case "disconnected":
        this.disconnectedHandlers.add(handler);
        return () => this.disconnectedHandlers.delete(handler);
      case "auth-failed":
        this.authFailedHandlers.add(handler);
        return () => this.authFailedHandlers.delete(handler);
      case "google-auth-required":
        this.googleAuthHandlers.add(handler);
        return () => this.googleAuthHandlers.delete(handler);
      case "connection-lost":
        this.connectionLostHandlers.add(handler);
        return () => this.connectionLostHandlers.delete(handler);
      case "connection-failed":
        this.connectionFailedHandlers.add(handler);
        return () => this.connectionFailedHandlers.delete(handler);
    }
    return null;
  }

  private bridgedUnregister(
    event: string,
    handler: EventHandler<any>
  ): boolean {
    switch (event as BridgedEventKey) {
      case "connected":
        this.connectedHandlers.delete(handler);
        return true;
      case "disconnected":
        this.disconnectedHandlers.delete(handler);
        return true;
      case "auth-failed":
        this.authFailedHandlers.delete(handler);
        return true;
      case "google-auth-required":
        this.googleAuthHandlers.delete(handler);
        return true;
      case "connection-lost":
        this.connectionLostHandlers.delete(handler);
        return true;
      case "connection-failed":
        this.connectionFailedHandlers.delete(handler);
        return true;
    }
    return false;
  }

  protected fireBridged<K extends BridgedEventKey>(
    event: K,
    payload: WebSocketEvents[K]
  ): void {
    const target =
      event === "connected"
        ? this.connectedHandlers
        : event === "disconnected"
          ? this.disconnectedHandlers
          : event === "auth-failed"
            ? this.authFailedHandlers
            : event === "google-auth-required"
              ? this.googleAuthHandlers
              : event === "connection-lost"
                ? this.connectionLostHandlers
                : this.connectionFailedHandlers;
    target.forEach((handler) => {
      try {
        (handler as EventHandler<WebSocketEvents[K]>)(payload);
      } catch (e) {
        console.error(`Error in ${event} handler:`, e);
      }
    });
  }

  // ---------------------------------------------------------------------
  // BaseWSClient hooks
  // ---------------------------------------------------------------------

  protected override onOpen(): void {
    console.log("WebSocket connected");

    const message = this.setProjectMessage(true);
    if (message) this.send(message);
  }

  /**
   * The handshake for this tab's project, or null when it has none yet.
   * On connecting it also carries where each terminal's output had got to,
   * so only the gap is replayed, and the seeds a new session starts from
   * (the backend ignores them for a session that already exists).
   */
  private setProjectMessage(connecting: boolean): SetProjectMessage | null {
    const project = this.project;
    if (!project) return null;
    const message: SetProjectMessage = { type: MessageType.SET_PROJECT, path: project.path };
    if (WebSocketClient.pageComesFromBackend()) message.reloadOnUpgrade = true;
    if (project.sessionId !== undefined) message.sessionId = project.sessionId;
    if (project.label !== undefined) message.label = project.label;
    if (project.group != null) message.group = project.group;
    if (project.agent !== undefined) message.agent = project.agent;
    if (project.startAgent) message.startAgent = true;
    if (project.handoff !== undefined) message.handoff = project.handoff;
    if (project.dashboardFile !== undefined) message.dashboardFile = project.dashboardFile;
    if (project.providerOverride !== undefined) message.providerOverride = project.providerOverride;
    if (connecting) {
      if (Object.keys(this.lastSeq).length > 0) message.lastSeq = { ...this.lastSeq };
      if (project.initialPrompt !== undefined) message.initialPrompt = project.initialPrompt;
      if (project.chatHandoff !== undefined) message.chatHandoff = project.chatHandoff;
    }
    return message;
  }

  protected override onClose(event: CloseEvent): void {
    if (event.code === 1008) {
      // Project-level Google gate: server sent `auth-required` just before
      // closing with 1008. Route to Google sign-in instead of generic auth.
      if (this.pendingGoogleAuth) {
        const { client_id } = this.pendingGoogleAuth;
        this.pendingGoogleAuth = null;
        console.warn("WebSocket auth required (1008), showing Google Sign-In");
        this.fireBridged("google-auth-required", { client_id });
        return;
      }

      if (isTauri() || isRemoteBrowserAccess()) {
        console.warn("WebSocket auth rejected (1008), showing auth dialog");
        this.fireBridged("auth-failed", { code: event.code });
      } else {
        console.warn("WebSocket auth rejected (1008), redirecting to login");
        window.location.href = basePath + "/login";
      }
      return;
    }

    super.onClose(event);
  }

  protected override handleMessage(message: unknown): boolean {
    const typed = message as { type?: string; provider?: string; client_id?: string };

    // Out-of-band auth-required frame sent just before a 1008 close. Stash
    // the client_id so onClose can emit google-auth-required with it.
    if (typed.type === "auth-required") {
      if (typed.provider === "google" && typeof typed.client_id === "string") {
        this.pendingGoogleAuth = { client_id: typed.client_id };
      }
      return true;
    }

    // Track fatal errors (PTY spawn failure) so reconnect stops trying.
    if (typed.type === MessageType.ERROR) {
      const err = message as ErrorMessage;
      console.error("Server error:", err.code, err.message);
      if (err.code === ErrorCode.PTY_SPAWN_FAILED) {
        this.setFatal();
      }
      this.dispatch("error", err);
      return true;
    }

    if (typed.type === MessageType.CONNECTED) {
      this.livenessArmed = true;
      const connected = message as ConnectedMessage;
      const known = WebSocketClient.knownBuild;
      WebSocketClient.noteBuild(connected.buildVersion, connected.frontendVersion);
      if (known !== null && known !== WebSocketClient.knownBuild) {
        // Logged by the backend, which is the only record of what a desktop
        // window's page was told and made of it.
        this.sendDiagnostic(
          "build-notice",
          `page was on ${known}, backend now reports build ${connected.buildVersion} interface ${connected.frontendVersion}`,
        );
      }
      this.fireBridged("connected", message as ConnectedMessage);
      return true;
    }

    if (typed.type === MessageType.UPGRADING) {
      // The backend is about to exec a new build with our session's PTY
      // kept open. The socket will drop; the ordinary reconnect brings us
      // back and the new build id then triggers a reload.
      console.log("Backend upgrading in place; expecting a reconnect");
      return true;
    }

    if (typed.type === MessageType.OUTPUT || typed.type === MessageType.SESSION_RESTORED) {
      const framed = message as { sessionKey?: string; seq?: number };
      if (typeof framed.seq === "number") {
        this.lastSeq[framed.sessionKey ?? "claude"] = framed.seq;
      }
      return false;
    }

    if (typed.type === MessageType.PONG) {
      this.clearPongTimer();
      return false;
    }

    if (typed.type === MessageType.PTY_EXITED) {
      const msg = message as PtyExitedMessage;
      console.error("PTY exited:", msg);
      this.dispatch("pty-exited", msg);
      return true;
    }

    // Remap protocol types whose dispatch key differs from the MessageType.
    if (typeof typed.type === "string") {
      const alias = EVENT_ALIAS[typed.type];
      if (alias !== undefined) {
        this.dispatch(alias, message);
        return true;
      }
    }

    return false;
  }

// ---------------------------------------------------------------------
  // URL building (auth token injection)
  // ---------------------------------------------------------------------

  private buildAuthedUrl(url: string): string {
    let urlWithAuth = this.remoteAuthToken
      ? appendTokenToUrl(url, this.remoteAuthToken)
      : appendTokenToUrl(url);

    const googleToken = this.googleIdToken ?? getStoredIdToken();
    if (googleToken) {
      const sep = urlWithAuth.includes("?") ? "&" : "?";
      urlWithAuth = `${urlWithAuth}${sep}google_token=${encodeURIComponent(googleToken)}`;
    }

    // Tells the backend a set-project follows, so it waits for it instead of
    // setting the connection up on its default folder with no session.
    if (this.project) {
      const sep = urlWithAuth.includes("?") ? "&" : "?";
      urlWithAuth = `${urlWithAuth}${sep}${HANDSHAKE_QUERY_FLAG}`;
    }

    return urlWithAuth;
  }

  /**
   * Update the auth token for reconnection after auth failure.
   */
  setAuthToken(token: string): void {
    this.remoteAuthToken = token;
    this.resetReconnectBackoff();
  }

  /**
   * Store a Google id_token to be appended to the WS URL on connect.
   */
  setGoogleIdToken(token: string): void {
    this.googleIdToken = token;
  }

  // ---------------------------------------------------------------------
  // CADE protocol send methods
  // ---------------------------------------------------------------------

  /**
   * `keepSize` sends the input without making this device the terminal's
   * size controller: a one-tap answer is not someone taking over the session.
   */
  sendInput(data: string, sessionKey?: AnySessionKey, opts: { keepSize?: boolean } = {}): void {
    const message = {
      type: MessageType.INPUT,
      data,
      ...(sessionKey !== undefined && { sessionKey }),
      ...(opts.keepSize && { keepSize: true }),
    } as const;
    this.send(message);
  }

  sendResize(cols: number, rows: number, sessionKey?: AnySessionKey): void {
    const message = {
      type: MessageType.RESIZE,
      cols,
      rows,
      ...(sessionKey !== undefined && { sessionKey }),
    } as const;
    this.send(message);
  }

  requestTree(showIgnored?: boolean, root?: string): void {
    const message: { type: string; showIgnored?: boolean; root?: string } = {
      type: MessageType.GET_TREE,
    };
    if (showIgnored !== undefined) {
      message.showIgnored = showIgnored;
    }
    if (root !== undefined) {
      message.root = root;
    }
    this.noteTreeRequest();
    this.send(message as ClientMessage);
  }

  // A tab once re-requested its file tree ~800 times a second with no file
  // changes behind it, and nothing in the frontend showed which caller was
  // looping. When requests burst past the threshold, ship the call stack to
  // the backend log so the next occurrence names its trigger.
  /**
   * Reloading on an upgrade only helps when the page is served by the
   * backend: a browser tab, or a desktop window whose shell loader fetched
   * it from there (it sets __LIVE_FRONTEND__). A desktop window running the
   * copy built into the app would get the same page back and only interrupt
   * the session.
   */
  private static pageComesFromBackend(): boolean {
    return !isTauri() || (window as any).__LIVE_FRONTEND__ === true;
  }

  // The interface build this page's JS belongs to, learned from the first
  // connected message of any tab. One page serves every tab, so this is
  // static. A later connect (any tab) reporting a different one means the
  // backend upgraded itself in place and now serves a newer interface.
  private static knownBuild: string | null = null;
  private static updateReady = false;
  private static updateReadyListeners = new Set<() => void>();

  /**
   * A newer interface is being served than the one this page runs. The page
   * is not replaced there and then: a reload redraws every terminal, and the
   * old interface keeps working against the upgraded backend, so the user
   * picks the moment (reloadForUpdate) or gets it at the next start.
   */
  static onBuildChanged: (from: string, to: string) => void = () => {
    WebSocketClient.updateReady = true;
    for (const listener of WebSocketClient.updateReadyListeners) listener();
  };

  static isUpdateReady(): boolean {
    return WebSocketClient.updateReady;
  }

  /** Called when a newer interface becomes available. Returns an unsubscribe. */
  static onUpdateReady(listener: () => void): () => void {
    WebSocketClient.updateReadyListeners.add(listener);
    return () => WebSocketClient.updateReadyListeners.delete(listener);
  }

  /** Load the newer interface, reopening the tabs without the start screen. */
  static reloadForUpdate(): void {
    WebSocketClient.markResumeAfterUpgrade();
    window.location.reload();
  }

  private static readonly RESUME_AFTER_UPGRADE_KEY = "cade-resume-after-upgrade";

  /**
   * Leave a note for the page that loads next: it replaces this one because
   * the backend upgraded, so it should reopen the tabs without asking.
   */
  static markResumeAfterUpgrade(): void {
    try {
      window.sessionStorage.setItem(WebSocketClient.RESUME_AFTER_UPGRADE_KEY, "1");
    } catch {
      // Without storage the next page shows the start screen, as before.
    }
  }

  /** True once after a reload caused by an upgrade; reading it clears it. */
  static takeResumeAfterUpgrade(): boolean {
    try {
      const marked = window.sessionStorage.getItem(WebSocketClient.RESUME_AFTER_UPGRADE_KEY) === "1";
      window.sessionStorage.removeItem(WebSocketClient.RESUME_AFTER_UPGRADE_KEY);
      return marked;
    } catch {
      return false;
    }
  }

  /**
   * The interface's own identity decides whether the page is stale; an
   * upgrade that only changed the backend leaves it alone. A backend too old
   * to report one is judged by its build id, as before.
   */
  private static noteBuild(backend: string | undefined, frontend: string | undefined): void {
    const build = frontend ?? backend;
    if (!build) return;
    if (WebSocketClient.knownBuild === null) {
      WebSocketClient.knownBuild = build;
      return;
    }
    if (build !== WebSocketClient.knownBuild) {
      const from = WebSocketClient.knownBuild;
      WebSocketClient.knownBuild = build;
      WebSocketClient.onBuildChanged(from, build);
    }
  }

  /** Test hook: forget the build this page was first connected to. */
  static resetKnownBuild(): void {
    WebSocketClient.knownBuild = null;
    WebSocketClient.updateReady = false;
  }

  private static readonly TREE_STORM_THRESHOLD = 20;
  private static readonly TREE_STORM_REPORT_INTERVAL_MS = 10_000;
  private treeRequestWindowStart = 0;
  private treeRequestCount = 0;
  private lastTreeStormReport = -Infinity;

  private noteTreeRequest(): void {
    const now = performance.now();
    if (now - this.treeRequestWindowStart > 1000) {
      this.treeRequestWindowStart = now;
      this.treeRequestCount = 0;
    }
    this.treeRequestCount++;
    if (
      this.treeRequestCount > WebSocketClient.TREE_STORM_THRESHOLD &&
      now - this.lastTreeStormReport > WebSocketClient.TREE_STORM_REPORT_INTERVAL_MS
    ) {
      this.lastTreeStormReport = now;
      const stack = new Error("get-tree storm").stack ?? "(no stack)";
      console.warn("[file-tree] get-tree storm", stack);
      this.sendDiagnostic("get-tree-storm", `${this.treeRequestCount} requests in <1s\n${stack}`);
    }
  }

  /** Put a frontend anomaly in the backend log, where it can be read later. */
  sendDiagnostic(kind: string, detail: string): void {
    this.send({ type: MessageType.CLIENT_DIAGNOSTIC, kind, detail } as unknown as ClientMessage);
  }

  requestPlansList(root?: string): void {
    const message: { type: string; root?: string } = {
      type: MessageType.GET_PLANS_LIST,
    };
    if (root !== undefined) {
      message.root = root;
    }
    this.send(message as ClientMessage);
  }

  requestChildren(path: string, showIgnored?: boolean, root?: string): void {
    const message: { type: string; path: string; showIgnored?: boolean; root?: string } = {
      type: MessageType.GET_CHILDREN,
      path,
    };
    if (showIgnored !== undefined) {
      message.showIgnored = showIgnored;
    }
    if (root !== undefined) {
      message.root = root;
    }
    this.send(message as ClientMessage);
  }

  requestBrowseChildren(path: string): void {
    this.send({
      type: MessageType.BROWSE_CHILDREN,
      path,
    } as ClientMessage);
  }

  requestFile(path: string, root?: string): void {
    this.send({ type: MessageType.GET_FILE, path, ...(root && { root }) });
  }

  readFileAsync(path: string): Promise<string> {
    return new Promise((resolve) => {
      const handle = (msg: FileContentMessage) => {
        if (msg.path === path) {
          this.off("file-content", handle as never);
          resolve(msg.content);
        }
      };
      this.on("file-content", handle as never);
      this.requestFile(path);
    });
  }

  writeFile(path: string, content: string): Promise<void> {
    return new Promise((resolve, reject) => {
      const handleWritten = (message: any) => {
        if (message.path === path) {
          this.off("file-written", handleWritten);
          this.off("error", handleError);
          resolve();
        }
      };

      const handleError = (message: ErrorMessage) => {
        this.off("file-written", handleWritten);
        this.off("error", handleError);
        reject(new Error(message.message));
      };

      this.on("file-written", handleWritten);
      this.on("error", handleError);

      this.send({ type: MessageType.WRITE_FILE, path, content });
    });
  }

  createFile(path: string, content: string = ""): Promise<void> {
    return new Promise((resolve, reject) => {
      const handleCreated = (message: any) => {
        if (message.path === path) {
          this.off("file-created", handleCreated);
          this.off("error", handleError);
          resolve();
        }
      };

      const handleError = (message: ErrorMessage) => {
        this.off("file-created", handleCreated);
        this.off("error", handleError);
        reject(new Error(message.message));
      };

      this.on("file-created", handleCreated);
      this.on("error", handleError);

      this.send({ type: MessageType.CREATE_FILE, path, content });
    });
  }

  saveSession(state: Partial<SessionState>): void {
    this.send({ type: MessageType.SAVE_SESSION, state });
  }

  requestLatestPlan(): void {
    this.send({ type: MessageType.GET_LATEST_PLAN });
  }

  neovimSpawn(filePath?: string, cols?: number, rows?: number): void {
    const msg: Record<string, any> = { type: MessageType.NEOVIM_SPAWN };
    if (filePath !== undefined) {
      msg.filePath = filePath;
    }
    if (cols !== undefined && rows !== undefined) {
      msg.cols = cols;
      msg.rows = rows;
    }
    this.send(msg as any);
  }

  neovimKill(): void {
    this.send({ type: MessageType.NEOVIM_KILL });
  }

  neovimSendInput(data: string): void {
    this.send({ type: MessageType.NEOVIM_INPUT, data });
  }

  neovimSendResize(cols: number, rows: number): void {
    this.send({ type: MessageType.NEOVIM_RESIZE, cols, rows });
  }

  neovimRpc(method: string, args: unknown[], requestId: string): void {
    this.send({ type: MessageType.NEOVIM_RPC, method, args, requestId });
  }

  neovimOpenDiff(filePath: string): void {
    const msg: NeovimOpenDiffMessage = { type: MessageType.NEOVIM_OPEN_DIFF, filePath };
    this.send(msg);
  }

  sendChatCancel(): void {
    this.send({ type: MessageType.CHAT_CANCEL } as any);
  }

  sendChatMessage(content: string, providerId?: string): void {
    const msg: Record<string, any> = {
      type: MessageType.CHAT_MESSAGE,
      content,
    };
    if (providerId !== undefined) {
      msg.providerId = providerId;
    }
    this.send(msg as any);
  }

  sendAgentApprove(agentId: string): void {
    this.send({ type: MessageType.AGENT_APPROVE, agentId } as any);
  }

  sendAgentReject(agentId: string): void {
    this.send({ type: MessageType.AGENT_REJECT, agentId } as any);
  }

  sendAgentMessage(agentId: string, content: string): void {
    this.send({ type: MessageType.AGENT_MESSAGE, agentId, content } as any);
  }

  sendAgentApproveReport(agentId: string): void {
    this.send({ type: MessageType.AGENT_APPROVE_REPORT, agentId } as any);
  }

  sendAgentRejectReport(agentId: string): void {
    this.send({ type: MessageType.AGENT_REJECT_REPORT, agentId } as any);
  }

  sendCompactApprove(): void {
    this.send({ type: MessageType.COMPACT_PREVIEW_RESOLVED, approved: true } as any);
  }

  sendCompactReject(): void {
    this.send({ type: MessageType.COMPACT_PREVIEW_RESOLVED, approved: false } as any);
  }

  sendClear(): void {
    this.send({ type: MessageType.CHAT_CLEAR } as any);
  }

  switchProvider(providerId: string): void {
    this.send({
      type: MessageType.PROVIDER_SWITCH,
      providerId,
    } as any);
  }

  /**
   * Set project directory for this connection. If not connected yet, the
   * path is stored and sent on connect.
   */
  sendSetProject(path: string, handshake: ProjectHandshake = {}): void {
    // Another session's output positions mean nothing for this one.
    if ((handshake.sessionId ?? null) !== (this.project?.sessionId ?? null)) {
      this.lastSeq = {};
    }
    this.project = { path, ...handshake };
    if (this.isConnected()) {
      const message = this.setProjectMessage(false);
      if (message) this.send(message);
    }
  }

  /** Last output sequence seen per terminal (exposed for tests and diagnostics). */
  getLastSeq(): Readonly<Record<string, number>> {
    return this.lastSeq;
  }

  /** Ask the TUI in a terminal to redraw (SIGWINCH nudge on the server). */
  /**
   * Tell the backend the tab's new name, used in session listings and push
   * notifications. Remembered so a reconnect re-sends it with set-project.
   */
  sendSetLabel(label: string): void {
    if (this.project) this.project.label = label;
    this.send({ type: MessageType.SET_LABEL, label } as unknown as ClientMessage);
  }

  /**
   * Move the session to a tab group, or out of its group with null.
   * Remembered so a reconnect to a restarted backend restores it.
   */
  sendSetGroup(group: string | null): void {
    if (this.project) this.project.group = group;
    this.send({ type: MessageType.SET_GROUP, group: group ?? "" } as unknown as ClientMessage);
  }

  /**
   * Tell the backend this tab is being closed, so the session ends with it
   * (unless another device is attached). Sent before disconnecting: a plain
   * disconnect leaves the session running, which is right for a reload and
   * wrong for a tab the user closed.
   */
  sendCloseSession(): void {
    this.send({ type: MessageType.CLOSE_SESSION } as unknown as ClientMessage);
  }

  /** Record a group the backend reported, so a reconnect asks for the same one. */
  noteGroup(group: string | null): void {
    if (this.project) this.project.group = group;
  }

  sendRepaint(sessionKey?: AnySessionKey): void {
    this.send({
      type: MessageType.REPAINT,
      ...(sessionKey !== undefined && { sessionKey }),
    });
  }

  /** Flat project file list for search; answered by `file-list`. */
  requestFileList(root?: string): void {
    this.send({
      type: MessageType.LIST_FILES,
      ...(root !== undefined && { root }),
    });
  }

  /** Git diff of one file against HEAD; answered by `file-diff`. */
  requestFileDiff(path: string, root?: string): void {
    this.send({
      type: MessageType.GET_FILE_DIFF,
      path,
      ...(root !== undefined && { root }),
    });
  }

  /**
   * Request the live sessions on this backend; answered by `session-list`.
   * With `screens`, each session waiting on input carries its agent's screen.
   */
  requestSessionList(options: { screens?: boolean } = {}): void {
    this.send({ type: MessageType.LIST_SESSIONS, ...(options.screens && { screens: true }) });
  }

  /**
   * Submit a reply to any session's agent on this backend, whether or not
   * this device has a tab on it; the backend types it in as one paste and
   * Enter, without taking over the terminal's size, and answers with
   * `reply-result`. False when not connected: nothing was sent.
   */
  replySession(sessionId: string, text: string): boolean {
    if (!this.isConnected()) return false;
    this.send({ type: MessageType.REPLY_SESSION, sessionId, text });
    return true;
  }

  /**
   * Pick an option of the dialog a session's agent waits on, by its key,
   * whether or not this device has a tab on it. The backend types the key
   * only if the dialog still shows `label` under it, and answers with
   * `answer-result`. False when not connected: nothing was sent.
   */
  answerSession(sessionId: string, key: string, label: string): boolean {
    if (!this.isConnected()) return false;
    this.send({ type: MessageType.ANSWER_SESSION, sessionId, key, label });
    return true;
  }

  /**
   * Ask for a page of a session's recent messages; answered by
   * `session-messages`. False when not connected, so the caller asks again
   * later instead of waiting for an answer that will not come.
   */
  requestSessionMessages(sessionId: string, before?: number): boolean {
    if (!this.isConnected()) return false;
    this.send({ type: MessageType.GET_SESSION_MESSAGES, sessionId, ...(before !== undefined && { before }) });
    return true;
  }

  /** Fetch the live sessions on this backend over HTTP, for callers without a socket. */
  static async fetchSessionList(): Promise<LiveSessionInfo[]> {
    const res = await fetch(`${apiBase()}/api/sessions`, { credentials: "include" });
    if (!res.ok) return [];
    const body = (await res.json()) as { sessions?: LiveSessionInfo[] };
    return body.sessions ?? [];
  }

  /** Tab group definitions held by the backend this page is served from. */
  static async fetchTabGroups(): Promise<TabGroupDef[]> {
    const res = await fetch(`${apiBase()}/api/tab-groups`, { credentials: "include" });
    if (!res.ok) return [];
    const body = (await res.json()) as { groups?: TabGroupDef[] };
    return body.groups ?? [];
  }

  /** Replace the backend's tab group definitions. Returns false when it refused. */
  static async saveTabGroups(groups: TabGroupDef[]): Promise<boolean> {
    const res = await fetch(`${apiBase()}/api/tab-groups`, {
      method: "PUT",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ groups }),
    });
    return res.ok;
  }

  /**
   * Check that the socket is really alive. Connected: ping and expect a
   * pong; silence means the socket is dead, so reconnect. Waiting on a
   * backoff timer: reconnect right away instead.
   */
  probeLiveness(): void {
    if (!this.livenessArmed) return;
    const state = this.getState();
    if (state === "connected") {
      if (this.pongTimer !== null) return;
      this.send({ type: MessageType.PING, t: Date.now() });
      this.pongTimer = window.setTimeout(() => {
        this.pongTimer = null;
        console.warn("Liveness ping unanswered; reconnecting");
        this.reconnectNow();
      }, WebSocketClient.PONG_TIMEOUT_MS);
    } else if (state === "disconnected") {
      this.reconnectNow();
    }
  }

  override disconnect(): void {
    // A tab closing its socket must not be revived by a later probe.
    this.livenessArmed = false;
    this.clearPongTimer();
    super.disconnect();
  }

  private clearPongTimer(): void {
    if (this.pongTimer !== null) {
      window.clearTimeout(this.pongTimer);
      this.pongTimer = null;
    }
  }

  /** Dev-only: fire a synthetic inbound event as if received from the server. */
  injectEvent(type: string, data: unknown): void {
    if (!import.meta.env.DEV) return;
    // "connected" and other lifecycle events use a dedicated bridged handler
    // set, not the base-class dispatch registry. Route accordingly.
    const BRIDGED: ReadonlySet<string> = new Set([
      "connected", "disconnected", "auth-failed",
      "google-auth-required", "connection-lost", "connection-failed",
    ]);
    if (BRIDGED.has(type)) {
      this.fireBridged(type as BridgedEventKey, data as never);
    } else {
      this.dispatch(type, data);
    }
  }

}

// Re-export for consumers that imported the event-payload shape by name.
export type { WSAuthFailedEvent };

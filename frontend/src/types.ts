/**
 * TypeScript interfaces for CADE frontend.
 */

import type { ErrorCodeValue, MessageTypeValue, AnySessionKey } from "@core/platform/protocol";
import type { UserConfig } from "./config/user-config";

// Portable lifecycle + event primitives live in core. Re-exported here so
// existing CADE code can keep importing from "../types" / "./types".
export type { Component, EventHandler, EventEmitter } from "@core/types";

/**
 * Represents a file or directory in the file tree.
 */
export interface FileNode {
  name: string;
  path: string;
  type: "file" | "directory";
  children?: FileNode[];
  modified?: number;
  hasMore?: boolean;
}

/**
 * Base message structure.
 */
export interface BaseMessage {
  type: MessageTypeValue;
}

/**
 * Terminal input message (client -> server).
 */
export interface InputMessage extends BaseMessage {
  type: "input";
  data: string;
  sessionKey?: AnySessionKey;
  /** Input that must not make this device the terminal's size controller. */
  keepSize?: boolean;
}

/**
 * Terminal resize message (client -> server).
 */
export interface ResizeMessage extends BaseMessage {
  type: "resize";
  cols: number;
  rows: number;
  sessionKey?: AnySessionKey;
}

/**
 * Get file request (client -> server).
 */
export interface GetFileMessage extends BaseMessage {
  type: "get-file";
  path: string;
}

/**
 * Get tree request (client -> server).
 */
export interface GetTreeMessage extends BaseMessage {
  type: "get-tree";
  showIgnored?: boolean;
}

/**
 * Get latest plan request (client -> server).
 */
export interface GetLatestPlanMessage extends BaseMessage {
  type: "get-latest-plan";
}

/**
 * Get directory children request (client -> server).
 */
export interface GetChildrenMessage extends BaseMessage {
  type: "get-children";
  path: string;
  showIgnored?: boolean;
}

export interface BrowseChildrenMessage extends BaseMessage {
  type: "browse-children";
  path: string;
}

export interface BrowseChildrenResponseMessage extends BaseMessage {
  type: "browse-children";
  path: string;
  children: FileNode[];
}

/**
 * Write file request (client -> server).
 */
export interface WriteFileMessage extends BaseMessage {
  type: "write-file";
  path: string;
  content: string;
}

/**
 * Create file request (client -> server).
 */
export interface CreateFileMessage extends BaseMessage {
  type: "create-file";
  path: string;
  content: string;
}

/**
 * Layout pane proportions.
 */
export interface LayoutProportions {
  fileTree: number;
  terminal: number;
  viewer: number;
}

/**
 * Session state for persistence.
 */
export interface SessionState {
  version: number;
  expandedPaths: string[];
  viewerPath: string | null;
  viewerPlanPath: string | null;
  viewerHidden: boolean;
  layout: LayoutProportions | null;
}

/**
 * Save session request (client -> server).
 */
export interface SaveSessionMessage extends BaseMessage {
  type: "save-session";
  state: Partial<SessionState>;
}

/**
 * Set project directory (client -> server).
 */
export interface SetProjectMessage extends BaseMessage {
  type: "set-project";
  path: string;
  sessionId?: string;
  /** Whether `label` is a name the user typed rather than the agent's title. */
  labelCustom?: boolean;
  /**
   * Set when reloading this page would fetch a newer frontend, i.e. the
   * backend serves it. The server then reports its build id, and a change
   * between connects reloads the page.
   */
  reloadOnUpgrade?: boolean;
  /** Start the tab's agent even where the user has asked for idle shells. */
  startAgent?: boolean;
  /** The handoff brief the tab was opened on, as a path inside its project. */
  handoff?: string;
  /** What a new session's agent is started with; read once, by the session being created. */
  initialPrompt?: string;
  /** A brief the API chat is primed with; read once, likewise. */
  chatHandoff?: string;
  /** Tab name, shown to other devices listing this backend's sessions. */
  label?: string;
  /** Tab group the tab was last in. Only a session being created takes it. */
  group?: string;
  /** Adapter id of the agent the tab runs. Only a session being created takes it. */
  agent?: string;
  /**
   * Last output sequence seen per terminal. On reconnect the server replays
   * only what came after it instead of the whole scrollback.
   */
  lastSeq?: Record<string, number>;
  /**
   * Optional override for launch.yml's dashboard_file. Path relative to
   * the project root (or absolute). Driven by the ?dashboard= URL param
   * so a project that ships multiple dashboards can be opened on any
   * one of them via URL without editing launch.yml.
   */
  dashboardFile?: string;
  /**
   * Optional override for launch.yml's `provider:` block. Driven by the
   * ?provider= URL param. Today the only recognised value is "none",
   * which skips the project-local provider registration so the session
   * falls back to CADE's normal Claude Code chat instead of the
   * project's game/agent backend. Useful when a single project ships a
   * game-mode launch preset but you want to open it for authoring/admin.
   */
  providerOverride?: string;
}

/**
 * Terminal output message (server -> client).
 */
export interface OutputMessage extends BaseMessage {
  type: "output";
  data: string;
  sessionKey?: AnySessionKey;
  /** Position in the terminal's output stream; absent on synthetic frames. */
  seq?: number;
}

/**
 * The PTY's current size and which connection owns it. Clients that are
 * not the controller render at this size rather than their own fit.
 */
export interface PtySizeMessage extends BaseMessage {
  type: "pty-size";
  sessionKey: AnySessionKey;
  cols: number;
  rows: number;
  controller: string | null;
}

export interface PongMessage extends BaseMessage {
  type: "pong";
  t?: number;
}

export interface LiveTerminalInfo {
  alive: boolean;
  exited: boolean;
  cols: number | null;
  rows: number | null;
  lastSeq: number;
  controller: string | null;
}

/** One live PTY session on a backend, as listed for adoption by another device. */
/**
 * A session that was running when the backend last stopped and has not been
 * reopened: opening a tab under its id brings its agent and conversation back.
 */
export interface SavedSessionInfo {
  id: string;
  label: string | null;
  labelCustom?: boolean;
  title?: string | null;
  group?: string | null;
  projectPath: string;
  agent: string;
  savedAt: number;
}

export interface LiveSessionInfo {
  id: string;
  label: string | null;
  /** Whether the label is a name the user typed. Absent from older backends. */
  labelCustom?: boolean;
  /** The agent's name for the session, read from its terminal by the backend. Absent from older backends. */
  title?: string | null;
  /** Name of the session's tab group. Absent from backends that predate groups. */
  group?: string | null;
  projectPath: string;
  agent: string;
  createdAt: number;
  lastActivity: number;
  alive: boolean;
  clients: number;
  attention?: AttentionState;
  attentionMessage?: string | null;
  /** What a waiting agent wants. Absent from older backends. */
  attentionKind?: AttentionKind;
  /** When the session entered its attention state, in seconds. Absent from older backends. */
  attentionAt?: number;
  /** The pull request for the session's branch. Absent from older backends. */
  pullRequest?: import("./tabs/pull-request").PullRequestSummary | null;
  terminals: Record<string, LiveTerminalInfo>;
  /**
   * The agent's screen as rows of text, rendered by the backend. Only on a
   * session waiting on input, and only when the listing asked for screens.
   */
  screen?: string[];
}

export interface SessionListMessage extends BaseMessage {
  type: "session-list";
  sessions: LiveSessionInfo[];
}

export type AttentionState = "input" | "idle" | "working" | null;

/** What a waiting agent wants of the user; null when it did not say. */
export type AttentionKind = "permission" | "question" | null;

/** Another device moved the session to a tab group, or out of one. */
export interface GroupChangedMessage extends BaseMessage {
  type: "group-changed";
  sessionId: string;
  group: string | null;
}

/** The pull request for the branch a session works on, or null for none. */
export interface SessionPrMessage extends BaseMessage {
  type: "session-pr";
  sessionId: string;
  pr: import("./tabs/pull-request").PullRequestSummary | null;
}

/** Branch, pending work and latest handoff of a session's project, or null. */
export interface SessionContextMessage extends BaseMessage {
  type: "session-context";
  sessionId: string;
  context: import("./tabs/context-strip").SessionContext | null;
}

/** The session was ended from another device; a tab on it closes. */
export interface SessionEndedMessage extends BaseMessage {
  type: "session-ended";
  sessionId: string;
}

/** The agent in a session is waiting for the user, finished, or working again. */
export interface SessionAttentionMessage extends BaseMessage {
  type: "session-attention";
  sessionId: string;
  attention: AttentionState;
  message?: string | null;
  /** What a waiting agent wants. Absent from older backends. */
  kind?: AttentionKind;
}

/** Flat list of project files for fuzzy search. */
export interface FileListMessage extends BaseMessage {
  type: "file-list";
  root?: string | null;
  files: string[];
  truncated: boolean;
}

/** Git diff of one file against HEAD. */
export interface FileDiffMessage extends BaseMessage {
  type: "file-diff";
  path: string;
  diff: string;
  untracked: boolean;
  error?: string;
}

/**
 * File tree response (server -> client).
 */
export interface FileTreeMessage extends BaseMessage {
  type: "file-tree";
  data: FileNode[];
}

/**
 * Directory children response (server -> client).
 */
export interface FileChildrenMessage extends BaseMessage {
  type: "file-children";
  path: string;
  children: FileNode[];
}

export interface FileChange {
  event: "created" | "modified" | "deleted";
  path: string;
  /** Directory or file; null when the backend could not tell (deleted paths). */
  isDir?: boolean | null;
  /** Hidden by the project's .gitignore. */
  ignored?: boolean;
}

/**
 * File changes (server -> client), one message per watcher burst. A burst can
 * hold thousands of paths, so handlers should act once per message.
 */
export interface FileChangesMessage extends BaseMessage {
  type: "file-changes";
  changes: FileChange[];
}

/**
 * File content response (server -> client).
 */
/** How `content` is encoded: text, base64 bytes, or nothing (over the preview cap). */
export type FileContentEncoding = "utf-8" | "base64" | "none";

export interface FileContentMessage extends BaseMessage {
  type: "file-content";
  path: string;
  content: string;
  fileType: string;
  encoding?: FileContentEncoding;
  size?: number;
  mime?: string;
}

/**
 * View file message (server -> client).
 * Pushed from CLI `cade view` command to display external files.
 */
export interface ViewFileMessage extends BaseMessage {
  type: "view-file";
  path: string;
  content: string;
  fileType: string;
  encoding?: FileContentEncoding;
  size?: number;
  mime?: string;
  isPlan?: boolean;
}

/**
 * Error message (server -> client).
 */
export interface ErrorMessage extends BaseMessage {
  type: "error";
  code: ErrorCodeValue;
  message: string;
}

/**
 * Project-local launch preset sent by the backend on connect.
 * Loaded from .cade/launch.yml in the project root. URL query params
 * on the frontend override any field here (URL wins on conflict).
 */
export interface ViewerSpec {
  pattern: string;
  viewer: string;
}

export interface LaunchPreset {
  enhanced?: boolean;         // toggle enhanced-mode ChatPane on connect
  spawn?: string;             // shell command to run in the manual terminal
  view?: string;              // dashboard view id to preselect (not yet implemented)
  hide_tree?: boolean;        // hide the file-tree pane on startup
  kiosk_mode?: boolean;       // disable terminal, shell, and CC features for locked-down deployment
  viewers?: ViewerSpec[];     // file-path patterns → named viewer components
}

/**
 * Connected message (server -> client).
 */
export interface CliAgentInfo {
  id: string;
  displayName: string;
  capabilities: {
    mcp: boolean;
    hooks: boolean;
    permissions: boolean;
    sessionResolution: boolean;
    handoffResume: boolean;
  };
}

export interface ConnectedMessage extends BaseMessage {
  type: "connected";
  workingDir: string;
  session?: SessionState;
  config?: UserConfig;
  sessionRestored?: boolean;
  /**
   * The session was recreated after the backend stopped, with its agent
   * relaunched on the conversation it had. Absent from an older backend.
   */
  reopened?: boolean;
  idleSeconds?: number;
  wslHealthy?: boolean;
  providers?: ProviderInfo[];
  defaultProvider?: string;
  chatMode?: string;
  launchPreset?: LaunchPreset;
  slashCommands?: Array<{ name: string; description: string }>;
  connectionId?: string;
  /**
   * The session's tab group, null for none. Absent from a backend that
   * predates groups, in which case the tab keeps the group it has.
   */
  group?: string | null;
  /** Identity of the backend build; a change between connects means an in-place upgrade. */
  buildVersion?: string;
  /** Identity of the interface the backend serves; absent from a backend that predates it. */
  frontendVersion?: string;
  cliAgent?: CliAgentInfo;
  mcpStatus?: Array<{
    name: string;
    authenticated: boolean;
    serverUrl?: string;
    reason?: string;
  }>;
}

/**
 * Session restored message (server -> client).
 * Sent when reconnecting to an existing PTY session.
 */
export interface SessionRestoredMessage extends BaseMessage {
  type: "session-restored";
  sessionId: string;
  scrollback: string;
  sessionKey?: AnySessionKey;
  /** Sequence the scrollback runs up to. */
  seq?: number;
  /** The PTY size the scrollback was drawn for, when the backend knows it. */
  cols?: number;
  rows?: number;
}

/**
 * Startup status message (server -> client).
 * Sent during initialization to update splash screen.
 */
export interface StartupStatusMessage extends BaseMessage {
  type: "startup-status";
  message: string;
}

/**
 * PTY exited message (server -> client).
 * Sent when the terminal process dies unexpectedly.
 */
export interface PtyExitedMessage extends BaseMessage {
  type: "pty-exited";
  code: string;
  message: string;
  sessionKey?: AnySessionKey;
}

/**
 * File written confirmation (server -> client).
 */
export interface FileWrittenMessage extends BaseMessage {
  type: "file-written";
  path: string;
}

/**
 * File created confirmation (server -> client).
 */
export interface FileCreatedMessage extends BaseMessage {
  type: "file-created";
  path: string;
}

/**
 * One plan or handoff doc surfaced in the Plans & Handoffs pane.
 */
export interface PlanEntry {
  name: string;
  relPath: string;
  modified: number;
  title: string;
  isLatest?: boolean;
}

export interface PlansListMessage extends BaseMessage {
  root: string;
  plans: PlanEntry[];
  handoffs: PlanEntry[];
}

/**
 * Neovim spawn request (client -> server).
 */
export interface NeovimSpawnMessage extends BaseMessage {
  type: "neovim-spawn";
  filePath?: string;
}

/**
 * Neovim kill request (client -> server).
 */
export interface NeovimKillMessage extends BaseMessage {
  type: "neovim-kill";
}

/**
 * Neovim terminal input (client -> server).
 */
export interface NeovimInputMessage extends BaseMessage {
  type: "neovim-input";
  data: string;
}

/**
 * Neovim terminal resize (client -> server).
 */
export interface NeovimResizeMessage extends BaseMessage {
  type: "neovim-resize";
  cols: number;
  rows: number;
}

/**
 * Neovim RPC command (client -> server).
 */
export interface NeovimRpcMessage extends BaseMessage {
  type: "neovim-rpc";
  method: string;
  args: unknown[];
  requestId: string;
}

/**
 * Neovim ready notification (server -> client).
 */
export interface NeovimReadyMessage extends BaseMessage {
  type: "neovim-ready";
  pid: number;
}

/**
 * Neovim terminal output (server -> client).
 */
export interface NeovimOutputMessage extends BaseMessage {
  type: "neovim-output";
  data: string;
}

/**
 * Neovim RPC response (server -> client).
 */
export interface NeovimRpcResponseMessage extends BaseMessage {
  type: "neovim-rpc-response";
  requestId: string;
  result?: unknown;
  error?: string;
}

/**
 * Neovim exited notification (server -> client).
 */
export interface NeovimExitedMessage extends BaseMessage {
  type: "neovim-exited";
  exitCode: number;
}

/**
 * Diff available for a file (server -> client).
 * Sent after each agent write/edit so the frontend can show a diff button.
 */
export interface NeovimDiffAvailableMessage extends BaseMessage {
  type: "neovim-diff-available";
  filePath: string;
  hunkCount: number;
  added: number;
  removed: number;
}

/**
 * Request to open diff view for a file (client -> server).
 */
export interface NeovimOpenDiffMessage extends BaseMessage {
  type: "neovim-open-diff";
  filePath: string;
}

// --- Chat types ---

/**
 * Provider information returned by the backend.
 */
export interface ProviderInfo {
  name: string;
  model: string;
  type: "api" | "cli" | "claude-code";
  capabilities: {
    streaming: boolean;
    tool_use: boolean;
    vision: boolean;
  };
}

/**
 * Chat message (client -> server).
 */
export interface ChatMessageRequest extends BaseMessage {
  type: "chat-message";
  content: string;
  providerId?: string;
}

/**
 * Chat cancel (client -> server).
 */
export interface ChatCancelMessage extends BaseMessage {
  type: "chat-cancel";
}

/**
 * Provider switch (client -> server).
 */
export interface ProviderSwitchMessage extends BaseMessage {
  type: "provider-switch";
  providerId: string;
}

/**
 * Chat stream event (server -> client).
 */
export interface ChatStreamMessage extends BaseMessage {
  type: "chat-stream";
  event: "text-delta" | "done" | "error" | "tool-use-start" | "tool-result" | "thinking-delta" | "system-info" | "user-message" | "agent-approval-request" | "agent-approval-resolved" | "report-review-request" | "permission-request" | "permission-resolved";
  content?: string;
  // done: usage sums every model call in the reply (cost); contextTokens is
  // the last call's prompt plus completion (how full the context window is).
  usage?: Record<string, number>;
  contextTokens?: number;
  message?: string;
  toolId?: string;
  toolName?: string;
  toolInput?: Record<string, unknown>;
  status?: string;
  cancelled?: boolean;
  cost?: number;
  agentId?: string;
  // system-info fields
  model?: string;
  sessionId?: string;
  tools?: string[];
  slashCommands?: Array<{ name: string; description: string }>;
  modes?: Record<string, { label: string; color: string }>;
  contextBudget?: { warn: number; danger: number; window: number };
  version?: string;
  // agent approval fields
  targetAgentId?: string;
  name?: string;
  task?: string;
  mode?: string;
  resolution?: string;
  // report review fields
  report?: string;
  // permission prompt fields
  requestId?: string;
  description?: string;
  decision?: string;
}

/**
 * Chat history replay (server -> client).
 */
export interface ChatHistoryMessage extends BaseMessage {
  type: "chat-history";
  messages: Array<{ role: string; content: string }>;
}

/**
 * Chat mode change (server -> client).
 */
export interface ChatModeChangeMessage extends BaseMessage {
  type: "chat-mode-change";
  mode: string;
  orchestrator?: boolean;
}

export interface ChatCompactMessage extends BaseMessage {
  type: "chat-compact";
  context: string;
  filePath?: string | null;
}

export interface CompactPreviewMessage extends BaseMessage {
  type: "compact-preview";
  filePath: string | null;
  content: string;
}

/**
 * Agent spawned (server -> client).
 */
export interface AgentSpawnedMessage extends BaseMessage {
  type: "agent-spawned";
  agentId: string;
  name: string;
  task: string;
  mode: string;
  parentAgentId?: string;
}

/**
 * Agent killed (server -> client).
 */
export interface AgentKilledMessage extends BaseMessage {
  type: "agent-killed";
  agentId: string;
}

/**
 * Agent state changed (server -> client).
 */
export interface AgentStateChangedMessage extends BaseMessage {
  type: "agent-state-changed";
  agentId: string;
  state: string;
}

/**
 * Provider list (server -> client).
 */
export interface ProviderListMessage extends BaseMessage {
  type: "provider-list";
  providers: ProviderInfo[];
  default?: string;
}

/**
 * Union of all client -> server messages.
 */
export type ClientMessage =
  | InputMessage
  | ResizeMessage
  | GetFileMessage
  | GetTreeMessage
  | GetChildrenMessage
  | BrowseChildrenMessage
  | GetLatestPlanMessage
  | WriteFileMessage
  | CreateFileMessage
  | SaveSessionMessage
  | SetProjectMessage
  | ChatMessageRequest
  | ChatCancelMessage
  | ProviderSwitchMessage
  | NeovimSpawnMessage
  | NeovimKillMessage
  | NeovimInputMessage
  | NeovimResizeMessage
  | NeovimRpcMessage
  | DashboardGetConfigMessage
  | DashboardGetDataMessage
  | DashboardActionMessage;

// Dashboard messages
export interface DashboardGetConfigMessage {
  type: typeof import("@core/platform/protocol").MessageType.DASHBOARD_GET_CONFIG;
}
export interface DashboardGetDataMessage {
  type: typeof import("@core/platform/protocol").MessageType.DASHBOARD_GET_DATA;
  sourceId?: string;
}
export interface DashboardActionMessage {
  type: typeof import("@core/platform/protocol").MessageType.DASHBOARD_ACTION;
  action: string;
  source: string;
  entityId?: string;
  patch?: Record<string, unknown>;
}
export interface DashboardConfigMessage {
  type: typeof import("@core/platform/protocol").MessageType.DASHBOARD_CONFIG;
  config: import("./dashboard/types").DashboardConfig;
}
export interface DashboardDataMessage {
  type: typeof import("@core/platform/protocol").MessageType.DASHBOARD_DATA;
  sources: Record<string, Record<string, unknown>[]>;
}
export interface DashboardClearedMessage {
  type: typeof import("@core/platform/protocol").MessageType.DASHBOARD_CLEARED;
}

/**
 * Union of all server -> client messages.
 */
export type ServerMessage =
  | OutputMessage
  | FileTreeMessage
  | FileChildrenMessage
  | BrowseChildrenResponseMessage
  | FileChangesMessage
  | FileContentMessage
  | FileWrittenMessage
  | FileCreatedMessage
  | ViewFileMessage
  | ErrorMessage
  | ConnectedMessage
  | SessionRestoredMessage
  | StartupStatusMessage
  | PtyExitedMessage
  | ChatStreamMessage
  | ChatHistoryMessage
  | ChatModeChangeMessage
  | ChatCompactMessage
  | CompactPreviewMessage
  | ProviderListMessage
  | NeovimReadyMessage
  | NeovimOutputMessage
  | NeovimRpcResponseMessage
  | NeovimExitedMessage
  | AgentSpawnedMessage
  | AgentKilledMessage
  | AgentStateChangedMessage
  | DashboardConfigMessage
  | DashboardDataMessage
  | DashboardClearedMessage
  | { type: "dashboard-push-panel"; panel: { id: string; title: string; component: string }; data: Record<string, unknown>[] }
  | { type: "dashboard-stream-event"; channel: string; event: Record<string, unknown> }
  | { type: "notification"; message: string; style: string };


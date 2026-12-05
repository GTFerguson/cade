/**
 * WebSocket protocol message types - mirrors backend/protocol.py
 *
 * This is the single source of truth for message types on the client side.
 * Keep in sync with backend/protocol.py.
 */

export const SessionKey = {
  CLAUDE: "claude",
  MANUAL: "manual",
} as const;

export type SessionKeyValue = (typeof SessionKey)[keyof typeof SessionKey];

/**
 * Accepts both well-known session keys and dynamic agent keys like "agent-tests".
 */
export type AnySessionKey = SessionKeyValue | string;

export const MessageType = {
  // Client -> Server
  INPUT: "input",
  RESIZE: "resize",
  CHAT_MESSAGE: "chat-message",
  CHAT_CANCEL: "chat-cancel",
  PROVIDER_SWITCH: "provider-switch",
  GET_FILE: "get-file",
  GET_TREE: "get-tree",
  WRITE_FILE: "write-file",
  CREATE_FILE: "create-file",
  SAVE_SESSION: "save-session",
  SET_PROJECT: "set-project",
  GET_LATEST_PLAN: "get-latest-plan",
  GET_PLANS_LIST: "get-plans-list",
  GET_CHILDREN: "get-children",
  BROWSE_CHILDREN: "browse-children",
  CLIENT_DIAGNOSTIC: "client-diagnostic",
  SET_LABEL: "set-label",
  SET_GROUP: "set-group",
  CLOSE_SESSION: "close-session",
  PING: "ping",
  REPAINT: "repaint",
  LIST_SESSIONS: "list-sessions",
  REPLY_SESSION: "reply-session",
  ANSWER_SESSION: "answer-session",
  GET_SESSION_MESSAGES: "get-session-messages",
  SESSION_MESSAGES: "session-messages",
  LIST_FILES: "list-files",
  GET_FILE_DIFF: "get-file-diff",

  // Server -> Client
  OUTPUT: "output",
  PONG: "pong",
  PTY_SIZE: "pty-size",
  SESSION_LIST: "session-list",
  REPLY_RESULT: "reply-result",
  ANSWER_RESULT: "answer-result",
  SESSION_ATTENTION: "session-attention",
  SESSION_PR: "session-pr",
  SESSION_CONTEXT: "session-context",
  GROUP_CHANGED: "group-changed",
  FILE_LIST: "file-list",
  FILE_DIFF: "file-diff",
  FILE_TREE: "file-tree",
  FILE_CHILDREN: "file-children",
  FILE_CHANGES: "file-changes",
  FILE_CONTENT: "file-content",
  FILE_WRITTEN: "file-written",
  FILE_CREATED: "file-created",
  VIEW_FILE: "view-file",
  PLANS_LIST: "plans-list",
  ERROR: "error",
  CONNECTED: "connected",
  UPGRADING: "upgrading",
  SESSION_RESTORED: "session-restored",
  STARTUP_STATUS: "startup-status",
  PTY_EXITED: "pty-exited",

  // Chat - Server -> Client
  CHAT_STREAM: "chat-stream",
  CHAT_HISTORY: "chat-history",
  CHAT_MODE_CHANGE: "chat-mode-change",
  CHAT_COMPACT: "chat-compact",
  COMPACT_PREVIEW: "compact-preview",
  PROVIDER_LIST: "provider-list",

  // Chat - Client -> Server
  COMPACT_PREVIEW_RESOLVED: "compact-preview-resolved",
  CHAT_CLEAR: "chat-clear",

  // Orchestrator - Client -> Server
  AGENT_APPROVE: "agent-approve",
  AGENT_REJECT: "agent-reject",
  AGENT_APPROVE_REPORT: "agent-approve-report",
  AGENT_REJECT_REPORT: "agent-reject-report",
  AGENT_MESSAGE: "agent-message",

  // Orchestrator - Server -> Client
  AGENT_SPAWNED: "agent-spawned",
  AGENT_KILLED: "agent-killed",
  AGENT_STATE_CHANGED: "agent-state-changed",

  // Neovim - Client -> Server
  NEOVIM_SPAWN: "neovim-spawn",
  NEOVIM_KILL: "neovim-kill",
  NEOVIM_INPUT: "neovim-input",
  NEOVIM_RESIZE: "neovim-resize",
  NEOVIM_RPC: "neovim-rpc",
  NEOVIM_OPEN_DIFF: "neovim-open-diff",

  // Neovim - Server -> Client
  NEOVIM_READY: "neovim-ready",
  NEOVIM_OUTPUT: "neovim-output",
  NEOVIM_RPC_RESPONSE: "neovim-rpc-response",
  NEOVIM_EXITED: "neovim-exited",
  NEOVIM_DIFF_AVAILABLE: "neovim-diff-available",

  // Permissions - Client -> Server
  PERMISSION_APPROVE: "permission-approve",
  PERMISSION_DENY: "permission-deny",

  // Dashboard - Client -> Server
  DASHBOARD_GET_CONFIG: "dashboard-get-config",
  DASHBOARD_GET_DATA: "dashboard-get-data",
  DASHBOARD_ACTION: "dashboard-action",

  // Dashboard - Server -> Client
  DASHBOARD_CONFIG: "dashboard-config",
  DASHBOARD_DATA: "dashboard-data",
  DASHBOARD_CLEARED: "dashboard-cleared",
  DASHBOARD_PUSH_PANEL: "dashboard-push-panel",
  DASHBOARD_STREAM_EVENT: "dashboard-stream-event",

  // UI - Server -> Client
  NOTIFICATION: "notification",
} as const;

export type MessageTypeValue = (typeof MessageType)[keyof typeof MessageType];

export const ErrorCode = {
  PTY_SPAWN_FAILED: "pty-spawn-failed",
  PTY_READ_FAILED: "pty-read-failed",
  PTY_WRITE_FAILED: "pty-write-failed",
  FILE_NOT_FOUND: "file-not-found",
  FILE_READ_FAILED: "file-read-failed",
  FILE_WRITE_FAILED: "file-write-failed",
  FILE_CREATE_FAILED: "file-create-failed",
  FILE_EXISTS: "file-exists",
  INVALID_PATH: "invalid-path",
  INVALID_MESSAGE: "invalid-message",
  PTY_EXITED: "pty-exited",
  INTERNAL_ERROR: "internal-error",
  NEOVIM_SPAWN_FAILED: "neovim-spawn-failed",
  NEOVIM_NOT_FOUND: "neovim-not-found",
  NEOVIM_RPC_FAILED: "neovim-rpc-failed",
  DASHBOARD_CONFIG_ERROR: "dashboard-config-error",
  DASHBOARD_PATCH_ERROR: "dashboard-patch-error",
} as const;

export type ErrorCodeValue = (typeof ErrorCode)[keyof typeof ErrorCode];

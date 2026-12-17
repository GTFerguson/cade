/**
 * Turning a terminal title into a tab name.
 *
 * Claude Code and Codex set the terminal title (OSC 0/2) to a short name for
 * the session they are running, and keep it current as the work changes. A
 * tab the user has not named follows that title, so several tabs on the same
 * project can be told apart by what each agent is doing.
 */

import type { LiveSessionInfo } from "../types";
import type { TabInfo } from "./types";

const MAX_TITLE_LENGTH = 60;

// A shell's own title: "user@host: ~/dir", or a bare path.
const SHELL_PROMPT_TITLE = /^[\w.-]+@[\w.-]+\s*:/;
const PATH_TITLE = /^(~|\/|[A-Za-z]:\\)/;

// Titles that only name the program say less than the project folder does.
const PROGRAM_NAMES = new Set([
  "claude", "claude code", "codex", "codex cli", "openai codex",
  "bash", "zsh", "fish", "sh", "tmux", "terminal",
]);

// Codex opens its title with "Action Required" while it waits on an
// approval, set off from the thread name by a separator. It is the session's
// state, not its name, and it hid the names in the phone's queue. A thread
// merely named "Action required ..." runs on into more words and is kept;
// the backend reads the marker the same way (backend/terminal/attention.py).
const WAITING_MARKER = /^action required\s*(?:$|[^\p{L}\p{N}\s]+\s*)/iu;

/** Whether a terminal title is the shell's own (its prompt, or a path). */
export function isShellTitle(raw: string): boolean {
  const trimmed = raw.trim();
  return SHELL_PROMPT_TITLE.test(trimmed) || PATH_TITLE.test(trimmed);
}

/**
 * The session name carried by a terminal title, or null when the title is
 * not one (a shell prompt, a path, a bare program name, or empty).
 */
export function sessionTitleFromTerminal(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed || SHELL_PROMPT_TITLE.test(trimmed) || PATH_TITLE.test(trimmed)) return null;
  // Agents prefix the title with a status glyph or an animated spinner frame;
  // dropping it also keeps the tab from redrawing on every frame.
  const title = trimmed.replace(/^[^\p{L}\p{N}]+/u, "").replace(WAITING_MARKER, "").trim();
  if (!title || PROGRAM_NAMES.has(title.toLowerCase())) return null;
  return title.length > MAX_TITLE_LENGTH ? `${title.slice(0, MAX_TITLE_LENGTH - 1)}…` : title;
}

/**
 * What a tab is called on screen: the user's own name if they gave one,
 * else the agent's session title, else the project folder.
 */
export function tabDisplayName(tab: Pick<TabInfo, "name" | "customName" | "agentTitle">): string {
  if (tab.customName) return tab.name;
  return tab.agentTitle || tab.name;
}

const folderName = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? "";

/**
 * What a session on the backend is called, for a device listing it: the
 * name the user typed if there is one, else the agent's title as the
 * backend reads it from the terminal, else the project folder.
 *
 * `tabName` is this device's own name for it, used only with a backend too
 * old to say whether a label was typed.
 */
export function liveSessionName(
  session: Pick<LiveSessionInfo, "id" | "label" | "labelCustom" | "title" | "projectPath">,
  tabName?: string,
): string {
  const label = session.label?.trim() || null;
  if (session.labelCustom && label) return label;
  const title = session.title ? sessionTitleFromTerminal(session.title) : null;
  if (title) return title;
  const reported = session.labelCustom === undefined ? (tabName ?? label) : label;
  return (reported && sessionTitleFromTerminal(reported)) || reported || folderName(session.projectPath) || session.id;
}

/**
 * Whether a tab's "typed" name is really an agent's title: tabs opened onto
 * a running session used to take its label as a name the user chose, which
 * stopped them following the agent for good. Codex's titles can be told
 * from a typed name by the approval marker in front or the project folder
 * after a separator.
 */
export function isFrozenAgentTitle(tab: Pick<TabInfo, "name" | "customName" | "projectPath">): boolean {
  if (!tab.customName) return false;
  const name = tab.name.trim();
  const folder = folderName(tab.projectPath);
  return WAITING_MARKER.test(name) || (folder !== "" && name.endsWith(` | ${folder}`));
}

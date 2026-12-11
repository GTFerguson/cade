/**
 * Full-pane command menu for mobile.
 *
 * Replaces the bottom-sheet OverflowMenu. Shows:
 *  - [files] / [viewer] shortcuts
 *  - Tab list with active indicators
 *  - [reconnect] / [theme] actions
 *
 * Uses MenuNav for vim-style keyboard navigation.
 */

import { MenuNav, escapeHtml } from "@core/ui/menu-nav";
import type { LiveSessionInfo } from "../../types";
import { liveSessionName } from "../../tabs/session-title";
import { pullRequestWords, type AnyPullRequest, type Tone } from "../../tabs/work-words";
import type { MobileScreen } from "./screen-manager";
import { setupSwipeBack } from "./swipe-back";

export interface OverflowTab {
  id: string;
  name: string;
  projectPath: string;
  isActive: boolean;
  /** Output arrived while another tab was active. */
  unread?: boolean;
  attention?: "input" | "idle" | "working" | null;
  /** Tab group the tab is in, and the CSS colour the group is drawn in. */
  group?: string;
  groupColour?: string;
  /** The pull request for the tab's stream, else for its folder's branch. */
  pr?: AnyPullRequest | null;
}

const ATTENTION_SAYS = { input: "needs you", idle: "done", working: "working" } as const;

/**
 * What a session's row says beside its name: whether the agent wants the
 * user, then its pull request, else `fallback`. Tones are for the pull
 * request only; the attention word is coloured by the dot beside it.
 */
export function sessionMeta(
  attention: "input" | "idle" | "working" | null | undefined,
  pr: AnyPullRequest | null | undefined,
  fallback: string,
): { text: string; tone?: Tone }[] {
  const parts: { text: string; tone?: Tone }[] = [];
  if (attention) parts.push({ text: ATTENTION_SAYS[attention] });
  if (pr) {
    const { text, tone } = pullRequestWords(pr);
    if (parts.length > 0) parts.push({ text: " · " });
    parts.push({ text, tone });
  }
  return parts.length > 0 ? parts : [{ text: fallback }];
}

function metaHtml(parts: { text: string; tone?: Tone }[]): string {
  return parts
    .map((p) => (p.tone ? `<span data-tone="${p.tone}">${escapeHtml(p.text)}</span>` : escapeHtml(p.text)))
    .join("");
}

/** One session in the menu's list. */
export interface MenuSession {
  id: string;
  name: string;
  group: string | null;
  groupColour?: string;
  attention: "input" | "idle" | "working" | null;
  pr: AnyPullRequest | null;
  /** The session the terminal behind the menu shows. */
  isActive: boolean;
  unread: boolean;
  /** What the row says when the session wants nothing and has no pull request. */
  fallback: string;
  /** Whether the backend lists it; a tab's session it does not list can only be opened as its tab. */
  live: boolean;
}

/**
 * Every session there is, as one list: each session running on the backend,
 * whether or not this device has a tab on it, under its workspace. A tab is
 * only this browser's way of showing a session's terminal, and a phone opens
 * a session as its conversation, which needs none, so sessions are not split
 * by which of them happen to have one here. Workspaces come in the order
 * this device's tabs are in, then the rest; a tab the backend does not list
 * (the list has not come yet) keeps its row.
 */
export function menuSessions(tabs: OverflowTab[], live: LiveSessionInfo[]): MenuSession[] {
  const tabById = new Map(tabs.map((t) => [t.id, t]));
  const colours = new Map(tabs.filter((t) => t.group && t.groupColour).map((t) => [t.group!, t.groupColour!]));
  const liveById = new Map(live.filter((s) => s.alive).map((s) => [s.id, s]));
  const rows: MenuSession[] = [];
  const row = (id: string): MenuSession => {
    const tab = tabById.get(id);
    const session = liveById.get(id);
    const group = session?.group ?? tab?.group ?? null;
    const colour = (group && colours.get(group)) || undefined;
    return {
      id,
      name: session ? liveSessionName(session, tab?.name) : tab!.name,
      group,
      ...(colour && { groupColour: colour }),
      attention: session?.attention ?? tab?.attention ?? null,
      pr: tab?.pr ?? session?.pullRequest ?? null,
      isActive: tab?.isActive ?? false,
      unread: tab?.unread ?? false,
      fallback: tab?.unread ? "new output" : (session?.agent ?? tab?.projectPath ?? ""),
      live: session !== undefined,
    };
  };
  for (const tab of tabs) rows.push(row(tab.id));
  for (const session of liveById.values()) if (!tabById.has(session.id)) rows.push(row(session.id));
  // Keep each workspace's sessions together, workspaces in first-seen order.
  const order = new Map<string | null, number>();
  for (const r of rows) if (!order.has(r.group)) order.set(r.group, order.size);
  return rows
    .map((r, i) => ({ r, i }))
    .sort((a, b) => order.get(a.r.group)! - order.get(b.r.group)! || a.i - b.i)
    .map(({ r }) => r);
}

export interface CommandMenuCallbacks {
  getTabs: () => OverflowTab[];
  /** Show a tab's terminal: for a session the backend does not list. */
  onSwitchTab: (id: string) => void;
  /** Every session running on the backend. */
  getLiveSessions: () => LiveSessionInfo[];
  /** Open a session's conversation; it needs no tab here. */
  onOpenSession: (id: string) => void;
  /** Open the quick-draw queue; its size in words for the entry. */
  onQueue: () => void;
  getQueueSummary: () => string;
  onFiles: () => void;
  onSearch: () => void;
  onRecent: () => void;
  getRecentCount: () => number;
  onViewer: () => void;
  onDashboard: () => void;
  isDashboardAvailable: () => boolean;
  onReconnect: () => void;
  onTheme: () => void;
  /** Close this tab; the session keeps running on the backend. */
  onDetach: () => void;
  /** Current push-notification state, for the [notify] entry. */
  getPushState: () => string;
  onTogglePush: () => void;
  onBack: () => void;
  getCurrentFileName: () => string | null;
  getCurrentThemeName: () => string;
}

export class CommandMenu implements MobileScreen {
  readonly element: HTMLElement;
  private optionEls: HTMLElement[] = [];
  private actions: (() => void)[] = [];
  private nav: MenuNav;
  private boundKeyHandler: ((e: KeyboardEvent) => void) | null = null;
  private cleanupSwipe: (() => void) | null = null;

  constructor(private callbacks: CommandMenuCallbacks) {
    this.element = document.createElement("div");
    this.element.className = "mobile-screen mobile-command-menu";

    this.nav = new MenuNav({
      getOptions: () => this.optionEls,
      onSelect: (i) => this.actions[i]?.(),
      onBack: () => this.callbacks.onBack(),
      onCancel: () => this.callbacks.onBack(),
    });
  }

  onShow(): void {
    this.render();

    this.boundKeyHandler = (e: KeyboardEvent) => {
      if (this.nav.handleKeyDown(e)) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    document.addEventListener("keydown", this.boundKeyHandler, true);

    // Swipe right from edge to go back
    this.cleanupSwipe = setupSwipeBack(this.element, () =>
      this.callbacks.onBack()
    );
  }

  onHide(): void {
    if (this.boundKeyHandler) {
      document.removeEventListener("keydown", this.boundKeyHandler, true);
      this.boundKeyHandler = null;
    }
    this.cleanupSwipe?.();
    this.cleanupSwipe = null;
  }

  dispose(): void {
    this.onHide();
    this.optionEls = [];
    this.actions = [];
  }

  /** Re-render in place, keeping the current selection where possible. */
  refresh(): void {
    if (!this.boundKeyHandler) return;
    const selected = this.nav.selectedIndex;
    this.render();
    this.nav.selectedIndex = Math.min(selected, Math.max(0, this.optionEls.length - 1));
    this.nav.renderSelection();
  }

  private render(): void {
    this.element.innerHTML = "";
    this.optionEls = [];
    this.actions = [];

    // Header names the session this menu belongs to.
    const header = document.createElement("div");
    header.className = "mobile-screen-header";
    const active = this.callbacks.getTabs().find((t) => t.isActive);
    header.textContent = `[ ${active?.name ?? "cade"} ]`;
    this.element.appendChild(header);

    const body = document.createElement("div");
    body.className = "mobile-screen-body";
    const list = document.createElement("div");
    list.className = "options-list";
    body.appendChild(list);
    this.element.appendChild(body);

    this.addSection(list, "files");
    this.addOption(list, "[search]", "find a file", () => this.callbacks.onSearch());
    const recent = this.callbacks.getRecentCount();
    this.addOption(
      list,
      "[recent]",
      recent > 0 ? `${recent} changed` : "no changes yet",
      () => this.callbacks.onRecent(),
    );
    this.addOption(list, "[files]", "browse tree", () => this.callbacks.onFiles());
    const currentFile = this.callbacks.getCurrentFileName();
    this.addOption(list, "[viewer]", currentFile ?? "no file", () => this.callbacks.onViewer());
    if (this.callbacks.isDashboardAvailable()) {
      this.addOption(list, "[dashboard]", "", () => this.callbacks.onDashboard());
    }

    this.addSection(list, "sessions");
    this.addOption(list, "[queue]", this.callbacks.getQueueSummary(), () => this.callbacks.onQueue());
    // Under their workspaces, when there are any: this list is the phone's
    // way from one workspace to another, so it shows where each session is.
    const sessions = menuSessions(this.callbacks.getTabs(), this.callbacks.getLiveSessions());
    const inWorkspaces = sessions.some((r) => r.group);
    let heading: string | null | undefined;
    for (const session of sessions) {
      if (inWorkspaces && session.group !== heading) {
        heading = session.group;
        this.addWorkspaceLabel(list, session.group, session.groupColour);
      }
      this.addSessionOption(list, session);
    }
    this.addOption(list, "[detach]", "leave it running, close this tab", () =>
      this.callbacks.onDetach(),
    );

    this.addSection(list, "app");
    this.addOption(list, "[notify]", this.callbacks.getPushState(), () =>
      this.callbacks.onTogglePush(),
    );
    this.addOption(list, "[theme]", this.callbacks.getCurrentThemeName(), () =>
      this.callbacks.onTheme(),
    );
    this.addOption(list, "[reconnect]", "", () => this.callbacks.onReconnect());

    const statusline = document.createElement("div");
    statusline.className = "mobile-screen-statusline";
    statusline.innerHTML =
      `<span><span class="status-mode">MENU</span></span>` +
      `<span style="flex:1"></span>` +
      `<span class="help-hint">tap to select · swipe → back</span>`;
    this.element.appendChild(statusline);

    // Set initial selection and wire clicks
    this.nav.reset();
    this.nav.renderSelection();
    this.nav.wireClickHandlers();
  }

  private addSection(container: HTMLElement, title: string): void {
    const label = document.createElement("div");
    label.className = "section-label";
    label.textContent = title;
    container.appendChild(label);
  }

  private addWorkspaceLabel(container: HTMLElement, group: string | null, colour?: string): void {
    const label = document.createElement("div");
    label.className = "workspace-label";
    label.textContent = group ?? "no workspace";
    if (group && colour) label.style.color = colour;
    container.appendChild(label);
  }

  private addOption(
    container: HTMLElement,
    label: string,
    meta: string,
    action: () => void
  ): void {
    const el = document.createElement("div");
    el.className = "option";
    el.innerHTML =
      `<span class="option-label">${escapeHtml(label)}</span>` +
      (meta
        ? `<span class="option-meta">${escapeHtml(meta)}</span>`
        : "");
    container.appendChild(el);
    this.optionEls.push(el);
    this.actions.push(action);
  }

  private addSessionOption(container: HTMLElement, session: MenuSession): void {
    const el = document.createElement("div");
    el.className = "option";
    el.dataset["session"] = session.id;
    const indicator = ["tab-indicator"];
    if (session.isActive) indicator.push("active");
    if (session.attention === "input") indicator.push("needs-input");
    else if (session.attention === "idle") indicator.push("idle");
    else if (session.unread) indicator.push("unread");
    const meta = sessionMeta(session.attention, session.pr, session.fallback);
    el.innerHTML =
      `<span class="${indicator.join(" ")}"></span>` +
      `<span class="option-label">${escapeHtml(session.name)}</span>` +
      `<span class="option-meta">${metaHtml(meta)}</span>`;
    container.appendChild(el);
    this.optionEls.push(el);
    this.actions.push(() =>
      session.live ? this.callbacks.onOpenSession(session.id) : this.callbacks.onSwitchTab(session.id),
    );
  }
}

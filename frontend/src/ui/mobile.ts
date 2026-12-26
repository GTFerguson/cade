/**
 * Mobile UI coordinator for CADE.
 *
 * Manages the touch toolbar and full-pane screen stack.
 * Each screen (command menu, file explorer, file viewer) is a
 * MobileScreen pushed onto the ScreenManager.
 */

import type { Component, FileChangesMessage, LiveSessionInfo } from "../types";
import { queueApi } from "./mobile/queue-api";
import { NewSessionScreen } from "./mobile/new-session";
import { rememberAgent, rememberedAgent } from "../local/project-picker";
import { sessionToEnter } from "./mobile/landing";
import { liveSessionName } from "../tabs/session-title";
import { openExternal } from "@core/platform/tauri-bridge";
import { usesPhoneLayout } from "../platform/shell-kind";
import type { WebSocketClient } from "../platform/websocket";
import { TouchToolbar } from "./touch-toolbar";
import { ScreenManager } from "./mobile/screen-manager";
import { CommandMenu, type OverflowTab } from "./mobile/command-menu";
import { FileExplorer } from "./mobile/file-explorer";
import { FileViewer } from "./mobile/file-viewer";
import { DashboardScreen } from "./mobile/dashboard-screen";
import { SessionStrip, neighbourTab, workspaceTabs, type StripTab } from "./mobile/session-strip";
import { QuickDrawScreen, type Question, type QueueCardSession } from "./mobile/quick-draw-screen";
import { ComposerRoute, composerInUse, type ComposerTarget } from "./mobile/composer-route";
import { drawQueue, queueSummary } from "./mobile/quick-draw";
import { FileSearch } from "./mobile/file-search";
import { RecentFiles, recordChange, type RecentChange } from "./mobile/recent-files";
import { setupPinchZoom } from "./mobile/pinch-zoom";
import { disablePush, enablePush, getPushState, type PushState } from "../push";
import {
  getTerminalFontSize,
  onTerminalFontSizeChange,
  setTerminalFontSize,
  stepTerminalFontSize,
} from "../terminal/font-size";


/** What the composer says when it sends to the active tab. */
const DEFAULT_PLACEHOLDER = "prompt…";

/**
 * How often the phone asks for the backend's sessions to keep the strip's
 * queue count current. Attention changes reach it only for sessions it has
 * open as tabs; the rest are found by asking.
 */
const QUEUE_COUNT_REFRESH_MS = 10_000;
/**
 * How old the sessions on show may be before the queue says it is updating
 * them: a few of its refreshes. A phone that has slept shows what it had
 * before it slept until the first fetch after it wakes comes back.
 */
const LIST_STALE_MS = 10_000;

export interface MobileUICallbacks {
  sendInput: (data: string) => void;
  /** A prompt from the composer: pasted as a block, then Enter. */
  sendComposed: (text: string) => void;
  /** On-screen keyboard opened or closed; the terminal locks its rows while open. */
  setKeyboardOpen: (open: boolean) => void;
  onRepaint: () => void;
  getTabs: () => OverflowTab[];
  onSwitchTab: (id: string) => void;
  /** Ids of tabs already open here, so live sessions can be offered once. */
  getOpenTabIds: () => string[];
  /** Open a tab onto a session that already runs on the backend. */
  onAdoptSession: (session: LiveSessionInfo) => void;
  /** Close the active tab; its session keeps running on the backend. */
  onCloseActiveTab: () => void;
  /** Open a tab on a new session in `path` running `agent`; its id, which is the session's. */
  onCreateSession: (path: string, agent: string | null) => string;
  getActiveWs: () => WebSocketClient;
  /**
   * The session whose agent terminal the composer types into, or null when
   * it types into something else (the manual shell, an orchestrator agent).
   */
  agentSessionForComposer?: () => string | null;
  onTheme: () => void;
  getCurrentThemeName: () => string;
  /** Active tab's `.dashboard-full-container`, or null if none. */
  getDashboardContainer: () => HTMLElement | null;
  /** Whether the active tab has a dashboard config loaded. */
  dashboardHasConfig: () => boolean;
}

export class MobileUI implements Component {
  private hasUpdate = false;
  private lastChangedPath: string | null = null;
  private currentPath: string | null = null;

  private toolbar: TouchToolbar | null = null;
  private screenManager: ScreenManager;

  /** Track the active FileViewer so file-content events can update it */
  private activeViewer: FileViewer | null = null;

  /** Live sessions on the backend, refreshed each time the menu opens. */
  private liveSessions: LiveSessionInfo[] = [];
  private activeMenu: CommandMenu | null = null;
  /** The queue screen while it shows; a stale one only redraws off screen. */
  private activeQueue: QuickDrawScreen | null = null;
  private composerRoute = new ComposerRoute();
  private composerHasText = false;
  private composerFocused = false;
  private queueCountTimer: ReturnType<typeof setInterval> | null = null;

  private strip: SessionStrip | null = null;
  private cleanupPinch: (() => void) | null = null;
  private unsubscribeFontSize: (() => void) | null = null;

  /** Files changed on disk this session, newest first. */
  private recentChanges: RecentChange[] = [];
  private activeSearch: FileSearch | null = null;
  private pushState: PushState | "…" = "…";
  /** Agent adapter id from the connected payload, shown in the strip. */
  private agentLabel: string | null = null;

  constructor(
    private ws: WebSocketClient,
    private callbacks: MobileUICallbacks,
  ) {
    this.screenManager = new ScreenManager();
    this.screenManager.onChange = () => this.fitToolbar();
  }

  static isMobile(): boolean {
    return usesPhoneLayout();
  }

  initialize(): void {
    this.listenTo(this.ws);
    this.keepKeyboardOffTerminal();
    // A phone picked up again shows what it had before it slept: fetch at
    // once rather than at the next timed refresh, and over HTTP, since the
    // sockets are still finding out they died.
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && MobileUI.isMobile()) this.requestSessions();
    });
    // The viewer reads at the same size as the terminal.
    const applyViewerFont = (px: number) =>
      document.documentElement.style.setProperty("--mobile-code-font-size", `${px}px`);
    applyViewerFont(getTerminalFontSize());
    this.unsubscribeFontSize = onTerminalFontSizeChange(applyViewerFont);

    if (MobileUI.isMobile()) {
      this.initializeToolbar();
    }

    window.addEventListener("resize", () => this.updateVisibility());
    this.updateVisibility();
  }

  private initializeToolbar(): void {
    this.toolbar = new TouchToolbar({
      sendInput: (data) => this.callbacks.sendInput(data),
      sendComposed: (text) => this.sendComposed(text),
      onCmd: () => this.openCommandMenu(),
      onConversation: () => {
        const active = this.activeConversation();
        if (active) this.openSession(active);
      },
      onFontStep: (direction) => stepTerminalFontSize(direction),
      onRepaint: () => this.callbacks.onRepaint(),
      onKeyboardChange: (open) => {
        this.callbacks.setKeyboardOpen(open);
        this.tellCardsComposerState();
      },
      onComposerChange: (hasText) => {
        this.composerHasText = hasText;
        this.composerRoute.textChanged(hasText, this.composerTarget());
        this.tellCardsComposerState();
        this.showComposerTarget();
      },
      onComposerFocus: (focused) => {
        this.composerFocused = focused;
        this.tellCardsComposerState();
      },
    });
    this.toolbar.initialize();

    if (!this.strip) {
      this.strip = new SessionStrip({
        onSwitchRelative: (direction) => this.switchRelative(direction),
        onOpenMenu: () => this.openCommandMenu(),
        onOpenUrl: (url) => void openExternal(url),
        onOpenQueue: () => this.openQueueFromStrip(),
      });
      document.body.appendChild(this.strip.element);
    }
    if (!this.queueCountTimer) {
      this.queueCountTimer = setInterval(() => {
        if (MobileUI.isMobile()) this.requestSessions();
      }, QUEUE_COUNT_REFRESH_MS);
      this.requestSessions();
    }
    this.strip.show();
    this.refresh();
    // The phone is for answering agents, so it opens on the queue; the
    // terminal is one tap away through [open], or back from the queue.
    if (!this.activeQueue) this.openQueue();

    // Pinch anywhere on the tab content to change the terminal font size.
    // A CSS scale previews the gesture; the real reflow happens once at the end.
    const pane = document.getElementById("tab-content");
    if (pane && !this.cleanupPinch) {
      this.cleanupPinch = setupPinchZoom(pane, {
        getSize: () => getTerminalFontSize(),
        onPreview: (scale) => {
          if (scale === 1) {
            pane.style.transform = "";
            pane.style.transformOrigin = "";
            return;
          }
          pane.style.transformOrigin = "0 100%";
          pane.style.transform = `scale(${scale.toFixed(3)})`;
        },
        onSize: (px) => setTerminalFontSize(px),
      });
    }
  }

  private pushLabel(): string {
    switch (this.pushState) {
      case "on": return "push on";
      case "off": return "push off";
      case "denied": return "blocked in browser";
      case "unsupported": return "install to home screen first";
      default: return "…";
    }
  }

  private async togglePush(): Promise<void> {
    if (this.pushState === "…" || this.pushState === "unsupported" || this.pushState === "denied") {
      return;
    }
    const wasOn = this.pushState === "on";
    this.pushState = "…";
    this.activeMenu?.refresh();
    this.pushState = await (wasOn ? disablePush() : enablePush());
    this.activeMenu?.refresh();
  }

  /** Re-render the session strip from the current tab list. */
  refresh(): void {
    if (!this.strip || !MobileUI.isMobile()) return;
    const tabs: StripTab[] = this.callbacks.getTabs().map((t) => ({
      id: t.id,
      name: t.name,
      isActive: t.isActive,
      unread: t.unread ?? false,
      attention: t.attention ?? null,
      ...(t.group && { group: t.group }),
      ...(t.groupColour && { groupColour: t.groupColour }),
      pr: t.pr ?? null,
    }));
    this.strip.render(tabs, this.agentLabel);
    // The tab in front may have changed, and with it whether [convo] applies.
    this.fitToolbar();
    // An open tab's attention just changed: the queue should hear of it now,
    // not at its next timed refresh.
    if (this.activeQueue && this.screenManager.current() === this.activeQueue) {
      this.requestSessions();
    }
  }

  private switchRelative(direction: 1 | -1): void {
    const target = neighbourTab(workspaceTabs(this.callbacks.getTabs()), direction);
    if (!target) return;
    this.screenManager.popToRoot();
    this.activeViewer = null;
    this.activeMenu = null;
    this.activeQueue = null;
    this.callbacks.onSwitchTab(target.id);
    // Entering a session shows its conversation; its terminal is behind
    // [terminal] for what the conversation does not cover.
    if (this.hasConversation(target.id)) this.openSession(target.id);
  }

  /**
   * Whether a session can be shown as its conversation: the backend lists
   * it as running. Until the list has come, or for a session it does not
   * know, only the tab's terminal can be shown.
   */
  private hasConversation(id: string): boolean {
    return sessionToEnter(id, this.liveSessions) !== null;
  }

  /** The active tab's session, when it can be shown as its conversation. */
  private activeConversation(): string | null {
    const active = this.callbacks.getTabs().find((t) => t.isActive);
    return active ? sessionToEnter(active.id, this.liveSessions) : null;
  }

  /** Sockets whose events this layer already handles. */
  private sockets = new WeakSet<WebSocketClient>();

  /**
   * Handle a tab's socket. Every tab's socket is listened to, because the
   * phone sends its requests (files, diffs, session lists, conversation
   * pages) on the active tab's socket and the answer comes back on that
   * one. Events about a tab's own project count only while it is the
   * active tab; the queue's data is about the whole backend and counts
   * from any.
   */
  listenTo(ws: WebSocketClient): void {
    if (this.sockets.has(ws)) return;
    this.sockets.add(ws);
    this.setupWebSocketListeners(ws);
  }

  /**
   * On a phone the terminal never takes the keyboard: typed straight into
   * it, text lands in the agent's own input line behind the keyboard, and
   * Android keyboards repeat whole words into it. A tap on the terminal
   * opens the composer instead; drags still scroll.
   */
  private keepKeyboardOffTerminal(): void {
    const isTerminalInput = (el: EventTarget | null) =>
      el instanceof HTMLElement && el.classList.contains("xterm-helper-textarea");
    document.addEventListener(
      "focusin",
      (e) => {
        if (MobileUI.isMobile() && isTerminalInput(e.target)) (e.target as HTMLElement).blur();
      },
      true,
    );
    document.addEventListener("click", (e) => {
      if (!MobileUI.isMobile() || !(e.target instanceof Element)) return;
      if (!e.target.closest("#tab-content .xterm")) return;
      if (this.activeQueue && this.screenManager.current() === this.activeQueue) return;
      this.toolbar?.focusComposer();
    });
  }

  private setupWebSocketListeners(ws: WebSocketClient): void {
    const isActive = () => this.callbacks.getActiveWs() === ws;
    ws.on("connected", (message) => {
      if (!isActive()) return;
      this.agentLabel = message.cliAgent?.displayName ?? message.cliAgent?.id ?? null;
      this.refresh();
    });

    ws.on("file-changes", (message: FileChangesMessage) => {
      if (!isActive()) return;
      const at = Date.now();
      let lastMarkdown: string | null = null;
      for (const { path, event } of message.changes) {
        this.recentChanges = recordChange(this.recentChanges, { path, event, at });
        if (path.endsWith(".md")) lastMarkdown = path;
      }
      if (lastMarkdown !== null) {
        this.showUpdateIndicator(lastMarkdown);
      }
    });

    ws.on("file-list", (message) => {
      if (!isActive()) return;
      this.activeSearch?.setFiles(message.files, message.truncated);
    });

    ws.on("file-diff", (message) => {
      if (!isActive()) return;
      this.activeViewer?.showDiff(message.path, message.diff, message.untracked, message.error);
    });

    ws.on("view-file", (message) => {
      if (!MobileUI.isMobile() || !isActive() || message.isPlan) return;
      this.currentPath = message.path;
      this.toolbar?.showCmdIndicator();
      this.activeMenu?.refresh();
    });

    ws.on("file-content", (message) => {
      if (!MobileUI.isMobile() || !isActive()) return;

      this.currentPath = message.path;

      // If a file viewer is currently on top, update it
      if (this.activeViewer) {
        this.activeViewer.showFile(
          message.path,
          message.content,
          message.fileType,
          { encoding: message.encoding, size: message.size, mime: message.mime },
        );
      }
    });

    // Dashboard config/data arriving while on mobile flags the [cmd]
    // button so the user can open it from the command menu. The dot is
    // cleared when the command menu opens (clearUpdateIndicator).
    const flagDashboard = () => {
      if (MobileUI.isMobile() && isActive()) this.toolbar?.showCmdIndicator();
    };
    ws.on("dashboard-config", flagDashboard);
    ws.on("dashboard-data", flagDashboard);


  }

  private updateVisibility(): void {
    const isMobile = MobileUI.isMobile();

    if (isMobile && !this.toolbar) {
      this.initializeToolbar();
    } else if (!isMobile && this.toolbar) {
      this.toolbar.hide();
      this.strip?.hide();
    } else if (isMobile && this.toolbar) {
      this.toolbar.show();
      this.strip?.show();
      this.refresh();
    }

    // Close all screens when resizing to desktop
    if (!isMobile && this.screenManager.depth > 0) {
      this.screenManager.popToRoot();
      this.activeViewer = null;
    }
  }

  // ─── Screen navigation ───────────────────────────────

  private openCommandMenu(): void {
    // [cmd] closes the menu when it is on top. Over anything else it opens
    // the menu on top of it: closing everything here dropped a conversation
    // to its terminal.
    if (this.activeMenu && this.screenManager.current() === this.activeMenu) {
      this.screenManager.pop();
      this.activeMenu = null;
      if (this.screenManager.current() === null) this.focusTerminal();
      return;
    }

    const menu = new CommandMenu({
      getTabs: () => this.callbacks.getTabs(),
      onSwitchTab: (id) => {
        this.screenManager.popToRoot();
        this.activeViewer = null;
        this.activeMenu = null;
        this.callbacks.onSwitchTab(id);
        this.focusTerminal();
      },
      getLiveSessions: () => this.liveSessions,
      onOpenSession: (id) => this.openSession(id),
      onQueue: () => this.openQueue(),
      getQueueSummary: () => queueSummary(drawQueue(this.queueSessions()).map((c) => c.kind)),
      onFiles: () => this.openFileExplorer(),
      onSearch: () => this.openFileSearch(),
      onRecent: () => this.openRecentFiles(),
      getRecentCount: () => this.recentChanges.length,
      onViewer: () => this.openFileViewer(),
      onDashboard: () => this.openDashboard(),
      isDashboardAvailable: () => this.callbacks.dashboardHasConfig(),
      onReconnect: () => {
        this.screenManager.popToRoot();
        this.activeViewer = null;
        const ws = this.callbacks.getActiveWs();
        ws.disconnect();
        ws.connect();
      },
      onTheme: () => this.callbacks.onTheme(),
      getPushState: () => this.pushLabel(),
      onTogglePush: () => void this.togglePush(),
      onNewSession: () => this.openNewSession(),
      onDetach: () => {
        this.screenManager.popToRoot();
        this.activeViewer = null;
        this.activeMenu = null;
        this.callbacks.onCloseActiveTab();
      },
      onBack: () => {
        this.screenManager.pop();
        this.activeViewer = null;
        this.activeMenu = null;
        if (this.screenManager.current() === null) this.focusTerminal();
      },
      getCurrentFileName: () => {
        if (!this.currentPath) return null;
        return this.currentPath.split("/").pop() ?? this.currentPath;
      },
      getCurrentThemeName: () => this.callbacks.getCurrentThemeName(),
    });

    this.screenManager.push(menu);
    this.activeMenu = menu;
    this.clearUpdateIndicator();
    void getPushState().then((state) => {
      this.pushState = state;
      this.activeMenu?.refresh();
    });
    // Ask for the backend's live sessions; the menu re-renders on reply.
    this.requestSessions();
  }

  /**
   * Every session on the backend as the queue deals it, named by the
   * backend's reading of it: a tab here only knows the titles set while it
   * was attached, and the phone's tabs are attached on and off.
   */
  private queueSessions(): QueueCardSession[] {
    const tabs = new Map(this.callbacks.getTabs().map((t) => [t.id, t]));
    return this.liveSessions
      .filter((s) => s.alive)
      .map((s) => {
        const tab = tabs.get(s.id);
        return {
          id: s.id,
          name: liveSessionName(s, tab?.name),
          group: tab?.group ?? s.group ?? null,
          ...(tab?.groupColour && { groupColour: tab.groupColour }),
          attention: s.attention ?? null,
          attentionKind: s.attentionKind ?? null,
          ...(s.attentionAt !== undefined && { attentionAt: s.attentionAt }),
          message: s.attentionMessage ?? null,
          agent: s.agent,
          screen: s.screen ?? null,
        };
      });
  }

  /**
   * The toolbar shows what the screen on top can use: everything over the
   * terminal and the other screens, and on the queue only a composer for a
   * card that takes a reply.
   */
  private fitToolbar(): void {
    const queue = this.topCards();
    const onQueue = queue !== null;
    const viewing = this.screenManager.current() instanceof FileViewer;
    // A screen that has just come to the front has not heard whether the
    // composer is in use.
    this.tellCardsComposerState();
    this.showComposerTarget();
    this.toolbar?.setParts({
      keys: !onQueue && !viewing,
      composer: !viewing && (queue === null || queue.replyTarget() !== null),
      // Only on the terminal itself, and only for a session the backend
      // runs: that is what a conversation is read from.
      conversation: this.screenManager.current() === null && this.activeConversation() !== null,
    });
  }

  /** The queue or a session's conversation, when that is the screen on top. */
  private topCards(): QuickDrawScreen | null {
    const top = this.screenManager.current();
    return top instanceof QuickDrawScreen ? top : null;
  }

  /** The session the composer's text would go to if it were sent now. */
  private composerTarget(): ComposerTarget | null {
    const cards = this.topCards();
    if (cards) return cards.replyTarget();
    const active = this.callbacks.getTabs().find((t) => t.isActive);
    return active ? { id: active.id, name: active.name } : null;
  }

  /** Whether a reply is being written, which keeps the card it is for in hand. */
  private tellCardsComposerState(): void {
    this.topCards()?.setComposing(
      composerInUse(this.composerHasText, this.composerFocused, this.toolbar?.isKeyboardOpen() ?? false),
    );
  }

  private showComposerTarget(): void {
    const target = this.composerTarget();
    this.toolbar?.setNote(target ? `to ${target.name}` : null);
  }

  /**
   * The composer's text goes to the queue's card in hand when the queue is
   * showing one that takes a reply, and to the active tab otherwise.
   */
  private sendComposed(text: string): void {
    const decision = this.composerRoute.decide(this.composerTarget());
    if (decision.kind === "held") {
      // The box is emptied once this returns, so the text goes back after.
      queueMicrotask(() => {
        this.toolbar?.restoreComposer(text);
        this.toolbar?.setNote(
          `not sent: written for ${decision.writtenFor.name}. ` +
            `Send again to send it to ${decision.showing.name}.`,
          true,
        );
      });
      this.callbacks.getActiveWs().sendDiagnostic(
        "reply-held",
        `written for ${decision.writtenFor.id}, showing ${decision.showing.id}`,
      );
      return;
    }
    // The screen on top decides, read now: a record of which screen was
    // last opened can fall behind the screens themselves.
    const queue = this.topCards();
    if (queue) {
      // Typed on the queue, text is only ever a reply to the card in hand:
      // never typed into whichever session the phone has open behind it.
      const target = queue.replyTarget();
      if (target) this.replyFromQueue(queue, target.id, text);
      else queueMicrotask(() => this.toolbar?.restoreComposer(text));
      return;
    }
    // A prompt for the agent goes the way a queue reply does: the backend
    // brackets the paste by what the program asked for over its whole life.
    // Pasted through this phone's terminal, it was bracketed only if the
    // switch was in the output replayed here, and Codex took the Enter that
    // follows an unbracketed paste as part of the paste: the prompt sat
    // unsent in its input box (7 December 2026).
    const sessionId = this.callbacks.agentSessionForComposer?.() ?? null;
    if (sessionId === null) {
      this.callbacks.sendComposed(text);
      return;
    }
    void queueApi.reply(sessionId, text).then((reason) => {
      if (reason === null) return;
      this.toolbar?.restoreComposer(text);
      this.callbacks.getActiveWs().sendDiagnostic("prompt-not-sent", `session ${sessionId}: ${reason}`);
    });
  }

  /**
   * The card is dealt away only once the backend says the reply was typed
   * in; otherwise it stays, says why, and the text goes back in the box.
   */
  private replyFromQueue(queue: QuickDrawScreen, sessionId: string, text: string, question?: Question): void {
    queue.replySending(sessionId);
    void queueApi.reply(sessionId, text, question).then((reason) => {
      if (reason === null) {
        queue.replied(sessionId);
        this.requestSessions();
        return;
      }
      // The text goes back first: back in the box, it holds the card, so
      // the refusal cannot deal another card under it.
      if (!question) this.toolbar?.restoreComposer(text);
      queue.replyFailed(sessionId, reason);
      this.callbacks.getActiveWs().sendDiagnostic("reply-not-sent", `session ${sessionId}: ${reason}`);
    });
  }

  /**
   * The backend types the key, so the session needs no tab here, and says
   * whether it went in. A refused answer brings its card back with the
   * reason; the queue has already moved on to the next card meanwhile.
   */
  private answerFromQueue(queue: QuickDrawScreen, sessionId: string, key: string, label: string): void {
    void queueApi.answer(sessionId, key, label).then((reason) => {
      if (reason === null) {
        this.requestSessions();
        return;
      }
      queue.answerFailed(sessionId, reason);
      this.callbacks.getActiveWs().sendDiagnostic("answer-not-sent", `session ${sessionId} key ${key}: ${reason}`);
    });
  }

  /** A sessions request is on its way; another asked for meanwhile is sent when it is back. */
  private listing = false;
  private listAgain = false;
  /** When the sessions were last fetched, so the queue can say they are old. */
  private listedAt = 0;

  /**
   * Fetch every session, waiting ones with their agent's screen, where the
   * queue reads their dialogs. Many events ask for this, so requests are
   * coalesced: one on its way and at most one more after it.
   */
  private requestSessions(): void {
    if (this.listing) {
      this.listAgain = true;
      return;
    }
    this.listing = true;
    if (Date.now() - this.listedAt > LIST_STALE_MS) this.activeQueue?.setStatus("updating");
    void queueApi.listSessions().then((sessions) => {
      this.listing = false;
      if (sessions === null) {
        this.activeQueue?.setStatus("offline");
      } else {
        this.listedAt = Date.now();
        this.liveSessions = sessions;
        this.fitToolbar();
        this.activeMenu?.refresh();
        this.activeQueue?.render();
        this.activeQueue?.setStatus(null);
        this.updateQueueCount();
      }
      if (this.listAgain) {
        this.listAgain = false;
        this.requestSessions();
      }
    });
  }

  private updateQueueCount(): void {
    const kinds = drawQueue(this.queueSessions()).map((c) => c.kind);
    const finished = kinds.filter((k) => k === "finished").length;
    this.strip?.setQueue(kinds.length - finished, finished);
  }

  /** The strip's count opens the queue from anywhere, or closes it if it is showing. */
  private openQueueFromStrip(): void {
    const showing = this.activeQueue !== null && this.screenManager.current() === this.activeQueue;
    this.screenManager.popToRoot();
    this.activeViewer = null;
    this.activeMenu = null;
    this.activeQueue = null;
    if (showing) {
      const active = this.activeConversation();
      if (active) this.openSession(active);
      else this.focusTerminal();
      return;
    }
    this.openQueue();
  }

  /** The queue, the phone's home: every session that wants the user, one card at a time. */
  private openQueue(): void {
    const queue: QuickDrawScreen = new QuickDrawScreen({
      ...this.cardCallbacks(() => queue),
      onGoTo: (id) => this.openSession(id),
      onBack: () => {
        // Leaving the queue enters the session the phone is on, as its
        // conversation, with the queue still behind it.
        const active = this.activeConversation();
        if (active) {
          this.openSession(active);
          return;
        }
        this.screenManager.pop();
        this.activeQueue = null;
      },
    });
    this.activeQueue = queue;
    this.screenManager.push(queue);
  }

  /**
   * One session as its conversation, drawn from the agent's transcript
   * rather than its terminal, which redraws too much to follow on a phone.
   * This is how the phone enters a session from anywhere: the queue, the
   * strip's arrows, the menu. [queue] goes back to the queue, and
   * [terminal] opens the raw terminal for what the conversation does not
   * cover.
   */
  private openSession(id: string): void {
    const parent = this.activeQueue;
    const view: QuickDrawScreen = new QuickDrawScreen(
      {
        ...this.cardCallbacks(() => view),
        onGoTo: () => undefined,
        onTerminal: (sessionId) => this.openTerminal(sessionId),
        onEnd: (sessionId) => this.endSession(view, sessionId),
        onBack: () => {
          this.screenManager.pop();
          this.activeQueue = parent;
          // Opened from the strip or the menu there is no queue behind it;
          // back still leads to the queue, the phone's home, not a terminal.
          if (this.screenManager.current() === null) {
            this.activeQueue = null;
            this.openQueue();
          }
          this.fitToolbar();
        },
      },
      { focus: id },
    );
    this.activeQueue = view;
    this.screenManager.push(view);
  }

  /** Pick a project; the new session opens as its conversation, with the queue behind it. */
  private openNewSession(): void {
    const screen = new NewSessionScreen({
      loadProjects: () => queueApi.projects(),
      rememberedAgent,
      onCreate: (path, agent) => {
        rememberAgent(agent);
        const id = this.callbacks.onCreateSession(path, agent);
        this.screenManager.popToRoot();
        this.activeViewer = null;
        this.activeMenu = null;
        this.activeQueue = null;
        this.openSession(id);
        this.requestSessions();
      },
      onBack: () => this.screenManager.pop(),
    });
    this.screenManager.push(screen);
    void screen.load();
  }

  /** End a session, whichever devices have it open, and go back to the queue. */
  private endSession(view: QuickDrawScreen, id: string): void {
    void queueApi.end(id).then((reason) => {
      if (reason) {
        view.endFailed(reason);
        return;
      }
      this.liveSessions = this.liveSessions.filter((s) => s.id !== id);
      this.updateQueueCount();
      if (this.activeQueue === view) {
        this.screenManager.popToRoot();
        this.activeQueue = null;
        this.openQueue();
      }
      this.requestSessions();
    });
  }

  /** What the queue and a session's conversation share: data, answers, replies and history. */
  private cardCallbacks(screen: () => QuickDrawScreen) {
    return {
      getSessions: () => this.queueSessions(),
      onFile: (id: string, path: string) => this.previewFile(id, path),
      onAnswer: (id: string, key: string, label: string) => this.answerFromQueue(screen(), id, key, label),
      onReply: (id: string, text: string, question?: Question) => this.replyFromQueue(screen(), id, text, question),
      requestMessages: (id: string, token: symbol, before?: number) => {
        void queueApi.messages(id, before).then((page) => {
          if (page) screen().setMessages(page, token);
          else screen().messagesFailed(id, token);
        });
        return true;
      },
      onReplyTarget: (target: { id: string; name: string } | null) => {
        this.toolbar?.setPlaceholder(target ? `reply to ${target.name}…` : DEFAULT_PLACEHOLDER);
        this.fitToolbar();
      },
      requestRefresh: () => this.requestSessions(),
    };
  }

  /** The session's raw terminal: its tab here, opened onto it if there is none. */
  private openTerminal(id: string): void {
    this.screenManager.popToRoot();
    this.activeViewer = null;
    this.activeMenu = null;
    this.activeQueue = null;
    if (this.callbacks.getOpenTabIds().includes(id)) {
      this.callbacks.onSwitchTab(id);
    } else {
      const session = this.liveSessions.find((s) => s.id === id);
      if (session) this.callbacks.onAdoptSession(session);
    }
    this.fitToolbar();
    this.focusTerminal();
  }

  // A card can belong to a different project from the active socket.
  // Keep this viewer independent of that socket's file and diff events.
  private async previewFile(id: string, path: string): Promise<void> {
    const viewer = new FileViewer({
      onBack: () => this.screenManager.pop(),
      onFile: (target) => this.previewFile(id, target),
    });
    viewer.showEmpty("loading…", path);
    this.screenManager.push(viewer);
    const file = await queueApi.file(id, path);
    if (!viewer.element.isConnected) return;
    if (file) viewer.showFile(file.path, file.content, file.fileType, file);
    else viewer.showEmpty("Couldn’t open this file in the session’s project.", path);
  }

  /** Push a viewer for `path` (or an empty one) and request its content. */
  private pushViewer(path: string | null): FileViewer {
    const ws = this.callbacks.getActiveWs();
    const viewer = new FileViewer({
      onBack: () => {
        this.screenManager.pop();
        this.activeViewer = null;
      },
      onRequestDiff: (p) => ws.requestFileDiff(p),
    });
    this.activeViewer = viewer;
    this.screenManager.push(viewer);
    if (path !== null) ws.requestFile(path);
    else viewer.showEmpty();
    return viewer;
  }

  private openFileSearch(): void {
    const search = new FileSearch({
      requestFiles: () => this.callbacks.getActiveWs().requestFileList(),
      onFileSelect: (path) => this.pushViewer(path),
      onBack: () => {
        this.screenManager.pop();
        this.activeSearch = null;
      },
    });
    this.activeSearch = search;
    this.screenManager.push(search);
  }

  private openRecentFiles(): void {
    const recent = new RecentFiles({
      getChanges: () => this.recentChanges,
      onFileSelect: (path) => this.pushViewer(path),
      onBack: () => this.screenManager.pop(),
    });
    this.screenManager.push(recent);
  }

  private openFileExplorer(): void {
    const explorer = new FileExplorer({
      getActiveWs: () => this.callbacks.getActiveWs(),
      onFileSelect: (path: string) => this.pushViewer(path),
      onBack: () => {
        this.screenManager.pop();
      },
      getProjectPath: () => {
        const tabs = this.callbacks.getTabs();
        const active = tabs.find((t) => t.isActive);
        return active?.projectPath ?? "~";
      },
    });

    this.screenManager.push(explorer);
  }

  private openFileViewer(): void {
    // Load current/last-changed file
    if (this.hasUpdate && this.lastChangedPath !== null) {
      this.pushViewer(this.lastChangedPath);
      this.clearUpdateIndicator();
    } else {
      this.pushViewer(this.currentPath);
    }
  }

  private openDashboard(): void {
    const screen = new DashboardScreen({
      getContainer: () => this.callbacks.getDashboardContainer(),
      onBack: () => {
        this.screenManager.pop();
        this.focusTerminal();
      },
    });
    this.screenManager.push(screen);
  }

  private focusTerminal(): void {
    // Dispatch resize so xterm re-fits, then focus the terminal
    setTimeout(() => {
      window.dispatchEvent(new Event("resize"));
    }, 50);
  }

  // ─── Notification indicator ───────────────────────────

  showUpdateIndicator(path: string): void {
    if (!MobileUI.isMobile()) return;
    this.hasUpdate = true;
    this.lastChangedPath = path;
    this.toolbar?.showCmdIndicator();
  }

  private clearUpdateIndicator(): void {
    this.hasUpdate = false;
    this.toolbar?.clearCmdIndicator();
  }

  dispose(): void {
    if (this.queueCountTimer) clearInterval(this.queueCountTimer);
    this.queueCountTimer = null;
    this.screenManager.dispose();
    this.activeViewer = null;
    this.toolbar?.dispose();
    this.cleanupPinch?.();
    this.cleanupPinch = null;
    this.unsubscribeFontSize?.();
    this.unsubscribeFontSize = null;
    this.strip?.dispose();
    this.strip = null;
  }
}

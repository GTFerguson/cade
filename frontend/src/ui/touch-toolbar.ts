/**
 * Mobile input bar: a composer row and a scrollable key strip, fixed to the
 * bottom of the viewport.
 *
 * The composer is a native text field. Mobile keyboards mangle xterm's
 * hidden textarea (autocorrect, composition, no way to edit before
 * sending), so prompts for the agent are typed here and sent as one
 * bracketed paste followed by Enter. Tapping the terminal still focuses
 * xterm for raw keystrokes (vim, shell editing).
 *
 * The bar repositions above the virtual keyboard when it opens and
 * publishes its own height as a CSS variable so the panes above it can
 * clear it whatever its current row count.
 */

import type { Component } from "../types";
import { ComposerHistory } from "./mobile/composer-history";

interface ToolbarKey {
  label: string;
  /** Bytes sent to the PTY, or null for keys with their own action. */
  data: string | null;
  action?: "font-down" | "font-up" | "repaint";
  className?: string;
  ariaLabel?: string;
}

const TOOLBAR_KEYS: ToolbarKey[] = [
  { label: "esc", data: "\x1b" },
  { label: "tab", data: "\t" },
  { label: "^c", data: "\x03", ariaLabel: "control c" },
  { label: "^d", data: "\x04", ariaLabel: "control d" },
  { label: "↑", data: "\x1b[A", ariaLabel: "arrow up" },
  { label: "↓", data: "\x1b[B", ariaLabel: "arrow down" },
  { label: "⏎", data: "\r", ariaLabel: "enter" },
  { label: "y", data: "y\r", ariaLabel: "yes" },
  { label: "n", data: "n\r", ariaLabel: "no" },
  { label: "A-", data: null, action: "font-down", ariaLabel: "smaller text" },
  { label: "A+", data: null, action: "font-up", ariaLabel: "larger text" },
  { label: "⟳", data: null, action: "repaint", ariaLabel: "redraw" },
];

const RESIZE_DEBOUNCE_MS = 150;
const COMPOSER_MAX_ROWS = 4;

export interface TouchToolbarCallbacks {
  /** Raw bytes for the active terminal. */
  sendInput: (data: string) => void;
  /** A composed prompt: pasted as one block, then Enter. */
  sendComposed: (text: string) => void;
  onCmd: () => void;
  /** Back from the terminal to the session's conversation. */
  onConversation?: () => void;
  onFontStep: (direction: 1 | -1) => void;
  onRepaint: () => void;
  /** The on-screen keyboard opened or closed. */
  onKeyboardChange?: (open: boolean) => void;
  /** The composer started or stopped holding text: a prompt is being written. */
  onComposerChange?: (hasText: boolean) => void;
  /** The composer took or lost focus. */
  onComposerFocus?: (focused: boolean) => void;
}

export class TouchToolbar implements Component {
  private toolbar: HTMLElement;
  private cmdButton: HTMLButtonElement | null = null;
  private composer: HTMLTextAreaElement | null = null;
  private composerHadText = false;
  private resizeTimer: number | null = null;
  private boundViewportResize: () => void;
  private note: HTMLElement | null = null;
  private prevVvHeight = 0;
  private keyboardOpen = false;
  private heightObserver: ResizeObserver | null = null;
  private history = new ComposerHistory();

  constructor(private callbacks: TouchToolbarCallbacks) {
    this.toolbar = document.getElementById("touch-toolbar") as HTMLElement;
    this.boundViewportResize = () => this.handleViewportResize();
  }

  initialize(): void {
    this.build();
    this.setupViewportListeners();
    this.observeHeight();
    this.show();
  }

  private build(): void {
    this.toolbar.innerHTML = "";

    // Composer row: [cmd] [ prompt… ] [send]
    const composerRow = document.createElement("div");
    composerRow.className = "touch-composer";

    const cmd = document.createElement("button");
    cmd.className = "touch-toolbar-btn key-cmd";
    cmd.textContent = "[cmd]";
    cmd.setAttribute("aria-label", "command menu");
    cmd.addEventListener("click", (e) => {
      e.preventDefault();
      this.callbacks.onCmd();
    });
    this.cmdButton = cmd;

    // The way back from [terminal]: hidden unless the terminal is showing
    // and its session has a conversation (see setParts).
    const convo = document.createElement("button");
    convo.className = "touch-toolbar-btn key-convo";
    convo.textContent = "[convo]";
    convo.setAttribute("aria-label", "back to the conversation");
    convo.addEventListener("mousedown", (e) => e.preventDefault());
    convo.addEventListener("click", (e) => {
      e.preventDefault();
      this.callbacks.onConversation?.();
    });

    const input = document.createElement("textarea");
    input.className = "touch-composer-input";
    input.rows = 1;
    input.placeholder = "prompt…";
    input.setAttribute("autocapitalize", "off");
    input.setAttribute("autocorrect", "off");
    input.setAttribute("autocomplete", "off");
    input.setAttribute("spellcheck", "false");
    input.setAttribute("enterkeyhint", "send");
    input.setAttribute("aria-label", "prompt");
    input.addEventListener("input", () => {
      this.autosize();
      this.reportComposer();
    });
    input.addEventListener("keydown", (e) => this.handleComposerKey(e));
    input.addEventListener("focus", () => this.callbacks.onComposerFocus?.(true));
    input.addEventListener("blur", () => this.callbacks.onComposerFocus?.(false));
    this.composer = input;

    // Who the text will go to. The placeholder says it too, but only while
    // the box is empty: once it holds text nothing else on the bar does.
    const note = document.createElement("div");
    note.className = "touch-composer-note";
    note.hidden = true;
    this.note = note;

    const send = document.createElement("button");
    send.className = "touch-composer-send";
    send.textContent = "send";
    send.setAttribute("aria-label", "send prompt");
    // mousedown rather than click so the textarea keeps focus and the
    // keyboard stays up for the next prompt.
    send.addEventListener("mousedown", (e) => e.preventDefault());
    send.addEventListener("touchend", (e) => {
      e.preventDefault();
      this.submitComposer();
    });
    send.addEventListener("click", (e) => {
      e.preventDefault();
      this.submitComposer();
    });

    // The terminal keys stay shut until asked for: each one goes straight to
    // the agent (esc stops its turn), and the strip sat under the thumb,
    // where a stray tap on the way to the composer pressed one.
    const keysToggle = document.createElement("button");
    keysToggle.className = "touch-toolbar-btn key-toggle";
    keysToggle.textContent = "[keys]";
    keysToggle.setAttribute("aria-label", "terminal keys");
    keysToggle.setAttribute("aria-expanded", "false");
    // mousedown is swallowed so the composer keeps its focus and keyboard.
    keysToggle.addEventListener("mousedown", (e) => e.preventDefault());
    keysToggle.addEventListener("click", (e) => {
      e.preventDefault();
      const open = this.toolbar.classList.toggle("keys-open");
      keysToggle.setAttribute("aria-expanded", String(open));
    });

    composerRow.appendChild(cmd);
    composerRow.appendChild(convo);
    composerRow.appendChild(keysToggle);
    composerRow.appendChild(input);
    composerRow.appendChild(send);

    // Key strip: scrolls sideways when the phone is too narrow for all keys.
    const keys = document.createElement("div");
    keys.className = "touch-keys";
    for (const key of TOOLBAR_KEYS) {
      const btn = document.createElement("button");
      btn.className = "touch-toolbar-btn" + (key.className ? ` ${key.className}` : "");
      btn.textContent = key.label;
      btn.setAttribute("aria-label", key.ariaLabel ?? key.label);
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        this.runKey(key);
      });
      keys.appendChild(btn);
    }

    this.toolbar.appendChild(note);
    this.toolbar.appendChild(composerRow);
    this.toolbar.appendChild(keys);
    this.toolbar.classList.add("no-conversation");
  }

  private runKey(key: ToolbarKey): void {
    switch (key.action) {
      case "font-down":
        this.callbacks.onFontStep(-1);
        return;
      case "font-up":
        this.callbacks.onFontStep(1);
        return;
      case "repaint":
        this.callbacks.onRepaint();
        return;
      default:
        if (key.data !== null) this.callbacks.sendInput(key.data);
    }
  }

  private handleComposerKey(e: KeyboardEvent): void {
    if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.altKey && !e.isComposing) {
      e.preventDefault();
      this.submitComposer();
      return;
    }
    if (!this.composer) return;
    // Up/down recall history only from an empty or recalled composer, so
    // cursor movement inside a multi-line prompt still works.
    const browsing = this.composer.value === "" || this.composer.dataset["recalled"] === "1";
    if (e.key === "ArrowUp" && browsing) {
      const prev = this.history.prev();
      if (prev !== null) {
        e.preventDefault();
        this.setComposerValue(prev, true);
      }
    } else if (e.key === "ArrowDown" && browsing) {
      const next = this.history.next();
      if (next !== null) {
        e.preventDefault();
        this.setComposerValue(next, next !== "");
      }
    }
  }

  private setComposerValue(value: string, recalled: boolean): void {
    if (!this.composer) return;
    this.composer.value = value;
    if (recalled) this.composer.dataset["recalled"] = "1";
    else delete this.composer.dataset["recalled"];
    this.autosize();
    this.reportComposer();
  }

  private reportComposer(): void {
    const hasText = (this.composer?.value.trim() ?? "") !== "";
    if (hasText === this.composerHadText) return;
    this.composerHadText = hasText;
    this.callbacks.onComposerChange?.(hasText);
  }

  /**
   * Show only what the screen on top can use. The queue answers with its own
   * rows, so it hides the terminal keys, and the composer too unless the card
   * in hand takes a typed reply. The bar's height follows, and every screen
   * sits on it through --touch-toolbar-height.
   */
  setParts(parts: { keys: boolean; composer: boolean; conversation?: boolean }): void {
    this.toolbar.classList.toggle("no-conversation", !parts.conversation);
    this.toolbar.classList.toggle("no-keys", !parts.keys);
    this.toolbar.classList.toggle("no-composer", !parts.composer);
  }

  /** Put back text that could not be sent, unless something new was typed since. */
  restoreComposer(text: string): void {
    if (!this.composer || this.composer.value.trim() !== "") return;
    this.setComposerValue(text, false);
  }

  /**
   * The line above the composer saying who its text goes to, or, as a
   * warning, why text was not sent. Null hides it.
   */
  setNote(text: string | null, warning = false): void {
    if (!this.note) return;
    this.note.hidden = text === null;
    this.note.textContent = text ?? "";
    this.note.classList.toggle("warning", warning);
  }

  /** Whether the on-screen keyboard is up. */
  isKeyboardOpen(): boolean {
    return this.keyboardOpen;
  }

  /** What the empty composer says it will send to. */
  setPlaceholder(text: string): void {
    if (this.composer) this.composer.placeholder = text;
  }

  /** Send the composer's text (if any) and clear it. */
  submitComposer(): void {
    if (!this.composer) return;
    const text = this.composer.value.replace(/\r\n/g, "\n").replace(/\n+$/, "");
    if (text.trim() === "") return;
    this.history.push(text);
    this.callbacks.sendComposed(text);
    this.setComposerValue("", false);
  }

  private autosize(): void {
    if (!this.composer) return;
    const el = this.composer;
    el.style.height = "auto";
    const line = parseFloat(getComputedStyle(el).lineHeight) || 20;
    const max = line * COMPOSER_MAX_ROWS + 12;
    el.style.height = `${Math.min(el.scrollHeight, max)}px`;
  }

  focusComposer(): void {
    this.composer?.focus();
  }

  private setupViewportListeners(): void {
    if (window.visualViewport) {
      window.visualViewport.addEventListener("resize", this.boundViewportResize);
      window.visualViewport.addEventListener("scroll", this.boundViewportResize);
    }
  }

  /**
   * Publish the bar's rendered height so the terminal pane and screens
   * above can size themselves from it rather than a hardcoded number.
   */
  private observeHeight(): void {
    const publish = () => {
      const h = this.toolbar.offsetHeight;
      if (h > 0) {
        document.documentElement.style.setProperty("--touch-toolbar-height", `${h}px`);
      }
    };
    if (typeof ResizeObserver !== "undefined") {
      this.heightObserver = new ResizeObserver(publish);
      this.heightObserver.observe(this.toolbar);
    }
    publish();
  }

  /**
   * Reposition toolbar above the virtual keyboard and trigger terminal re-fit.
   */
  private handleViewportResize(): void {
    if (!window.visualViewport) return;

    const vv = window.visualViewport;
    const keyboardHeight = window.innerHeight - vv.height;
    const viewportShrank = this.prevVvHeight > 0 && vv.height < this.prevVvHeight;
    this.prevVvHeight = vv.height;
    // The bar is fixed to the page, and the browser can pan what is visible
    // down the page while the keyboard is up (a scroll, or its own move to
    // show the focused field). The keyboard stays put, so the gap between the
    // visible area and the page's bottom shrinks by the pan; measured from
    // the keyboard's height alone the bar rose up the screen by that much.
    const offsetTop = vv.offsetTop || 0;
    this.toolbar.style.bottom = `${Math.max(0, keyboardHeight - offsetTop)}px`;

    const open = keyboardHeight > 0;
    if (open !== this.keyboardOpen) {
      this.keyboardOpen = open;
      // Before the pane shrinks and refits, so the row lock is in place.
      this.callbacks.onKeyboardChange?.(open);
    } else if (open && viewportShrank) {
      this.callbacks.onKeyboardChange?.(true);
    }

    this.syncViewportHeight(vv.height, open, offsetTop);

    // When keyboard is visible, safe-area padding is unnecessary
    this.toolbar.style.paddingBottom = open ? "0" : "";

    this.debouncedRefit();
  }

  /**
   * Keep the app container height locked to the visual viewport so the chat
   * feed clears the keyboard on iOS Safari. Setting an inline style bypasses
   * CSS cascade ambiguity; the --vvh variable is a secondary fallback for the
   * terminal-pane calc() rule.
   */
  private syncViewportHeight(height: number, keyboardOpen = false, offsetTop = 0): void {
    const appEl = document.getElementById("app");
    if (!appEl) return;
    if (keyboardOpen) {
      // iOS Safari: 100dvh doesn't shrink with the keyboard, so we switch #app
      // to position:fixed which also prevents the body-scroll iOS triggers on
      // input focus from shifting the container out of view.
      appEl.style.position = "fixed";
      // Follows the visible area down the page for the same reason the bar
      // does: left at the top, its lower part slid under the keyboard.
      appEl.style.top = `${offsetTop}px`;
      appEl.style.left = "0";
      appEl.style.right = "0";
      appEl.style.height = `${height}px`;
    } else {
      appEl.style.position = "";
      appEl.style.top = "";
      appEl.style.left = "";
      appEl.style.right = "";
      appEl.style.height = "";
    }
  }

  /**
   * Debounced dispatch of resize event so xterm re-fits to available space.
   */
  private debouncedRefit(): void {
    if (this.resizeTimer !== null) {
      window.clearTimeout(this.resizeTimer);
    }
    this.resizeTimer = window.setTimeout(() => {
      this.resizeTimer = null;
      window.dispatchEvent(new Event("resize"));
    }, RESIZE_DEBOUNCE_MS);
  }

  show(): void {
    this.toolbar.style.display = "flex";
  }

  hide(): void {
    this.toolbar.style.display = "none";
  }

  getHeight(): number {
    return this.toolbar.offsetHeight;
  }

  /**
   * Show a notification indicator on the [cmd] button.
   */
  showCmdIndicator(): void {
    this.cmdButton?.classList.add("has-indicator");
  }

  clearCmdIndicator(): void {
    this.cmdButton?.classList.remove("has-indicator");
  }

  dispose(): void {
    if (this.resizeTimer !== null) {
      window.clearTimeout(this.resizeTimer);
      this.resizeTimer = null;
    }

    if (window.visualViewport) {
      window.visualViewport.removeEventListener("resize", this.boundViewportResize);
      window.visualViewport.removeEventListener("scroll", this.boundViewportResize);
    }
    this.heightObserver?.disconnect();
    this.heightObserver = null;

    this.hide();
    this.toolbar.innerHTML = "";
    this.cmdButton = null;
    this.composer = null;
  }
}

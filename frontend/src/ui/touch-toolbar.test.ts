// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from "vitest";
import { TouchToolbar } from "./touch-toolbar";

describe("the composer", () => {
  let toolbar: TouchToolbar | null = null;
  afterEach(() => {
    toolbar?.dispose();
    document.getElementById("touch-toolbar")?.remove();
  });

  function setup() {
    const host = document.createElement("div");
    host.id = "touch-toolbar";
    document.body.append(host);
    const onComposerChange = vi.fn();
    const sendComposed = vi.fn();
    const onConversation = vi.fn();
    toolbar = new TouchToolbar({
      sendInput: vi.fn(), sendComposed, onCmd: vi.fn(), onFontStep: vi.fn(), onRepaint: vi.fn(),
      onComposerChange, onConversation,
    });
    toolbar.initialize();
    const input = host.querySelector("textarea")!;
    const type = (text: string) => {
      input.value = text;
      input.dispatchEvent(new Event("input"));
    };
    return { toolbar, input, type, onComposerChange, sendComposed, onConversation };
  }

  it("says when it starts and stops holding text, not on every keystroke", () => {
    const { type, onComposerChange } = setup();
    type("h");
    type("he");
    type("");
    expect(onComposerChange.mock.calls).toEqual([[true], [false]]);
  });

  it("says it is empty once a prompt is sent", () => {
    const { toolbar, type, onComposerChange, sendComposed } = setup();
    type("go on");
    toolbar.submitComposer();
    expect(sendComposed).toHaveBeenCalledWith("go on");
    expect(onComposerChange).toHaveBeenLastCalledWith(false);
  });

  it("says it holds text again when an unsent reply is put back", () => {
    const { toolbar, onComposerChange } = setup();
    toolbar.restoreComposer("try again");
    expect(onComposerChange).toHaveBeenLastCalledWith(true);
  });

  it("offers [convo] back to the conversation only where it is asked for", () => {
    const { toolbar, onConversation } = setup();
    const bar = document.getElementById("touch-toolbar")!;
    const convo = bar.querySelector<HTMLButtonElement>(".key-convo")!;
    expect(convo.textContent).toBe("[convo]");
    expect(bar.classList.contains("no-conversation")).toBe(true);
    toolbar.setParts({ keys: true, composer: true, conversation: true });
    expect(bar.classList.contains("no-conversation")).toBe(false);
    convo.click();
    expect(onConversation).toHaveBeenCalled();
  });

  it("keeps the terminal keys shut until [keys] is tapped", () => {
    setup();
    const bar = document.getElementById("touch-toolbar")!;
    const toggle = bar.querySelector<HTMLButtonElement>(".key-toggle")!;
    expect(bar.classList.contains("keys-open")).toBe(false);
    toggle.click();
    expect(bar.classList.contains("keys-open")).toBe(true);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    toggle.click();
    expect(bar.classList.contains("keys-open")).toBe(false);
  });
});

describe("the bar over the keyboard", () => {
  let toolbar: TouchToolbar | null = null;
  const realViewport = Object.getOwnPropertyDescriptor(window, "visualViewport");
  const realHeight = window.innerHeight;

  afterEach(() => {
    toolbar?.dispose();
    document.getElementById("touch-toolbar")?.remove();
    document.getElementById("app")?.remove();
    if (realViewport) Object.defineProperty(window, "visualViewport", realViewport);
    else delete (window as { visualViewport?: unknown }).visualViewport;
    Object.defineProperty(window, "innerHeight", { value: realHeight, configurable: true });
  });

  /** A phone whose layout viewport is 800 tall, with a viewport we can move. */
  function phone() {
    const viewport = Object.assign(new EventTarget(), { height: 800, offsetTop: 0 });
    Object.defineProperty(window, "visualViewport", { value: viewport, configurable: true });
    Object.defineProperty(window, "innerHeight", { value: 800, configurable: true });
    const app = document.createElement("div");
    app.id = "app";
    const host = document.createElement("div");
    host.id = "touch-toolbar";
    document.body.append(app, host);
    toolbar = new TouchToolbar({
      sendInput: vi.fn(), sendComposed: vi.fn(), onCmd: vi.fn(), onFontStep: vi.fn(), onRepaint: vi.fn(),
    });
    toolbar.initialize();
    const move = (height: number, offsetTop: number, event: "resize" | "scroll") => {
      viewport.height = height;
      viewport.offsetTop = offsetTop;
      viewport.dispatchEvent(new Event(event));
    };
    return { host, app, move };
  }

  it("sits on the keyboard when it opens", () => {
    const { host, move } = phone();
    move(500, 0, "resize");
    expect(host.style.bottom).toBe("300px");
  });

  it("stays on the keyboard when the page behind it scrolls", () => {
    // The browser pans what is visible down the page; the keyboard has not
    // moved, so the gap under the visible area is smaller by that much.
    const { host, app, move } = phone();
    move(500, 0, "resize");
    move(500, 120, "scroll");
    expect(host.style.bottom).toBe("180px");
    expect(app.style.top).toBe("120px");
    expect(app.style.height).toBe("500px");
  });

  it("never goes below the bottom of the page", () => {
    const { host, move } = phone();
    move(500, 400, "scroll");
    expect(host.style.bottom).toBe("0px");
  });

  it("goes back to the bottom when the keyboard closes", () => {
    const { host, app, move } = phone();
    move(500, 120, "scroll");
    move(800, 0, "resize");
    expect(host.style.bottom).toBe("0px");
    expect(app.style.top).toBe("");
  });
});

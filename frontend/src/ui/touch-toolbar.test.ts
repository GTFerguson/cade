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
    toolbar = new TouchToolbar({
      sendInput: vi.fn(), sendComposed, onCmd: vi.fn(), onFontStep: vi.fn(), onRepaint: vi.fn(),
      onComposerChange,
    });
    toolbar.initialize();
    const input = host.querySelector("textarea")!;
    const type = (text: string) => {
      input.value = text;
      input.dispatchEvent(new Event("input"));
    };
    return { toolbar, input, type, onComposerChange, sendComposed };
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

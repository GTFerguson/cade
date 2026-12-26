// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import { FileViewer } from "./file-viewer";

afterEach(() => vi.restoreAllMocks());

it("releases sandboxed pages when entering diff and leaving the viewer", () => {
  vi.spyOn(URL, "createObjectURL").mockReturnValueOnce("blob:first").mockReturnValueOnce("blob:second");
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const onBack = vi.fn();
  const viewer = new FileViewer({ onBack, onRequestDiff: vi.fn() });
  viewer.showFile("docs/index.html", "<h1>Hi</h1>", "html");
  expect(viewer.element.querySelector("iframe")?.getAttribute("sandbox")).toBe("allow-scripts");
  viewer.toggleDiff();
  expect(revoke).toHaveBeenCalledWith("blob:first");
  viewer.toggleDiff();
  expect(viewer.element.querySelector("iframe")?.src).toBe("blob:second");
  viewer.element.querySelector<HTMLButtonElement>(".viewer-back")!.click();
  expect(onBack).toHaveBeenCalledOnce();
  viewer.dispose();
  expect(revoke).toHaveBeenCalledWith("blob:second");
});

it("renders a binary payload and clears the image for an unavailable file", () => {
  const viewer = new FileViewer({ onBack: vi.fn() });
  viewer.showFile("plot.png", "YWJj", "image", { mime: "image/png", encoding: "base64" });
  expect(viewer.element.querySelector("img")?.src).toBe("data:image/png;base64,YWJj");
  viewer.showEmpty("unavailable", "gone.html");
  expect(viewer.element.querySelector("img")).toBeNull();
  expect(viewer.element.querySelector(".viewer-notice")?.textContent).toBe("unavailable");
});

it("keeps Markdown previews in CADE and routes nested links through the same session", async () => {
  const onFile = vi.fn();
  const viewer = new FileViewer({ onBack: vi.fn(), onFile });
  viewer.showFile("docs/readme.md", "[demo](demo.html) ![plot](a.png) [site](https://example.org)", "markdown");
  await vi.waitFor(() => expect(viewer.element.querySelector(".md-view.rendered")).toBeTruthy());
  expect(viewer.element.querySelector("img")).toBeNull();
  viewer.element.querySelectorAll<HTMLAnchorElement>("a:not([target])").forEach((a) => a.click());
  expect(onFile.mock.calls).toEqual([["docs/demo.html"], ["docs/a.png"]]);
  expect(viewer.element.querySelector("a[target=_blank]")?.textContent).toBe("site");
});

it("keeps local links inert in a viewer without a file handler", async () => {
  const viewer = new FileViewer({ onBack: vi.fn() });
  viewer.showFile("doc.md", "[demo](demo.html) ![plot](a.png)", "markdown");
  await vi.waitFor(() => expect(viewer.element.querySelector(".md-view.rendered")).toBeTruthy());
  expect(viewer.element.querySelector("a[href], img")).toBeNull();
});

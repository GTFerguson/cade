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

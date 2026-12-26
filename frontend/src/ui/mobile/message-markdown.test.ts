// @vitest-environment happy-dom
import { expect, it, vi } from "vitest";
import { renderMarkdown } from "./message-markdown";

it("routes local file URIs without accepting remote file hosts or script URLs", async () => {
  const root = document.createElement("div");
  const open = vi.fn();
  await renderMarkdown(root, "[demo](file:///project/a%20b.html) ![img](file:///project/a.png) " +
    "[remote](file://host/a.png) [bad](javascript:alert)", open);
  root.querySelectorAll("a").forEach((link) => link.click());
  expect(open.mock.calls).toEqual([["/project/a b.html"], ["/project/a.png"]]);
  expect(root.querySelector('[href^="file:"], [href^="javascript:"]')).toBeNull();
});

it("keeps web URLs in a separate tab", async () => {
  const root = document.createElement("div");
  await renderMarkdown(root, "[one](//example.org/a) [two](HTTPS://example.org/b)", vi.fn());
  expect(root.querySelectorAll('a[target="_blank"][rel="noopener noreferrer"]')).toHaveLength(2);
});

it("preserves literal hash and percent in inline filenames", async () => {
  const root = document.createElement("div");
  const open = vi.fn();
  await renderMarkdown(root, "`docs/a#%20.png`", open);
  root.querySelector("a")!.click();
  expect(open).toHaveBeenCalledWith("docs/a#%20.png");
});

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

it("preserves hidden directories in plain paths including CADE canvas output", async () => {
  const root = document.createElement("div");
  const open = vi.fn();
  await renderMarkdown(root, "See .cade/canvas/demo.html and .github/workflows/build.yml.", open);
  root.querySelectorAll<HTMLElement>(".chat-file-link").forEach((link) => link.click());
  expect(open.mock.calls).toEqual([[".cade/canvas/demo.html"], [".github/workflows/build.yml"]]);
});

it("recognises root filenames with line references without enabling URI schemes", async () => {
  const root = document.createElement("div");
  const open = vi.fn();
  await renderMarkdown(root, "[readme](README.md:22) `report.html:3:4` [bad](javascript:22)", open);
  root.querySelectorAll("a").forEach((link) => link.click());
  expect(open.mock.calls).toEqual([["README.md"], ["report.html"]]);
  expect(root.querySelector('[href^="javascript:"]')).toBeNull();
});

it("keeps numeric extensions and source references intact", async () => {
  const root = document.createElement("div");
  const open = vi.fn();
  await renderMarkdown(root, "build/test1.mp4 [source](main.py:22) [config](package.json:3) `index.ts:2:3`", open);
  root.querySelectorAll<HTMLElement>("a, .chat-file-link").forEach((link) => link.click());
  expect(open.mock.calls).toEqual([["build/test1.mp4"], ["main.py"], ["package.json"], ["index.ts"]]);
});

it("keeps styles from shared Markdown out of the surrounding interface", async () => {
  const heading = document.createElement("h1");
  const root = document.createElement("div");
  document.body.append(heading, root);
  try {
    const color = getComputedStyle(heading).color;
    await renderMarkdown(root, '# File\n\n<style>h1 {color: teal}</style>\n\n<span style="position:fixed">X</span>');
    expect(getComputedStyle(heading).color).toBe(color);
    expect(root.querySelector("style, [style]")).toBeNull();
    expect(root.textContent).toContain("X");
  } finally {
    heading.remove();
    root.remove();
  }
});

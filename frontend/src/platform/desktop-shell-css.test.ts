import postcss from "postcss";
import { describe, expect, it } from "vitest";
import { desktopShellCss, scopeSelector } from "../../tooling/desktop-shell-css";

const run = (css: string) => postcss([desktopShellCss()]).process(css, { from: undefined }).css;

describe("keeping the phone layout out of the desktop app", () => {
  it("makes phone rules match only a page without the desktop mark", () => {
    const out = run("@media (max-width: 768px) { .tab-bar { display: none; } button, .tab { min-height: 44px; } }");
    expect(out).toContain(':root:not([data-shell="desktop"]) .tab-bar');
    expect(out).toContain(':root:not([data-shell="desktop"]) button');
    expect(out).toContain(':root:not([data-shell="desktop"]) .tab');
  });

  it("scopes rules nested inside the phone query too", () => {
    const out = run("@media (max-width: 768px) { @supports (height: 100dvh) { .app-wrapper { height: 100dvh; } } }");
    expect(out).toContain(':root:not([data-shell="desktop"]) .app-wrapper');
  });

  it("applies the wide rules to the desktop app at any width as well", () => {
    const out = run("@media (min-width: 769px) { .touch-toolbar, .session-strip { display: none !important; } }");
    // Still under the query for browsers...
    expect(out).toMatch(/@media \(min-width: 769px\) \{\s*\.touch-toolbar,\s*\.session-strip/);
    // ...and unconditionally for the marked page.
    expect(out).toContain(':root[data-shell="desktop"] .touch-toolbar');
    expect(out).toContain(':root[data-shell="desktop"] .session-strip');
  });

  it("leaves other queries and plain rules alone", () => {
    const css = "@media (max-width: 500px) { .a { x: 1; } } .b { y: 2; }";
    expect(run(css)).toBe(css);
  });

  it("keeps html and :root selectors valid", () => {
    expect(scopeSelector("html", ':root:not([data-shell="desktop"])')).toBe('html:not([data-shell="desktop"])');
    expect(scopeSelector(":root .x", ':root[data-shell="desktop"]')).toBe(':root[data-shell="desktop"] .x');
  });
});

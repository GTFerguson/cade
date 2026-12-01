/**
 * PostCSS step that keeps the phone layout out of the desktop app.
 *
 * The phone layout is chosen by viewport width, and the desktop app's
 * viewport can be narrow for reasons that have nothing to do with a phone:
 * a small window, or its own page zoom (Ctrl+=), which divides the width.
 * The app marks its page `<html data-shell="desktop">` before anything
 * renders (src/platform/shell-kind.ts), and this step makes every width
 * query respect the mark:
 *
 * - rules under the phone query only match a page without the mark;
 * - rules under the wide query (which hide phone-only parts) also apply to
 *   a marked page at any width.
 *
 * Done at build time so that phone styles added later are covered without
 * anyone remembering to.
 */

/** The width at and under which the phone layout applies outside the app. */
export const PHONE_QUERY = "(max-width: 768px)";
export const WIDE_QUERY = "(min-width: 769px)";

const NOT_DESKTOP = ':root:not([data-shell="desktop"])';
const DESKTOP = ':root[data-shell="desktop"]';

/** Scope one selector under a root condition, keeping html and :root selectors valid. */
export function scopeSelector(selector: string, root: string): string {
  const s = selector.trim();
  const condition = root.slice(":root".length);
  if (/^:root\b/.test(s)) return `:root${condition}${s.slice(":root".length)}`;
  if (/^html\b/.test(s)) return `html${condition}${s.slice("html".length)}`;
  return `${root} ${s}`;
}

// Loosely typed so the config does not need postcss's types to build.
type Node = any;

function scopeRules(container: Node, root: string): void {
  container.walkRules((rule: Node) => {
    if (rule.parent?.type === "atrule" && /keyframes$/.test(rule.parent.name)) return;
    rule.selectors = rule.selectors.map((s: string) => scopeSelector(s, root));
  });
}

export function desktopShellCss() {
  return {
    postcssPlugin: "cade-desktop-shell",
    AtRule: {
      media(at: Node) {
        if (at.__cadeScoped) return;
        const params = at.params.replace(/\s+/g, " ").trim();
        if (params === PHONE_QUERY) {
          at.__cadeScoped = true;
          scopeRules(at, NOT_DESKTOP);
        } else if (params === WIDE_QUERY) {
          at.__cadeScoped = true;
          // The same rules, unconditionally, for the desktop app.
          const always = at.clone();
          scopeRules(always, DESKTOP);
          at.after(always.nodes);
        }
      },
    },
  };
}
desktopShellCss.postcss = true;

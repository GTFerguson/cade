import DOMPurify from "dompurify";
import { linkifyElement, patchLinks } from "@core/chat/linkify";
import { MarkdownRenderer } from "@core/chat/markdown-renderer";

let markdown: MarkdownRenderer | null = null;

// DOMPurify drops file: URLs. Convert local ones before validation on a
// private instance so no other renderer inherits this policy.
const cleaner = DOMPurify();
cleaner.addHook("uponSanitizeAttribute", (node, attr) => {
  if (!(node.nodeName === "A" && attr.attrName === "href") &&
      !(node.nodeName === "IMG" && attr.attrName === "src")) return;
  if (!/^file:\/\//i.test(attr.attrValue)) return;
  try {
    const url = new URL(attr.attrValue);
    if (url.host || url.pathname.startsWith("//")) attr.keepAttr = false;
    else attr.attrValue = url.pathname;
  } catch {
    attr.keepAttr = false;
  }
});

function fileLink(path: string, label: string): HTMLAnchorElement {
  const link = document.createElement("a");
  link.setAttribute("href", path);
  link.textContent = label;
  return link;
}

// Local images belong to the agent's filesystem. Keep them inert until a
// tap so scrolling through history never downloads every full-size image.
function linkFiles(root: HTMLElement, open?: (path: string) => void): void {
  for (const image of root.querySelectorAll("img")) {
    const src = image.getAttribute("src");
    if (!src || /^(?:[a-z][\w+.-]*:|\/\/)/i.test(src)) continue;
    const label = image.alt || src.split("/").pop() || "image";
    image.replaceWith(!open || image.closest("a") ? label : fileLink(src, label));
  }
  if (!open) {
    patchLinks(root);
    for (const link of root.querySelectorAll("a[href]:not([target])")) link.removeAttribute("href");
    return;
  }
  for (const code of root.querySelectorAll("code")) {
    if (code.closest("pre, a")) continue;
    const path = code.textContent?.trim();
    // A dotted identifier like Room.enter is common in inline code.
    if (!path || /\s|^\w+:/.test(path)) continue;
    if (/\/.*\.\w+(?::\d+(?::\d+)?)?$/.test(path) || /\.(?:html?|png|jpe?g|gif|webp|avif|pdf|md)$/i.test(path)) {
      code.replaceChildren(fileLink(encodeURIComponent(path.replace(/:\d+(?::\d+)?$/, "")), path));
    }
  }
  patchLinks(root, (href) => {
    let path = href.split(/[?#]/, 1)[0]!.replace(/:\d+(?::\d+)?$/, "");
    if (!path) return;
    try {
      path = decodeURIComponent(path);
    } catch {
      // A literal percent sign is valid in a filename.
    }
    open(path);
  });
  linkifyElement(root, open);
}

export async function renderMarkdown(el: HTMLElement, text: string, open?: (path: string) => void): Promise<void> {
  markdown ??= new MarkdownRenderer();
  const html = await markdown.mertex.render(text);
  // Both transcript replies and files may quote untrusted HTML.
  const root = cleaner.sanitize(html, { RETURN_DOM: true });
  if (root instanceof HTMLElement) linkFiles(root, open);
  el.replaceChildren(...root.childNodes);
  el.classList.add("rendered");
}

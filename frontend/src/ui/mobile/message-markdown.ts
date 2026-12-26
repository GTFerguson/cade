import DOMPurify from "dompurify";
import { linkifyElement, patchLinks } from "@core/chat/linkify";
import { MarkdownRenderer } from "@core/chat/markdown-renderer";

let markdown: MarkdownRenderer | null = null;
const lineSuffix = /:\d+(?::\d+)?$/;
const rootReference = /^[\w.-]+\.[a-z0-9]+:\d+(?::\d+)?$/i;
const documentName = /^[^\s/:]+\.(?:html?|png|jpe?g|gif|webp|bmp|ico|avif|pdf|md)$/i;

// DOMPurify drops file: URLs. Convert local ones before validation on a
// private instance so no other renderer inherits this policy.
const cleaner = DOMPurify();
cleaner.addHook("uponSanitizeAttribute", (node, attr) => {
  if (!(node.nodeName === "A" && attr.attrName === "href") &&
      !(node.nodeName === "IMG" && attr.attrName === "src")) return;
  // A filename followed by a line number looks like a URI scheme to
  // the sanitizer. Only strip the suffix for recognised filenames.
  if (rootReference.test(attr.attrValue)) attr.attrValue = attr.attrValue.replace(lineSuffix, "");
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
    const literal = code.textContent?.trim() ?? "";
    const path = literal.replace(lineSuffix, "");
    // A dotted identifier like Room.enter is common in inline code.
    if (!path || /\s|^\w+:/.test(path)) continue;
    if (/\/.*\.\w+$/.test(path) || documentName.test(path) || rootReference.test(literal)) {
      code.replaceChildren(fileLink(encodeURIComponent(path), literal));
    }
  }
  patchLinks(root, (href) => {
    let path = href.split(/[?#]/, 1)[0]!.replace(lineSuffix, "");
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
  const root = cleaner.sanitize(html, { RETURN_DOM: true, FORBID_TAGS: ["style"] });
  if (root instanceof HTMLElement) {
    for (const styled of root.querySelectorAll("[style]")) styled.removeAttribute("style");
    linkFiles(root, open);
  }
  el.replaceChildren(...root.childNodes);
  el.classList.add("rendered");
}

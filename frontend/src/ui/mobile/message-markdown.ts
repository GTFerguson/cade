import DOMPurify from "dompurify";
import { linkifyElement, patchLinks } from "@core/chat/linkify";
import { MarkdownRenderer } from "@core/chat/markdown-renderer";

let markdown: MarkdownRenderer | null = null;

function fileLink(path: string, label: string): HTMLAnchorElement {
  const link = document.createElement("a");
  link.setAttribute("href", path);
  link.textContent = label;
  return link;
}

// Local images belong to the agent's filesystem. Keep them inert until a
// tap so scrolling through history never downloads every full-size image.
function linkFiles(root: HTMLElement, open: (path: string) => void): void {
  for (const image of root.querySelectorAll("img")) {
    const src = image.getAttribute("src");
    if (!src || /^(?:[a-z][\w+.-]*:|\/\/)/i.test(src)) continue;
    const label = image.alt || src.split("/").pop() || "image";
    image.replaceWith(image.closest("a") ? label : fileLink(src, label));
  }
  for (const code of root.querySelectorAll("code")) {
    if (code.closest("pre, a")) continue;
    const path = code.textContent?.trim();
    // A dotted identifier like Room.enter is common in inline code.
    if (!path || /\s|^\w+:/.test(path)) continue;
    if (/\/.*\.\w+(?::\d+(?::\d+)?)?$/.test(path) || /\.(?:html?|png|jpe?g|gif|webp|avif|pdf|md)$/i.test(path)) {
      code.replaceChildren(fileLink(path, path));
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
  const root = DOMPurify.sanitize(html, { RETURN_DOM: true });
  if (open && root instanceof HTMLElement) linkFiles(root, open);
  el.replaceChildren(...root.childNodes);
  el.classList.add("rendered");
}

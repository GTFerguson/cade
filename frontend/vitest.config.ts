import { defineConfig } from "vitest/config";
import { resolve, dirname } from "path";
import { fileURLToPath } from "url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

export default defineConfig({
  resolve: {
    alias: {
      // The markdown renderer in core/frontend and what it imports, mapped
      // to frontend/'s copies exactly as vite.config.ts maps them.
      "mertex.md": resolve(__dirname, "../mertex.md/dist/mertex.esm.js"),
      marked: resolve(__dirname, "node_modules/marked"),
      "highlight.js": resolve(__dirname, "node_modules/highlight.js"),
      "katex/contrib/auto-render": resolve(__dirname, "node_modules/katex/dist/contrib/auto-render.mjs"),
      "katex/dist/katex.min.css": resolve(__dirname, "node_modules/katex/dist/katex.min.css"),
      katex: resolve(__dirname, "node_modules/katex"),
      mermaid: resolve(__dirname, "node_modules/mermaid"),
      "@core": resolve(__dirname, "../core/frontend"),
      // core/frontend imports Tauri packages installed under frontend/.
      // Resolving from core/ won't find them, so map the subpaths explicitly
      // (mirrors vite.config.ts). The imports are dynamic and gated on
      // isTauri(), so they never execute under test — they just need to resolve.
      "@tauri-apps/plugin-dialog": resolve(
        __dirname,
        "node_modules/@tauri-apps/plugin-dialog"
      ),
      "@tauri-apps/api/window": resolve(
        __dirname,
        "node_modules/@tauri-apps/api/window.js"
      ),
      "@tauri-apps/api/core": resolve(
        __dirname,
        "node_modules/@tauri-apps/api/core.js"
      ),
      "@tauri-apps/api/webview": resolve(
        __dirname,
        "node_modules/@tauri-apps/api/webview.js"
      ),
    },
  },
  test: {
    include: [
      "src/**/*.test.ts",
      "../core/frontend/**/*.test.ts",
    ],
    environment: "node",
    environmentMatchGlobs: [
      ["../core/frontend/chat/**/*.test.ts", "jsdom"],
    ],
  },
});

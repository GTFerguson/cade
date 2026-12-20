/**
 * Dev-only demo mode — activated by ?demo=<scenario> in the URL.
 *
 * Scenarios fire synthetic dashboard-data events into the WS client
 * so the real mobile UI code runs against fake game state without a
 * server. Only imported when import.meta.env.DEV is true.
 *
 * Usage:
 *   ?demo=mobile-npc      toolbar: "talking to Rex", exits n/e/down
 *   ?demo=mobile-explore  toolbar: "exploring Dockside Inn", same exits
 *   ?demo=mobile-walk     cycles through three rooms every 2.5 s
 *   ?demo=mobile-noexits  The Sealed Vault — no exits
 *   ?demo=bible-master    Padarax master bible rendered via entity_detail
 *   ?demo=bible-arc       Northern Goliath Warlord arc bible
 *   ?demo=mobile-remote   phone attached to a desktop-driven Claude Code session:
 *                         mirrored PTY size, unread/attention dots, live sessions,
 *                         recent file changes
 */

import type { WebSocketClient } from "./platform/websocket";
import type { LiveSessionInfo } from "./types";
import { queueApi } from "./ui/mobile/queue-api";
import type { HistoryMessage } from "./ui/mobile/quick-draw-screen";
import { applySavedTheme } from "./config/themes";
import bibleFixtures from "./demo-fixtures/bibles.json";

// ── Shared world fixture ─────────────────────────────────────────────

// Coordinates match the BFS direction vectors used by generate_world_map.py:
//   north=(0,-1,0)  south=(0,1,0)  east=(1,0,0)  west=(-1,0,0)
//   up=(0,0,1)  down=(0,0,-1)
const ROOMS = [
  { id: "room-inn",     title: "Dockside Inn",  x: 0, y:  0, z:  0 },
  { id: "room-alley",   title: "Back Alley",    x: 0, y: -1, z:  0 },
  { id: "room-harbour", title: "Harbour Front", x: 1, y:  0, z:  0 },
  { id: "room-cellar",  title: "The Cellar",    x: 0, y:  0, z: -1 },
  { id: "room-market",  title: "Salt Market",   x: 1, y: -1, z:  0 },
];

const EXITS = [
  { from: "room-inn",     to: "room-alley",   direction: "north", non_euclidean: false },
  { from: "room-inn",     to: "room-harbour", direction: "east",  non_euclidean: false },
  { from: "room-inn",     to: "room-cellar",  direction: "down",  non_euclidean: false },
  { from: "room-alley",   to: "room-inn",     direction: "south", non_euclidean: false },
  { from: "room-alley",   to: "room-market",  direction: "east",  non_euclidean: false },
  { from: "room-harbour", to: "room-inn",     direction: "west",  non_euclidean: false },
  { from: "room-harbour", to: "room-alley",   direction: "north", non_euclidean: false },
  { from: "room-market",  to: "room-alley",   direction: "west",  non_euclidean: false },
  { from: "room-market",  to: "room-harbour", direction: "south", non_euclidean: false },
  { from: "room-cellar",  to: "room-inn",     direction: "up",    non_euclidean: false },
];

const REX = { id: "npc-rex", name: "Rex Halverson" };

// ── Demo chat history ────────────────────────────────────────────────

const DEMO_CHAT = [
  { role: "assistant", content: "The Dockside Inn smells of salt water and cheap tallow. A low fire mutters in the hearth. Rex Halverson sits at the bar nursing something dark, his Admiralty coat folded over the stool beside him — as if he's saving it for someone who isn't coming." },
  { role: "user",      content: "Ask Rex about the harbour" },
  { role: "assistant", content: 'Rex turns the cup in his hands. "Harbour\'s quiet this time of year. Too quiet." He doesn\'t look at you when he says it. "Ships don\'t stay long. Not since the Crossing."' },
  { role: "user",      content: "What happened at the Crossing?" },
  { role: "assistant", content: 'A long pause. He finally sets the cup down. "Six years ago. You weren\'t here." It lands like a door closing. "Ask someone older. Or don\'t — most of them don\'t talk about it either."' },
  { role: "user",      content: "go north" },
  { role: "assistant", content: "You step out through the inn's rear door into the Back Alley. Cobblestones slick with last night's rain. Somewhere above, a gull shrieks once and goes quiet." },
  { role: "user",      content: "look around" },
  { role: "assistant", content: "The alley runs east toward the market and south back to the inn. A wooden crate has been pushed against the wall — recently, by the look of the scrape marks. Whatever was in it is gone." },
  { role: "user",      content: "examine the crate" },
  { role: "assistant", content: "Rough pine boards, salt-stained. The lid has been pried off and discarded nearby. Inside: nothing. But the base is damp in a way the sides aren't, and there's a faint smell — tar and something medicinal. Whatever was packed here was packed carefully." },
  { role: "user",      content: "go back to the inn" },
  { role: "assistant", content: "Rex hasn't moved. He glances at the door when you come in, then back to his cup. The fire has burned lower. The barkeep is wiping down glasses at the far end, not listening, or pretending not to." },
  { role: "user",      content: "Ask Rex about the crate in the alley" },
  { role: "assistant", content: 'His jaw tightens slightly. "Didn\'t see any crate." He takes a slow sip. "Alleys collect junk. Always have." He\'s not asking you to drop it. He\'s telling you.' },
  { role: "user",      content: "Press him on it" },
  { role: "assistant", content: 'Rex sets the cup down with a soft click that somehow sounds final. He turns to look at you for the first time. "You\'re new here," he says. Not unfriendly. Almost careful. "There are questions that don\'t get asked twice in Niverport. That\'s one of them." He picks the cup back up. "Drink something. Relax."' },
  { role: "user",      content: "Ask the barkeep instead" },
  { role: "assistant", content: 'The barkeep — a wide man with a close-trimmed beard going grey at the edges — sets a glass down without looking up. "Passing trade," he says quietly. "Move on." He\'s already moved to the other end of the bar.' },
  { role: "user",      content: "go east" },
  { role: "assistant", content: "The market lane is busier than the alley. Stalls selling rope, dried fish, lamp oil. A woman with ink-stained hands argues with a merchant over a ledger. Nobody looks your way. The smell of tar follows you from the alley." },
  { role: "user",      content: "look for anyone watching" },
  { role: "assistant", content: "Hard to say. The lane is full enough that watching wouldn't look like watching. A boy sitting on a barrel near the rope stall has been still for a while. Could be nothing. The ink-stained woman glances up once, then back to her argument with real-seeming irritation." },
];

function dashboardPayload(
  roomId: string,
  npcs: { id: string; name: string }[] = [],
) {
  const room = ROOMS.find((r) => r.id === roomId)!;
  return {
    sources: {
      game_room: [{ room_id: room.id, title: room.title }],
      game_npcs_in_room: npcs,
      game_map: [{ rooms: ROOMS, exits: EXITS, active_node: roomId }],
    },
  };
}

// ── Mock browse API for the project picker ────────────────────────
// Mirrors what /api/browse returns so the file picker works in demo mode.

const MOCK_FS: Record<string, string[]> = {
  "/home/gary/projects": [
    "admin-dash", "business-manager", "cade", "clann", "cognetic-site",
    "common-knowledge", "cv-site", "dream-decks", "EcoSim", "goodlet",
    "job-finder", "menshun-site", "misc", "money-printer", "nkrdn",
    "padarax", "scout-engine", "skillcracked", "socials", "tensyl",
  ],
};

const MOCK_TILDE_ROOT = "/home/gary/projects";

function resolveMockPath(path: string): string {
  if (path === "~" || path === "~/projects" || path === "~/projects/") return MOCK_TILDE_ROOT;
  if (path.startsWith("~/")) return `/home/gary/${path.slice(2)}`;
  return path;
}

(window as any).__MOCK_BROWSE__ = (path: string) => {
  const resolved = resolveMockPath(path);
  const names = MOCK_FS[resolved] ?? [];
  return {
    path: resolved,
    children: names.map((name) => ({
      name,
      path: `${resolved}/${name}`,
      type: "directory",
    })),
  };
};

// ── Scenario registry ────────────────────────────────────────────────

interface Scenario {
  /** Fire once on load */
  initial: unknown;
  /** If set, injected as dashboard-config so the dashboard renders views */
  config?: unknown;
  /** If set, cycle through these payloads on the given interval (ms) */
  walk?: { payloads: unknown[]; intervalMs: number };
}

const VIEWER_MD = `# The Dockside Inn

A low fire mutters in the hearth. Rex Halverson sits at the bar nursing something dark.

## Recent Events

- The crate in the alley was moved overnight
- Someone has been watching the market lane
- Rex won't talk about the Crossing

## Notes

> "There are questions that don't get asked twice in Niverport."

\`\`\`python
def solve_mystery():
    clues = gather_clues()
    return interrogate(clues)
\`\`\`
`;

// ── Callout (admonition) showcase fixture ────────────────────────────

const MERMAID_MD = `# Diagram Showcase

Mermaid blocks in the file viewer. Click a diagram to open the zoomable viewer.

\`\`\`mermaid
flowchart TB
  subgraph P[Perception lane]
    direction LR
    P1[Reconstruct pitch] --> P2[Validate boundaries]
    P3[Ball and player evidence] --> P4[Tracking evidence]
    P1 -. field context .-> P4
  end
  subgraph D[Dataset lane]
    direction LR
    D1[Define labels] --> D2[Labeling tool] --> D3[Frozen dataset]
  end
  D3 -. improved components .-> P4
  P2 --> V[Assisted study]
  P4 --> V
\`\`\`

\`\`\`mermaid
gitGraph
  commit
  branch feature
  commit
  checkout main
  merge feature
\`\`\`
`;

const CALLOUTS_MD = `# Callout Showcase

Obsidian-style callouts rendered as ASCII box-drawing panels. A normal
blockquote is left untouched for contrast:

> "There are questions that don't get asked twice in Niverport."

## The six core types

> [!NOTE]
> All three selection keys (**l/space/enter**) should work everywhere
> across every screen.

> [!TIP]
> Use semantic CSS variables, not raw hex. Themes override custom
> properties on \`:root\` at runtime.

> [!IMPORTANT]
> Section headers must be **13px** — an 11px header below 13px options
> looks broken.

> [!WARNING]
> Never use only one key for selection. Always support l/space/enter.

> [!CAUTION]
> Avoid modern web UI patterns — modals, shadows, and rounded corners
> clash with the terminal aesthetic.

> [!EXAMPLE]
> Headers render as \`[ REMOTE CONNECTIONS ]\`; options as \`[local project]\`.

## Custom titles, aliases, and nested content

> [!TIP] Pro tip: pin the line numbers
> The code viewer keeps line numbers \`position: sticky\` so they stay put
> during horizontal scroll.

> [!BUG] Known issue
> Shares the red CAUTION treatment but keeps its own label.

> [!NOTE] Body can hold real markdown
> Including lists:
>
> - first item
> - second item
>
> …and inline \`code\`, **bold**, and *emphasis*.
`;

// ── Phase 5 memory graph fixture ─────────────────────────────────────

const PHASE5_GRAPH = {
  type: "nkrdn-graph" as const,
  stats: { symbols: 247, memories: 12, orphans: 2 },
  modules: [
    {
      name: "backend",
      path: "backend",
      children: [
        {
          name: "auth",
          path: "backend/auth",
          children: [
            {
              uuid: "8f2e7a3c",
              name: "AuthService",
              fqn: "backend.auth.auth_service.AuthService",
              kind: "class" as const,
              file: "backend/auth/auth_service.py",
              line_start: 24,
              line_end: 180,
              memories: [
                {
                  uuid: "mem-001",
                  type: "decision" as const,
                  title: "use Result<T, AuthError> over throwing",
                  body: "Explicit error types beat throwing for auth: callers can pattern-match, errors don't unwind across async boundaries, and the type system documents what can go wrong at each call site. Telemetry gets structured error variants instead of stringified stack traces.",
                  date: "2026-01-31",
                  authored_by: "agent:claude",
                  session: "2026-01-31",
                  tags: ["error-handling", "auth", "api-shape"],
                  evidence: [
                    { kind: "doc" as const, uri: "docs/architecture/error-handling.md#auth-module" },
                    { kind: "doc" as const, uri: "docs/reference/result-types.md" },
                    { kind: "code" as const, uri: "code:entity/3a91f0d2 · TokenSigner.sign()" },
                    { kind: "external" as const, uri: "https://blog.burntsushi.net/rust-error-handling/" },
                  ],
                  rejected_alternatives: [
                    { label: "panic!", reason: "too aggressive for recoverable failures like bad credentials" },
                    { label: "Box<dyn>", reason: "loses the structured information needed for telemetry" },
                  ],
                },
                {
                  uuid: "mem-002",
                  type: "attempt" as const,
                  title: "async pipeline for token refresh — abandoned (race conditions)",
                  body: "Tried wiring TokenSigner through an async refresh pipeline so the verify path could lazily renew expired tokens. Two threads ended up signing simultaneously when a request arrived just after expiry, producing valid-but-mutually-stale token pairs. Reverted to synchronous refresh on the request path.",
                  date: "2026-01-15",
                  authored_by: "agent:claude",
                  session: "2026-01-15",
                  evidence: [
                    { kind: "code" as const, uri: "code:entity/8f2e7a3c · AuthService.refresh_token()" },
                  ],
                },
                {
                  uuid: "mem-003",
                  type: "note" as const,
                  title: "all handler methods follow verb_resource naming pattern",
                  body: "Pattern recurs across the module: authenticate_user, refresh_token, verify_signature, revoke_session. Worth preserving when adding new methods.",
                  date: "2026-02-04",
                  authored_by: "agent:claude",
                },
                {
                  uuid: "mem-004",
                  type: "decision" as const,
                  title: "throw on bad credentials, log inside service",
                  date: "2026-01-12",
                  superseded_by: "mem-001",
                },
              ],
              children: [
                {
                  uuid: "fn-001", name: "authenticate", fqn: "backend.auth.auth_service.AuthService.authenticate",
                  kind: "function" as const, file: "backend/auth/auth_service.py", line_start: 42, line_end: 78,
                  memories: [
                    {
                      uuid: "mem-005", type: "note" as const,
                      title: "rate limit bucket is per-IP, not per-user (intentional)",
                      date: "2026-04-29", authored_by: "agent:claude",
                    },
                  ],
                },
                {
                  uuid: "fn-002", name: "refresh_token", fqn: "backend.auth.auth_service.AuthService.refresh_token",
                  kind: "function" as const, file: "backend/auth/auth_service.py", line_start: 80, line_end: 110,
                  memories: [],
                },
                {
                  uuid: "fn-003", name: "verify_signature", fqn: "backend.auth.auth_service.AuthService.verify_signature",
                  kind: "function" as const, file: "backend/auth/auth_service.py", line_start: 112, line_end: 145,
                  memories: [],
                },
              ],
            },
            {
              uuid: "1c2d3e4f",
              name: "TokenSigner",
              fqn: "backend.auth.token_signer.TokenSigner",
              kind: "class" as const,
              file: "backend/auth/token_signer.py",
              line_start: 14,
              line_end: 92,
              memories: [],
            },
            {
              uuid: "5a6b7c8d",
              name: "UserStore",
              fqn: "backend.auth.user_store.UserStore",
              kind: "class" as const,
              file: "backend/auth/user_store.py",
              line_start: 22,
              line_end: 168,
              memories: [],
            },
          ],
        },
        {
          name: "users",
          path: "backend/users",
          children: [
            {
              uuid: "9e8d7c6b",
              name: "UserGateway",
              fqn: "backend.users.gateway.UserGateway",
              kind: "class" as const,
              file: "backend/users/gateway.py",
              line_start: 42,
              line_end: 120,
              memories: [
                {
                  uuid: "mem-006", type: "note" as const,
                  title: "duplicate-email race solved by unique index",
                  date: "2026-03-08", authored_by: "agent:claude",
                },
              ],
            },
          ],
        },
        {
          name: "memory",
          path: "backend/memory",
          children: [],
        },
      ],
    },
  ],
  tombstoned: [
    {
      uuid: "c40b9a18",
      name: "LegacyAuthService",
      fqn: "backend.auth.legacy_auth_service.LegacyAuthService",
      kind: "class" as const,
      file: "backend/auth/legacy_auth_service.py",
      tombstoned: true,
      deleted_at: "2026-03-15",
      previous_name: "AuthV1",
      memories: [
        {
          uuid: "mem-007", type: "decision" as const,
          title: "throw on bad credentials, log inside service",
          body: "Original auth pattern — superseded by current AuthService policy of returning Result<T, AuthError>. Kept here as historical context.",
          date: "2026-01-12", authored_by: "agent:claude",
        },
        {
          uuid: "mem-008", type: "attempt" as const,
          title: "tried sharing a connection pool with the gateway — caused deadlocks",
          body: "Deadlocked under load when both services wanted exclusive locks on overlapping users. Backed out; each service now manages its own pool.",
          date: "2025-11-20", authored_by: "agent:claude",
        },
      ],
    },
    {
      uuid: "deadbeef",
      name: "OldTokenService",
      fqn: "backend.auth.old_token_service.OldTokenService",
      kind: "class" as const,
      tombstoned: true,
      deleted_at: "2026-02-22",
      memories: [],
    },
  ],
  orphans: [
    {
      uuid: "mem-orphan-1",
      type: "decision" as const,
      title: "throw on bad credentials, log inside service",
      date: "2026-01-12",
      applies_to_name: "LegacyAuthService",
      candidates: [
        { uuid: "8f2e7a3c", name: "AuthService", fqn: "backend.auth.auth_service.AuthService", file: "backend/auth/auth_service.py", line: 24, confidence: 0.92 },
        { uuid: "5a6b7c8d", name: "UserStore",   fqn: "backend.auth.user_store.UserStore",       file: "backend/auth/user_store.py",   line: 22, confidence: 0.41 },
        { uuid: "9e8d7c6b", name: "UserGateway", fqn: "backend.users.gateway.UserGateway",        file: "backend/users/gateway.py",      line: 42, confidence: 0.18 },
      ],
    },
    {
      uuid: "mem-orphan-2",
      type: "attempt" as const,
      title: "tried sharing a connection pool with the gateway",
      date: "2025-11-20",
      applies_to_name: "LegacyAuthService",
      candidates: [
        { uuid: "9e8d7c6b", name: "UserGateway", fqn: "backend.users.gateway.UserGateway", file: "backend/users/gateway.py", line: 42, confidence: 0.41 },
      ],
    },
  ],
};

const PHASE5_CHAT = [
  { role: "user" as const, content: "let's add rate limiting to the auth service" },
  { role: "assistant" as const, content: "Looking at backend/auth/auth_service.py — there's a Decision attached from Jan 31 about using Result<T, AuthError> throughout this module. Rate-limit errors should follow the same pattern rather than throwing — keeps callers able to match on AuthError::RateLimited." },
  { role: "user" as const, content: "good plan" },
  { role: "assistant" as const, content: "I'll add a RateLimiter in backend/auth/rate_limiter.py, wire it into authenticate() in backend/auth/auth_service.py, and surface AuthError::RateLimited as a Result variant. After that I'll record the decision so future sessions see the rationale." },
];

function injectPhase5MemoryCaptures(ws: WebSocketClient): void {
  const fire = (delay: number, payload: Record<string, unknown>) => {
    setTimeout(() => ws.injectEvent("chat-stream", payload as any), delay);
  };

  // Decision capture — active state, then auto-collapses after the result.
  const decisionId = "demo-decision-1";
  fire(900, {
    event: "tool-use-start",
    toolId: decisionId,
    toolName: "record_decision",
    toolInput: {
      rationale: "Rate limiting uses token-bucket, not a sliding window — predictable burst tolerance and constant-time refill match the existing AuthError::RateLimited Result pattern.",
      alternatives: ["sliding window", "fixed window"],
      applies_to: ["AuthService"],
      importance: 7,
    },
  });
  fire(2200, {
    event: "tool-result",
    toolId: decisionId,
    toolName: "record_decision",
    status: "success",
    content: JSON.stringify({
      tool: "record_decision",
      uri_stem: "2026-05-05-rate-limiting-uses-token-bucket",
      path: "/demo/.cade/memory/2026-05-05-rate-limiting-uses-token-bucket.md",
      created: true,
      status: "written",
    }),
  });

  // Note capture — fires while the first toast is still visible so both
  // states are on screen at once.
  const noteId = "demo-note-1";
  fire(3400, {
    event: "tool-use-start",
    toolId: noteId,
    toolName: "record_note",
    toolInput: {
      observation: "RateLimiter falls back to an in-process counter when Redis is unreachable — keeps auth available but resets per-process.",
      applies_to: ["RateLimiter"],
      importance: 4,
    },
  });
  fire(4500, {
    event: "tool-result",
    toolId: noteId,
    toolName: "record_note",
    status: "success",
    content: JSON.stringify({
      tool: "record_note",
      uri_stem: "2026-05-05-ratelimiter-redis-fallback",
      path: "/demo/.cade/memory/2026-05-05-ratelimiter-redis-fallback.md",
      created: true,
      status: "written",
    }),
  });

  fire(5200, { event: "done" });
}

/**
 * A page of the kind an agent draws: self-contained, scripted, and reporting
 * on its own sandbox so the isolation is visible in the demo.
 */
const HTML_PAGE = `<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>Request latency</title>
<style>
  body { margin: 0; padding: 24px; background: #0f1419; color: #d7dce2; font: 14px/1.5 ui-monospace, monospace; }
  h1 { font-size: 16px; margin: 0 0 4px; }
  .sub { color: #7d8794; margin-bottom: 20px; }
  .bar { display: flex; align-items: center; gap: 10px; margin: 6px 0; }
  .bar span:first-child { width: 90px; color: #7d8794; }
  .bar i { display: block; height: 14px; background: #5fb3a1; width: 0; transition: width .6s ease; }
  #checks { margin-top: 24px; padding-top: 12px; border-top: 1px solid #2a323c; color: #7d8794; }
  #checks b { color: #d7dce2; font-weight: normal; }
</style>
</head>
<body>
<h1>Request latency by endpoint</h1>
<div class="sub">p95, milliseconds</div>
<div id="bars"></div>
<div id="checks"></div>
<script>
  const data = [["/api/view", 42], ["/ws", 8], ["/api/chat", 310], ["/api/memory", 127]];
  const max = Math.max(...data.map((d) => d[1]));
  const bars = document.getElementById("bars");
  for (const [name, ms] of data) {
    const row = document.createElement("div");
    row.className = "bar";
    row.innerHTML = "<span>" + name + "</span><i></i><span>" + ms + "</span>";
    bars.appendChild(row);
    requestAnimationFrame(() => { row.querySelector("i").style.width = (ms / max) * 260 + "px"; });
  }
  let parent = "reachable";
  try { void window.parent.document.body; } catch { parent = "blocked"; }
  let storage = "reachable";
  try { void window.localStorage.length; } catch { storage = "blocked"; }
  document.getElementById("checks").innerHTML =
    "scripts: <b id='scripts'>running</b> · parent DOM: <b id='parent'>" + parent +
    "</b> · storage: <b id='storage'>" + storage + "</b> · origin: <b id='origin'>" + self.origin + "</b>";
</script>
</body>
</html>
`;

const SCENARIOS: Record<string, Scenario> = {
  "mobile-remote": {
    initial: null,
  },
  "phase5-memory": {
    initial: PHASE5_GRAPH,
  },
  "viewer": {
    initial: {
      sources: {},
    },
  },
  "callouts": {
    initial: {
      sources: {},
    },
  },
  "mermaid": {
    initial: {
      sources: {},
    },
  },
  "html": {
    initial: {
      sources: {},
    },
  },
  "plans-pane": {
    initial: {
      sources: {},
    },
  },
  "bible-master": {
    initial: { sources: {} },
  },
  "bible-arc": {
    initial: { sources: {} },
  },
  "mobile-npc": {
    initial: dashboardPayload("room-inn", [REX]),
  },
  "mobile-explore": {
    initial: dashboardPayload("room-inn"),
  },
  "mobile-noexits": {
    initial: {
      sources: {
        game_room: [{ room_id: "room-vault", title: "The Sealed Vault" }],
        game_npcs_in_room: [],
        game_map: [{ rooms: [{ id: "room-vault", title: "The Sealed Vault" }], exits: [] }],
      },
    },
  },
  "mobile-walk": {
    initial: dashboardPayload("room-inn"),
    walk: {
      intervalMs: 2500,
      payloads: [
        dashboardPayload("room-inn"),
        dashboardPayload("room-alley"),
        dashboardPayload("room-market"),
        dashboardPayload("room-harbour"),
      ],
    },
  },
  "mobile-dashboard": {
    initial: {
      sources: {
        tasks: [
          { id: "t1", title: "Wire mobile screen", status: "todo" },
          { id: "t2", title: "Responsive CSS", status: "todo" },
          { id: "t3", title: "Touch drag-drop", status: "doing" },
          { id: "t4", title: "Trace WS wiring", status: "done" },
          { id: "t5", title: "Production build", status: "done" },
        ],
        inventory: [
          { item: "Iron Ingot", qty: 12, value: "8g" },
          { item: "Silk Bolt", qty: 3, value: "21g" },
          { item: "Healing Tonic", qty: 7, value: "15g" },
        ],
        crew: [
          { name: "Rex", role: "Captain", status: "Aboard" },
          { name: "Mira", role: "Navigator", status: "Ashore" },
        ],
        meta: [
          { key: "Port", value: "Dockside" },
          { key: "Gold", value: "342g" },
          { key: "Day", value: "17" },
        ],
      },
    },
    config: {
      dashboard: { title: "Mobile Dashboard Demo" },
      data_sources: {},
      stats: [],
      views: [
        {
          id: "overview",
          title: "Overview",
          layout: "grid-2col",
          panels: [
            {
              component: "kanban",
              title: "Tasks",
              source: "tasks",
              fields: [],
              columns: [
                { status: "todo", label: "To Do" },
                { status: "doing", label: "Doing" },
                { status: "done", label: "Done" },
              ],
              badges: [],
              filter: {},
              sortable: false,
              filterable: [],
              searchable: [],
              inline_edit: [],
              options: {},
              extra: {},
              sidebar_filters: [],
            },
            {
              component: "table",
              title: "Inventory",
              source: "inventory",
              fields: [],
              columns: ["item", "qty", "value"],
              badges: [],
              filter: {},
              sortable: true,
              filterable: [],
              searchable: [],
              inline_edit: [],
              options: {},
              extra: {},
              sidebar_filters: [],
            },
            {
              component: "cards",
              title: "Crew",
              source: "crew",
              fields: ["role", "status"],
              columns: [],
              badges: [],
              filter: {},
              sortable: false,
              filterable: [],
              searchable: [],
              inline_edit: [],
              options: {},
              extra: {},
              sidebar_filters: [],
            },
            {
              component: "key-value",
              title: "Voyage",
              source: "meta",
              fields: [],
              columns: [],
              badges: [],
              filter: {},
              sortable: false,
              filterable: [],
              searchable: [],
              inline_edit: [],
              options: {},
              extra: {},
              sidebar_filters: [],
            },
          ],
          sidebar_filters: [],
        },
      ],
    },
  },
};

// ── Activation ───────────────────────────────────────────────────────

/**
 * A phone attached to a session the desktop is driving. Exercises every
 * remote-access surface without a backend: cold-attach scrollback, the
 * controller's wider PTY size, a live-sessions reply, file changes for the
 * recent list, and an attention event a few seconds in.
 */
function injectMobileRemote(ws: WebSocketClient): void {
  const esc = "\x1b";
  const transcript =
    `${esc}[1;36m✻ Welcome to Claude Code!${esc}[0m\r\n\r\n` +
    `${esc}[90m  /help for help, /status for your current setup${esc}[0m\r\n\r\n` +
    `${esc}[90m  cwd: ~/projects/cade${esc}[0m\r\n\r\n` +
    `${esc}[1m> ${esc}[0mfix the flaky reconnect test\r\n\r\n` +
    `${esc}[32m●${esc}[0m I'll start by reading the test to see what it waits on.\r\n\r\n` +
    `${esc}[32m●${esc}[0m ${esc}[1mRead${esc}[0m(backend/tests/test_websocket_integration.py)\r\n` +
    `  ${esc}[90m⎿  Read 480 lines${esc}[0m\r\n\r\n` +
    `${esc}[32m●${esc}[0m The test closes the socket and immediately asserts on the\r\n` +
    `  reconnect count; the close is asynchronous in the browser. I'll\r\n` +
    `  detach the handlers before closing.\r\n\r\n` +
    `${esc}[32m●${esc}[0m ${esc}[1mUpdate${esc}[0m(core/frontend/platform/ws-client.ts)\r\n` +
    `  ${esc}[90m⎿  Updated 1 file (+9 -2)${esc}[0m\r\n\r\n` +
    // The dialog as Claude Code 2.1 draws it, so the queue's card can read it.
    ` Bash command\r\n` +
    `  ${esc}[90mnpx vitest run ws-client${esc}[0m\r\n` +
    ` Do you want to proceed?\r\n` +
    ` ${esc}[36m❯ 1. Yes${esc}[0m\r\n` +
    `   2. Yes, and don't ask again for npx vitest commands in\r\n` +
    `      /home/gary/projects/cade\r\n` +
    `   3. Yes, and switch to auto mode · auto mode handles these prompts for you\r\n` +
    `   4. No\r\n\r\n` +
    ` Esc to cancel · Tab to amend\r\n`;

  ws.injectEvent("connected", {
    type: "connected",
    workingDir: "/demo",
    sessionRestored: true,
    connectionId: "phone-demo",
    cliAgent: { id: "claude-code", displayName: "Claude Code", capabilities: {} },
  });
  ws.injectEvent("session-restored", {
    type: "session-restored",
    sessionId: "demo",
    sessionKey: "claude",
    scrollback: transcript,
    seq: 42,
  });
  // The desktop owns the PTY at 120 columns; the phone mirrors it.
  ws.injectEvent("pty-size", {
    type: "pty-size",
    sessionKey: "claude",
    cols: 120,
    rows: 40,
    controller: "desktop-demo",
  });
  ws.injectEvent("file-tree", { type: "file-tree", data: [] });
  // The branch's pull request is failing checks: the strip's mark and the
  // menu's words both show it.
  ws.injectEvent("session-pr", {
    type: "session-pr",
    sessionId: "demo",
    pr: {
      number: 412, title: "Reconnect: detach handlers before closing", url: "https://github.com/",
      draft: false, checks: "failing", review: "required", conflicts: false,
    },
  });
  const changes = [
    ["core/frontend/platform/ws-client.ts", "modified"],
    ["docs/plans/remote-access-overhaul.md", "modified"],
    ["frontend/src/platform/websocket.test.ts", "created"],
  ];
  changes.forEach(([path, event], i) => {
    setTimeout(
      () => ws.injectEvent("file-changes", { type: "file-changes", changes: [{ path, event }] }),
      200 * (i + 1),
    );
  });
  setTimeout(() => {
    ws.injectEvent("session-attention", {
      type: "session-attention",
      sessionId: "demo",
      attention: "input",
      kind: "permission",
      message: "Claude needs your permission to use Bash",
    });
  }, 3000);
  // Live sessions on the "server", answered whenever the menu opens. Each
  // waiting one carries the agent screen the backend renders, so the queue
  // offers answers whether or not the phone has a tab on it.
  const started = Date.now() / 1000;
  const permissionScreen = (command: string) => [
    "● Running the tests",
    "",
    "────────────────────────────────────────",
    " Bash command",
    "",
    `   ${command}`,
    "",
    " Do you want to proceed?",
    " ❯ 1. Yes",
    "   2. Yes, and don't ask again for this",
    "      command in this project",
    "   3. No",
    "",
    " Esc to cancel · Tab to amend",
  ];
  const demoTabId = (): string => (window as any).__cadeApp?.tabManager?.getActiveTabId() ?? "demo";
  const sessions = (): LiveSessionInfo[] => {
    const prompting = Date.now() / 1000 - started >= 3;
    return [
      {
        id: demoTabId(), label: "demo", projectPath: "/home/gary/projects/cade",
        agent: "claude-code", createdAt: 0, lastActivity: Date.now() / 1000, alive: true, clients: 2,
        attention: prompting ? "input" : "working",
        attentionKind: prompting ? "permission" : null,
        attentionAt: started + 3,
        attentionMessage: prompting ? "Bash: npx vitest run ws-client" : null,
        terminals: {},
        ...(prompting && { screen: permissionScreen("npx vitest run ws-client") }),
      },
      // Sessions that wait on nothing: the queue lists them above the bars.
      {
        id: "working-demo", label: "dream-decks", projectPath: "/home/gary/projects/dream-decks",
        agent: "claude-code", createdAt: 0, lastActivity: Date.now() / 1000, alive: true, clients: 1,
        attention: "working", attentionAt: started - 30, terminals: {},
      },
      {
        id: "quiet-demo", label: "common-knowledge", projectPath: "/home/gary/projects/common-knowledge",
        agent: "claude-code", createdAt: 0, lastActivity: Date.now() / 1000, alive: true, clients: 0,
        attention: null, attentionAt: 0, terminals: {},
      },
      {
        id: "codex-demo", label: "padarax", projectPath: "/home/gary/projects/padarax",
        agent: "codex", createdAt: 0, lastActivity: Date.now() / 1000, alive: true, clients: 1,
        attention: "idle", attentionAt: started - 600, terminals: {},
        attentionMessage:
          "The quest log now saves on every room change, so a crash no longer loses progress.\n\n" +
          "Tests pass (212). I pushed feature/quest-log and opened #88. Want me to start on the map fog next?",
        pullRequest: {
          number: 88, title: "Quest log", url: "https://github.com/",
          draft: false, checks: "passing", review: "approved", conflicts: false,
        },
      },
      {
        id: "shell-demo", label: "nkrdn", projectPath: "/home/gary/projects/nkrdn",
        agent: "claude-code", createdAt: 0, lastActivity: Date.now() / 1000, alive: true, clients: 0,
        attention: "input", attentionKind: "question", attentionAt: started - 120,
        attentionMessage: "Claude has a question about the rebuild schedule", terminals: {},
        screen: [
          " ☐ Rebuild",
          "",
          " Which should run the rebuild?",
          "",
          " ❯ 1. Systemd timer at 03:00",
          "      Runs nightly, whatever changed",
          "   2. After each merge to main",
          "      Rebuilds only when main moves",
          "   3. Type something.",
          "",
          " Enter to select · ↑/↓ to navigate · Esc to cancel",
        ],
      },
      // Joins the queue a while in, so the queue's "new" mark can be seen.
      ...(Date.now() / 1000 - started >= 12
        ? [{
            id: "late-demo", label: "airplai", projectPath: "/home/gary/projects/airplai",
            agent: "claude-code", createdAt: 0, lastActivity: Date.now() / 1000, alive: true, clients: 0,
            attention: "input" as const, attentionKind: "permission" as const, attentionAt: started + 12,
            attentionMessage: "Bash: git push origin feature/sso", terminals: {},
            screen: permissionScreen("git push origin feature/sso"),
          }]
        : []),
    ] as LiveSessionInfo[];
  };
  queueApi.listSessions = async () => sessions();
  // Recent messages for the queue's cards, answered as the backend would.
  const talk: Record<string, HistoryMessage[]> = {
    "codex-demo": [
      { role: "user", text: "make the quest log survive a crash" },
      { role: "assistant", text: "Checking where the log is written.", phase: "commentary" },
      {
        role: "tool", text: "rg -n persist src/quest",
        tool: {
          name: "exec", title: "rg -n persist src/quest", detail: null, command: "rg -n persist src/quest",
          status: "ok", output: "src/quest/log.ts:41:  persist(): void {\nsrc/game/quit.ts:12:  questLog.persist();",
          diff: null, todos: null,
        },
      },
      {
        role: "assistant",
        text:
          "The log only saved on quit. Two ways to fix it:\n\n" +
          "| Option | Cost |\n|---|---|\n| **Save on every room change** | one write per move |\n| Save on a timer | can lose up to 30 s |\n\n" +
          "I'll take the first and call `QuestLog.persist()` from `Room.enter`.",
      },
      {
        role: "tool", text: "Edit: src/world/room.ts",
        tool: {
          name: "Edit", title: "src/world/room.ts", detail: null, command: null, status: "ok", output: null,
          diff: "@@ -18,4 +18,5 @@\n   enter(player: Player): void {\n     this.visitors.add(player);\n+    questLog.persist();\n     this.announce(player);\n   }",
          todos: null,
        },
      },
      {
        role: "tool", text: "npm test",
        tool: {
          name: "exec", title: "npm test", detail: null, command: "npm test", status: "error",
          output: "FAIL src/world/room.test.ts\n  \u2715 enter announces the player (4 ms)\n    expected persist to be mocked\n\nTests: 1 failed, 211 passed, 212 total",
          diff: null, todos: null,
        },
      },
      {
        role: "tool", text: "npm test",
        tool: {
          name: "exec", title: "npm test", detail: null, command: "npm test", status: "ok",
          output: "Tests: 212 passed, 212 total", diff: null, todos: null,
        },
      },
      {
        role: "assistant",
        text:
          "The quest log now saves on every room change, so a crash no longer loses progress.\n\n" +
          "Tests pass (212). I pushed feature/quest-log and opened #88. Want me to start on the map fog next?",
      },
    ],
    "shell-demo": [
      { role: "user", text: "schedule the nightly rebuild" },
      { role: "assistant", text: "Two options: a systemd timer at 03:00, or a rebuild after each merge to main." },
      { role: "tool", text: "Which should run the rebuild?" },
    ],
  };
  queueApi.messages = (sessionId: string) => {
    const messages =
      talk[sessionId] ?? [
        { role: "user" as const, text: "fix the flaky reconnect test" },
        { role: "assistant" as const, text: "I'll start by reading the test to see what it waits on." },
        { role: "tool" as const, text: "Read: backend/tests/test_websocket_integration.py" },
        { role: "assistant" as const, text: "The close is asynchronous; I'll detach the handlers before closing." },
        { role: "tool" as const, text: "Bash: npx vitest run ws-client" },
      ];
    return after(150, { sessionId, messages, start: 0, total: messages.length });
  };
  // A reply to a finished turn: the first does not get there, to show the
  // card that says so; the retry is typed in.
  let replies = 0;
  const after = <T,>(ms: number, value: T) => new Promise<T>((resolve) => setTimeout(() => resolve(value), ms));
  queueApi.reply = () => after(400, replies++ > 0 ? null : "the session has ended");
  // A dialog answer from a card, typed in as the backend would.
  queueApi.answer = () => after(300, null);
  // Ending a session from its conversation, and the projects [new] offers.
  queueApi.end = () => after(300, null);
  queueApi.projects = () =>
    after(200, {
      root: "/home/demo/projects",
      projects: [
        { name: "cade", path: "/home/demo/projects/cade", modified: Date.now() / 1000 - 300, handoffs: 1 },
        { name: "nkrdn", path: "/home/demo/projects/nkrdn", modified: Date.now() / 1000 - 7200, handoffs: 0 },
        { name: "padarax", path: "/home/demo/projects/padarax", modified: Date.now() / 1000 - 90000, handoffs: 2 },
      ],
      agents: [
        { id: "claude-code", name: "Claude Code", available: true, default: true },
        { id: "codex", name: "Codex", available: true, default: false },
      ],
    });
  // File listing for the search screen, answered the same way.
  const files = () =>
    ws.injectEvent("file-list", {
      type: "file-list",
      root: null,
      truncated: false,
      files: [
        "backend/terminal/sessions.py",
        "backend/terminal/attention.py",
        "backend/websocket.py",
        "core/frontend/platform/ws-client.ts",
        "frontend/src/terminal/terminal.ts",
        "frontend/src/terminal/terminal-manager.ts",
        "frontend/src/ui/mobile.ts",
        "frontend/src/ui/mobile/session-strip.ts",
        "docs/plans/remote-access-overhaul.md",
        "README.md",
      ],
    });
  setTimeout(files, 800);
  setInterval(files, 4000);
}

export function activateDemoMode(ws: WebSocketClient): void {
  const params = new URLSearchParams(window.location.search);
  const key = params.get("demo");
  if (!key) return;

  const scenario = SCENARIOS[key];
  if (!scenario) {
    console.warn(`[demo] unknown scenario "${key}". Available:`, Object.keys(SCENARIOS));
    return;
  }

  console.info(`[demo] activating scenario "${key}"`);

  if (key === "mobile-remote") {
    setTimeout(() => injectMobileRemote(ws), 400);
    return;
  }

  // Force the Padarax theme regardless of whatever is in localStorage.
  localStorage.setItem("cade-theme", "padarax");
  applySavedTheme();

  // Delay all injections until context.initialize() has fully returned and
  // registered its WS handlers. There's an `await import("../dashboard")` in
  // initialize() that yields control; if we inject here (synchronously) the
  // project-context `connected` handler won't be registered yet and
  // setMode("chat") is never called, so the ChatPane never receives
  // chat-history. 400 ms is also enough for the padarax-dashboard.json fetch.
  // Bible scenarios need the Padarax bible viewer factory registered
  // before file-content fires, so launchPreset.viewers piggy-backs on
  // the synthetic connected event.
  const isBibleScenario = key === "bible-master" || key === "bible-arc";
  const launchPreset = isBibleScenario
    ? {
        viewers: [
          { pattern: "content/worlds/padarax/bibles/generated/enriched/", viewer: "bible" },
          { pattern: "content/worlds/padarax/bibles/", viewer: "bible" },
        ],
      }
    : undefined;

  setTimeout(() => {
    ws.injectEvent("connected", {
      type: "connected",
      workingDir: "/demo",
      resumed: true,
      providers: [{ name: "padarax", type: "api", model: "demo", capabilities: { streaming: false, tool_use: false, vision: false } }],
      defaultProvider: "padarax",
      ...(launchPreset ? { launchPreset } : {}),
    });

    if (key === "phase5-memory") {
      ws.injectEvent("nkrdn-graph", PHASE5_GRAPH as any);
      ws.injectEvent("file-tree", { type: "file-tree", data: [] });
      ws.injectEvent("chat-history", { type: "chat-history", messages: PHASE5_CHAT });
      injectPhase5MemoryCaptures(ws);
      return;
    }

    if (isBibleScenario) {
      const fixtureKey = key === "bible-master" ? "master" : "arc_northern_goliath_warlord";
      const record = (bibleFixtures as Record<string, unknown>)[fixtureKey];
      const filePath = key === "bible-master"
        ? "content/worlds/padarax/bibles/generated/enriched/master.json"
        : "content/worlds/padarax/bibles/generated/enriched/northern-goliath-warlord.json";
      ws.injectEvent("dashboard-data", { sources: {} });
      ws.injectEvent("file-tree", { type: "file-tree", data: [] });
      ws.injectEvent("file-content", {
        type: "file-content",
        path: filePath,
        content: JSON.stringify(record, null, 2),
        fileType: "json",
      });
      return;
    }

    ws.injectEvent("dashboard-data", scenario.initial);
    if (scenario.config) {
      ws.injectEvent("dashboard-config", {
        type: "dashboard-config",
        config: scenario.config,
      });
    }
    ws.injectEvent("chat-history", { type: "chat-history", messages: DEMO_CHAT });

    if (key === "viewer") {
      ws.injectEvent("dashboard-config", {
        type: "dashboard-config",
        config: {
          dashboard: { title: "Demo" },
          data_sources: {},
          views: [],
          stats: [],
          extra_roots: [
            { name: "common-knowledge", path: "../common-knowledge", label: "common-knowledge", default: true },
            { name: "padarax", path: "../padarax", label: "padarax" },
            { name: "design-system", path: "../design-system", label: "design-system" },
            { name: "shared-types", path: "../shared-types", label: "shared-types" },
          ],
        },
      });
      ws.injectEvent("file-tree", { type: "file-tree", data: [] });
      ws.injectEvent("file-content", {
        type: "file-content",
        path: "docs/dockside-inn.md",
        content: VIEWER_MD,
        fileType: "markdown",
      });
    }

    if (key === "callouts") {
      ws.injectEvent("file-tree", { type: "file-tree", data: [] });
      ws.injectEvent("file-content", {
        type: "file-content",
        path: "docs/callout-showcase.md",
        content: CALLOUTS_MD,
        fileType: "markdown",
      });
    }

    if (key === "mermaid") {
      ws.injectEvent("file-tree", { type: "file-tree", data: [] });
      ws.injectEvent("file-content", {
        type: "file-content",
        path: "docs/diagram-showcase.md",
        content: MERMAID_MD,
        fileType: "markdown",
      });
    }

    if (key === "html") {
      ws.injectEvent("file-tree", { type: "file-tree", data: [] });
      ws.injectEvent("file-content", {
        type: "file-content",
        path: ".cade/canvas/latency-chart.html",
        content: HTML_PAGE,
        fileType: "html",
      });
    }

    if (key === "plans-pane") {
      const now = Date.now() / 1000;
      ws.injectEvent("plans-list", {
        type: "plans-list",
        root: "/demo",
        handoffs: [
          {
            name: "compact-2026-05-30-1430.md",
            relPath: "docs/plans/handoff/compact-2026-05-30-1430.md",
            title: "Plans & Handoffs pane — session handoff",
            modified: now - 600,
            isLatest: true,
          },
          {
            name: "compact-2026-05-28-0915.md",
            relPath: "docs/plans/handoff/compact-2026-05-28-0915.md",
            title: "Desktop OSC 8 link handling",
            modified: now - 200000,
          },
        ],
        plans: [
          {
            name: "plans-and-handoffs-pane.md",
            relPath: "docs/plans/plans-and-handoffs-pane.md",
            title: "Plans & Handoffs Pane",
            modified: now - 90000,
          },
        ],
      });
      ws.injectEvent("file-content", {
        type: "file-content",
        path: "docs/plans/handoff/compact-2026-05-30-1430.md",
        content:
          "# Plans & Handoffs pane — session handoff\n\n## State\n\n" +
          "Backend GET_PLANS_LIST shipped; the pane renders as a right-pane mode.\n",
        fileType: "markdown",
      });
      // Reveal the Plans pane (the apply fn has no app handle, so reach it
      // via the global set in main.ts) once the tab context exists. All access
      // is optional so it degrades to "populated but not auto-shown".
      setTimeout(() => {
        const app = (window as any).__cadeApp;
        const ctx =
          app?.getActiveTabContext?.() ??
          app?.tabManager?.getActiveTab?.()?.context;
        ctx?.setRightPaneMode?.("plans");
        ctx?.getRightPane?.()?.getPlansPane?.()?.refresh?.();
      }, 500);
    }

    if (scenario.walk) {
      const { payloads, intervalMs } = scenario.walk;
      let idx = 0;
      setInterval(() => {
        idx = (idx + 1) % payloads.length;
        ws.injectEvent("dashboard-data", payloads[idx]);
      }, intervalMs);
    }
  }, 400);
}

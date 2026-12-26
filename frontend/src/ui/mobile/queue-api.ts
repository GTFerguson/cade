/**
 * The phone queue's requests to the backend, over HTTP.
 *
 * Not over the tabs' sockets: a phone's sockets die while it sleeps, and on
 * waking each waits for an unanswered ping before reconnecting, so for the
 * first seconds after the phone is picked up (often all the time it is
 * looked at) a socket request goes nowhere. An HTTP request opens its own
 * connection and works as soon as the page is visible.
 *
 * An object of functions rather than bare exports so the demo can answer
 * for the backend.
 */

import { apiBase } from "../../config/config";
import type { FileContentMessage, LiveSessionInfo } from "../../types";
import type { ProjectsListing } from "../../local/project-picker";
import type { MessagesPage, Question } from "./quick-draw-screen";

/** How long a queue request may take before the phone gives up on it. */
export const QUEUE_REQUEST_TIMEOUT_MS = 8_000;

export interface QueueApi {
  /** Every live session, waiting ones with their agent's screen; null when it could not be fetched. */
  listSessions(): Promise<LiveSessionInfo[] | null>;
  /** A page of a session's conversation, ending before `before` or at the latest; null when it could not be fetched. */
  messages(sessionId: string, before?: number): Promise<MessagesPage | null>;
  file(sessionId: string, path: string): Promise<Omit<FileContentMessage, "type"> | null>;
  /** Type a reply into a session's agent; why it was not, or null once it was. */
  reply(sessionId: string, text: string, question?: Question): Promise<string | null>;
  /** Pick a dialog option by its key; why it was not, or null once it was. */
  answer(sessionId: string, key: string, label: string): Promise<string | null>;
  /** End a session and close the tabs open on it, anywhere; why it was not, or null once it was. */
  end(sessionId: string): Promise<string | null>;
  /** The projects a new session can be started in, and the agents it can run; null when not listed. */
  projects(): Promise<ProjectsListing | null>;
}

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), QUEUE_REQUEST_TIMEOUT_MS);
  try {
    return await fetch(`${apiBase()}${path}`, { credentials: "include", ...init, signal: abort.signal });
  } finally {
    clearTimeout(timer);
  }
}

/** POST a queue action and read back why it was refused, or null when it went in. */
async function act(path: string, body: unknown): Promise<string | null> {
  let res: Response;
  try {
    res = await request(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    return "the phone could not reach CADE; try again in a moment";
  }
  if (!res.ok) return `CADE refused it (${res.status})`;
  const result = (await res.json()) as { ok?: boolean; reason?: string | null };
  return result.ok ? null : (result.reason ?? "refused");
}

export const queueApi: QueueApi = {
  async listSessions() {
    try {
      const res = await request("/api/sessions?screens=true");
      if (!res.ok) return null;
      const body = (await res.json()) as { sessions?: LiveSessionInfo[] };
      return body.sessions ?? [];
    } catch {
      return null;
    }
  },
  async messages(sessionId, before) {
    try {
      const query = before !== undefined ? `?before=${before}` : "";
      const res = await request(`/api/sessions/${encodeURIComponent(sessionId)}/messages${query}`);
      if (!res.ok) return null;
      return (await res.json()) as MessagesPage;
    } catch {
      return null;
    }
  },
  async file(sessionId, path) {
    try {
      const query = new URLSearchParams({ path });
      const res = await request(`/api/sessions/${encodeURIComponent(sessionId)}/file?${query}`);
      return res.ok ? await res.json() : null;
    } catch {
      return null;
    }
  },
  reply: (sessionId, text, question) => act(`/api/sessions/${encodeURIComponent(sessionId)}/reply`, { text, question }),
  answer: (sessionId, key, label) =>
    act(`/api/sessions/${encodeURIComponent(sessionId)}/answer`, { key, label }),
  async end(sessionId) {
    let res: Response;
    try {
      res = await request(`/api/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
    } catch {
      return "the phone could not reach CADE; try again in a moment";
    }
    // Already gone is what was asked for.
    return res.ok || res.status === 404 ? null : `CADE refused it (${res.status})`;
  },
  async projects() {
    try {
      const res = await request("/api/projects");
      return res.ok ? ((await res.json()) as ProjectsListing) : null;
    } catch {
      return null;
    }
  },
};

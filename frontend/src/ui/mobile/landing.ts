/**
 * Where a phone lands when it opens CADE.
 *
 * The phone is for answering agents, and the queue that does that lives on
 * an open tab. A menu of every running session in between only makes the
 * user pick one at random to get there, so a phone opens one for them: its
 * own tabs from last time where they are still running, else the session
 * the queue would deal first. The menu is left for when nothing is running,
 * and there is nothing to answer.
 */

import { drawQueue, type QueueSession } from "./quick-draw";

export interface LandingSession extends QueueSession {
  alive: boolean;
}

export type PhoneLanding<S> =
  | { kind: "resume"; keep: Set<string> }
  | { kind: "attach"; session: S }
  | null;

/**
 * `savedTabIds` are the tabs this phone had open last time; `live` the
 * backend's sessions, newest activity first; `reopenable` the sessions the
 * backend can bring back with their agent after it stopped. Saved tabs
 * whose session has ended for good are left behind: reopening one would
 * start a new shell in an old project rather than show an agent.
 */
export function phoneLanding<S extends LandingSession>(
  savedTabIds: string[],
  live: S[],
  reopenable: Iterable<string> = [],
): PhoneLanding<S> {
  const alive = live.filter((s) => s.alive);
  const back = new Set(reopenable);

  const aliveIds = new Set(alive.map((s) => s.id));
  // A session started from this phone has its only tab here. After the
  // backend restarts nothing else asks for it, so the phone must.
  const keep = savedTabIds.filter((id) => aliveIds.has(id) || back.has(id));
  if (keep.length > 0) return { kind: "resume", keep: new Set(keep) };
  if (alive.length === 0) return null;

  return { kind: "attach", session: drawQueue(alive)[0]?.session ?? alive[0]! };
}

/**
 * The session to show as a conversation when the phone enters `id`, or null
 * when only its terminal can be shown: the conversation is read from a
 * session the backend lists as running.
 */
export function sessionToEnter(id: string, live: { id: string; alive: boolean }[]): string | null {
  return live.some((s) => s.id === id && s.alive) ? id : null;
}

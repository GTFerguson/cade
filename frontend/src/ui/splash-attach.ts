/**
 * Label for a live backend session offered on the start splash. A phone
 * with no saved tabs has no other way to reach a session started elsewhere.
 */

import { liveSessionName } from "../tabs/session-title";
import type { LiveSessionInfo, SavedSessionInfo } from "../types";

export function attachOptionLabel(
  session: Pick<LiveSessionInfo, "label" | "labelCustom" | "title" | "projectPath" | "agent" | "attention">,
): string {
  const name = liveSessionName({ id: "session", ...session });
  const state =
    session.attention === "input" ? " · needs you" : session.attention === "idle" ? " · done" : "";
  return `ATTACH ${name} · ${session.agent}${state}`;
}

/** The splash entry for a session the backend can reopen. */
export function reopenOptionLabel(
  session: Pick<SavedSessionInfo, "label" | "labelCustom" | "title" | "projectPath" | "agent">,
): string {
  return `REOPEN ${liveSessionName({ id: "session", ...session })} · ${session.agent}`;
}

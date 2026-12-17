/**
 * What a tab was showing, kept with the tab so it comes back the same.
 *
 * Only what differs from a new tab is stored, and only the states that can
 * be put back without anything else being true: the full-width dashboard,
 * the second terminal, and the right pane's plans and dashboard modes. The
 * right pane's other modes belong to something that is not saved (an open
 * editor, a selected symbol, running worker agents).
 */

export interface TabView {
  viewMode?: "dashboard";
  terminal?: "manual";
  rightPane?: "plans" | "dashboard";
}

/** What the tab's parts say they are showing now. */
export interface LiveView {
  viewMode: string;
  terminal: string;
  rightPane: string;
}

/** A saved view read back from storage, keeping only what is understood. */
export function cleanTabView(raw: unknown): TabView | undefined {
  if (typeof raw !== "object" || raw === null) return undefined;
  const from = raw as Record<string, unknown>;
  const view: TabView = {};
  if (from.viewMode === "dashboard") view.viewMode = "dashboard";
  if (from.terminal === "manual") view.terminal = "manual";
  if (from.rightPane === "plans" || from.rightPane === "dashboard") view.rightPane = from.rightPane;
  return isDefaultView(view) ? undefined : view;
}

export function isDefaultView(view: TabView | undefined): boolean {
  return !view || (!view.viewMode && !view.terminal && !view.rightPane);
}

export function sameView(a: TabView | undefined, b: TabView | undefined): boolean {
  return (
    (a?.viewMode ?? null) === (b?.viewMode ?? null) &&
    (a?.terminal ?? null) === (b?.terminal ?? null) &&
    (a?.rightPane ?? null) === (b?.rightPane ?? null)
  );
}

/**
 * The view to save: what is showing, except that a saved part still waiting
 * to be put back stands as saved. A tab restores in steps (the dashboard
 * only once its config arrives), and a change to one part in the meantime
 * must not record the others at their defaults.
 */
export function viewToSave(live: LiveView, pending: TabView): TabView {
  const view: TabView = {};
  if (pending.viewMode ?? (live.viewMode === "dashboard" ? "dashboard" : undefined)) {
    view.viewMode = "dashboard";
  }
  if (pending.terminal ?? (live.terminal === "manual" ? "manual" : undefined)) {
    view.terminal = "manual";
  }
  const rightPane =
    pending.rightPane ??
    (live.rightPane === "plans" || live.rightPane === "dashboard" ? live.rightPane : undefined);
  if (rightPane) view.rightPane = rightPane;
  return view;
}

/**
 * Which kind of page this is: the desktop app's, or a browser's.
 *
 * The phone layout follows viewport width, but the desktop app's viewport
 * can be narrow without being a phone: a small window, or the app's own
 * page zoom, which divides the width. The app always gets the desktop
 * layout. The page is marked here for the CSS (tooling/desktop-shell-css.ts
 * scopes the width queries to an unmarked page) and asked here by code.
 */

import { isTauri } from "../config/config";

/** At and under this viewport width, a browser page uses the phone layout. */
export const PHONE_LAYOUT_MAX_WIDTH = 768;

export function isDesktopShell(): boolean {
  return isTauri();
}

/** Mark the page for the CSS; called before the interface renders. */
export function markShell(): void {
  if (isDesktopShell()) document.documentElement.setAttribute("data-shell", "desktop");
}

/** Whether the page uses the phone layout at this width. */
export function usesPhoneLayout(width: number = window.innerWidth): boolean {
  return width <= PHONE_LAYOUT_MAX_WIDTH && !isDesktopShell();
}

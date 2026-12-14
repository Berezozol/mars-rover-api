// Page views for Umami, recorded by hand: the tracker's auto-tracking is off, because filters rewrite the
// address with `replaceState` and must not count. Without the script (dev, blocked, Do Not Track) all of
// this is a quiet no-op.
import { UMAMI_TAG_SELECTOR } from "./analyticsTag";
import { NAVIGATE_EVENT, type NavDetail } from "./router";

interface UmamiTracker {
  track: (arg?: unknown) => unknown;
}

function tracker(): UmamiTracker | undefined {
  const u = (window as unknown as { umami?: UmamiTracker }).umami;
  return u && typeof u.track === "function" ? u : undefined;
}

/** The owner's own browsers opt out with `localStorage["umami.disabled"]`; Do Not Track is honoured too. */
function optedOut(): boolean {
  try {
    if (window.localStorage.getItem("umami.disabled")) return true;
  } catch {
    // Storage may be unavailable: nothing to read.
  }
  const dnt = navigator.doNotTrack ?? (window as unknown as { doNotTrack?: string }).doNotTrack;
  return dnt === "1" || dnt === "yes";
}

let pending: string | undefined;

function send(path: string): void {
  try {
    const t = tracker();
    if (t) t.track((props: Record<string, unknown>) => ({ ...props, url: path }));
  } catch {
    // Analytics must never break the page.
  }
}

/** Record a page view for a path (no query, no hash). Does nothing without the script. */
export function trackPageView(path: string): void {
  if (typeof window === "undefined" || optedOut()) return;
  const clean = path.split(/[?#]/)[0] || "/";
  if (tracker()) {
    send(clean);
    return;
  }
  // The deferred script may load after the first view: keep the latest path and send it on load.
  const tag = document.querySelector<HTMLScriptElement>(UMAMI_TAG_SELECTOR);
  if (!tag) return;
  const first = pending === undefined;
  pending = clean;
  if (first) {
    tag.addEventListener(
      "load",
      () => {
        const p = pending;
        pending = undefined;
        if (p !== undefined) send(p);
      },
      { once: true },
    );
  }
}

/** Count the first page view and every later navigation by link or Back/Forward (not `replace`). */
export function initAnalytics(): void {
  if (typeof window === "undefined") return;
  trackPageView(window.location.pathname);
  window.addEventListener(NAVIGATE_EVENT, (e) => {
    if ((e as CustomEvent<NavDetail>).detail?.replace) return;
    trackPageView(window.location.pathname);
  });
}

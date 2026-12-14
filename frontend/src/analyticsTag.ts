// The Umami script tag and its attribute names: the one place to adjust them. Used by the Vite config
// (build time) and by `analytics.ts` (to find the tag at run time). No browser APIs here.

/** Same-origin script path (the server proxies it to Umami). */
export const UMAMI_SCRIPT_SRC = "/_s/s.js";
/** Where the tracker posts events (it appends `/api/send`). */
export const UMAMI_HOST_URL = "https://solindex.net/_s";
/** Host the tracker may run on. */
export const UMAMI_DOMAINS = "solindex.net";
/** Selector of the tag in the page. */
export const UMAMI_TAG_SELECTOR = "script[data-website-id]";

/** Attributes of the script tag (the website id is added by `umamiTag`). */
export const UMAMI_ATTRS: Record<string, string> = {
  "data-host-url": UMAMI_HOST_URL,
  "data-auto-track": "false",
  "data-do-not-track": "true",
  "data-domains": UMAMI_DOMAINS,
  "data-exclude-search": "true",
};

/** The `<script>` tag for a website id, or an empty string when there is no (valid) id. */
export function umamiTag(websiteId: string | undefined): string {
  const id = (websiteId ?? "").trim();
  if (!/^[0-9a-zA-Z-]{8,64}$/.test(id)) return "";
  const attrs = Object.entries(UMAMI_ATTRS)
    .map(([k, v]) => `${k}="${v}"`)
    .join(" ");
  return `<script defer src="${UMAMI_SCRIPT_SRC}" data-website-id="${id}" ${attrs}></script>`;
}

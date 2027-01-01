// The head of a page (title, description, canonical, robots) and its `h1`, lead and links.
// `resolveHead` is pure: the server has the same function, both are checked against
// `tests/fixtures/seo/cases.json`. The rest keeps the document right during in-app navigation.
import { useEffect } from "preact/hooks";
import { matchTemplate } from "../routeTable";
import { NAVIGATE_EVENT, safeDecode, useLocation, type NavDetail } from "../router";
import { PAGES, ROVERS, type PageEntry, type PageLink } from "./pages";

export interface Seo {
  pages: Record<string, PageEntry>;
}

/** Raw values of the placeholders; dates are ISO, counts are plain numbers. */
export type Facts = Partial<Record<string, string | number | null>>;

export interface Head {
  title: string | null;
  description: string | null;
  canonical: string | null;
  robots: string | null;
  h1: string | null;
  lead: string[] | null;
  links: PageLink[] | null;
}

const NOINDEX = "noindex, follow";
const MAX_SOL = 2147483647;

export const NOT_FOUND: Head = {
  title: "Page not found — Sol Index",
  description: null,
  canonical: null,
  robots: NOINDEX,
  h1: "Page not found",
  lead: null,
  links: null,
};

function format(name: string, value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") return "";
  if (name === "photos") return Number(value).toLocaleString("en-US");
  if (name === "photos_total") {
    // Millions, rounded down to one decimal.
    const tenths = Math.floor(Number(value) / 100_000);
    return tenths > 0 ? (tenths / 10).toFixed(1) : "";
  }
  if (name === "earth_date" || name === "landing_date") return String(value).slice(0, 10);
  return String(value);
}

/** One replacement pass; `null` if any placeholder has no value. */
function fill(template: string, facts: Facts): string | null {
  let missing = false;
  const out = template.replace(/\{([a-z_]+)\}/g, (_, name: string) => {
    let v = format(name, facts[name]);
    if (!v && name === "photo_title") {
      const camera = format("camera_name", facts.camera_name);
      const sol = format("sol", facts.sol);
      if (camera && sol) v = `${camera}, sol ${sol}`;
    }
    if (!v) missing = true;
    return v;
  });
  return missing ? null : out;
}

/** The text without the sentences that have an empty placeholder. */
function sentences(text: string | undefined, facts: Facts): string | null {
  if (!text) return null;
  const kept = text
    .split(/(?<=[.!?])\s+/)
    .map((s) => fill(s, facts))
    .filter((s) => s !== null);
  return kept.join(" ") || null;
}

/**
 * `pending` (the data is still loading, interface only): a page is not called missing for lack of it.
 */
function resolve(
  seo: Seo,
  path: string,
  query: string,
  facts: Facts | null,
  base: string | null,
  pending: boolean,
): Head {
  const parts = path.split("/").filter(Boolean).map(safeDecode);
  const found = matchTemplate(parts);
  if (!found) return NOT_FOUND;
  const { template, params } = found;
  if (params.rover && !ROVERS.includes(params.rover)) return NOT_FOUND;
  const q = new URLSearchParams(query);
  const clean = template.replace(/\{([a-z_]+)\}/g, (_, name: string) => params[name] ?? "");
  let entry = seo.pages[clean] ?? seo.pages[template];
  if (!entry) return NOT_FOUND;

  const values: Facts = { ...facts, ...params };
  let canonicalPath = clean;
  // A page that has nothing to show for this rover.
  const empty = !!entry.rovers && !!params.rover && !entry.rovers.includes(params.rover);
  let noindex = !entry.index || empty;
  const rawSol = template === "/rovers/{rover}" ? q.get("sol") : null;
  if (rawSol !== null) {
    if (/^\d+$/.test(rawSol) && Number(rawSol) <= MAX_SOL) {
      entry = { ...entry, ...seo.pages[`${template}?sol`] };
      values.sol = Number(rawSol);
      canonicalPath += `?sol=${values.sol}`;
      if (!pending && !(Number(values.photos) > 0)) noindex = true;
    } else {
      noindex = true;
    }
  }
  if (entry.filters.some((name) => q.has(name))) noindex = true;
  if (template === "/photos/{photo_id}" && !pending && !format("sol", values.sol)) noindex = true;

  // A sol without photos does not exist.
  if (
    template === "/rovers/{rover}/sols/{sol}/conditions" &&
    !pending &&
    !(Number(values.photos) > 0)
  )
    noindex = true;

  const lead = (empty ? [] : (entry.lead ?? []))
    .map((t) => sentences(t, values))
    .filter((t) => t !== null);
  const links = (entry.links ?? []).flatMap((l) => {
    const href = fill(l.href, values);
    const text = fill(l.text, values);
    return href !== null && text !== null ? [{ href, text }] : [];
  });
  return {
    title: fill(entry.title, values),
    description: sentences(entry.description, values),
    canonical: !noindex && base ? base.replace(/\/+$/, "") + canonicalPath : null,
    robots: noindex ? NOINDEX : null,
    h1: entry.h1 ? fill(entry.h1, values) : null,
    lead: lead.length ? lead : null,
    links: links.length ? links : null,
  };
}

export function resolveHead(
  seo: Seo,
  path: string,
  query: string,
  facts: Facts | null,
  base: string | null,
): Head {
  return resolve(seo, path, query, facts, base, false);
}

// --- The document ---

const DEFAULT_TITLE = "Sol Index — Mars rover raw images";
const DEFAULT_DESCRIPTION = "Unofficial browser for raw images from the Mars rovers, sol by sol.";

let cachedBase: string | null = null;

/** The site address the server has rendered: `site-base`, else canonical or `og:url`; else none. */
function siteBase(): string | null {
  if (cachedBase) return cachedBase;
  const href =
    document.head.querySelector('meta[name="site-base"]')?.getAttribute("content") ??
    document.head.querySelector('link[rel="canonical"]')?.getAttribute("href") ??
    document.head.querySelector('meta[property="og:url"]')?.getAttribute("content");
  try {
    cachedBase = href ? new URL(href).origin : null;
  } catch {
    cachedBase = null;
  }
  return cachedBase;
}

function tag(selector: string, create: () => Element, attr: string, value: string | null): void {
  let el = document.head.querySelector(selector);
  if (value === null) {
    el?.remove();
    return;
  }
  if (!el) el = document.head.appendChild(create());
  el.setAttribute(attr, value);
}

function meta(key: "name" | "property", name: string, content: string | null): void {
  tag(
    `meta[${key}="${name}"]`,
    () => {
      const el = document.createElement("meta");
      el.setAttribute(key, name);
      return el;
    },
    "content",
    content,
  );
}

export function applyHead(head: Head): void {
  siteBase();
  const title = head.title ?? DEFAULT_TITLE;
  const description = head.description ?? DEFAULT_DESCRIPTION;
  document.title = title;
  meta("name", "description", description);
  meta("name", "robots", head.robots);
  meta("property", "og:title", title);
  meta("property", "og:description", description);
  meta("property", "og:url", head.canonical);
  tag(
    'link[rel="canonical"]',
    () => {
      const el = document.createElement("link");
      el.rel = "canonical";
      return el;
    },
    "href",
    head.canonical,
  );
}

interface ServerPage {
  path: string;
  h1: string;
  lead: string[];
}

let server: ServerPage | null = null;
let serverHead = false;
let navigated = false;

if (typeof window !== "undefined") {
  window.addEventListener(NAVIGATE_EVENT, (e) => {
    if (!(e as CustomEvent<NavDetail>).detail?.replace) navigated = true;
  });
}

/** Called once before the first render, while the server's block is still inside `root`. */
export function captureServerPage(root: Element): void {
  siteBase();
  serverHead = !!document.head.querySelector('meta[property="og:title"]');
  const h1 = root.querySelector("h1")?.textContent?.trim();
  if (!h1) return;
  server = {
    path: window.location.pathname,
    h1,
    lead: [...root.querySelectorAll("p")]
      .filter((p) => !p.querySelector("a") && !p.closest("noscript"))
      .map((p) => p.textContent?.trim() ?? "")
      .filter(Boolean),
  };
}

/** The heading and lead the server sent, while the page that was loaded is still open. */
export function serverPage(): ServerPage | null {
  return server && !navigated && server.path === window.location.pathname ? server : null;
}

/** Heading and lead of a page whose texts need no data. */
export function pageText(key: string): { h1: string; lead: string[] } {
  const entry = PAGES[key]!;
  return { h1: entry.h1 ?? "", lead: entry.lead ?? [] };
}

/**
 * Keep the head right for the current address and return its heading and lead.
 * `facts`: `undefined` while the data loads, `null` when there is nothing at this address.
 * `off`: another component of the page does this.
 */
export function useHead(facts: Facts | null | undefined, opts: { off?: boolean } = {}): Head {
  const { pathname, search } = useLocation();
  const pending = facts === undefined;
  // While loading, the rover's id stands in for its name.
  const id = /^\/rovers\/([^/]+)/.exec(pathname)?.[1] ?? "";
  const provisional = id ? { rover_name: id.charAt(0).toUpperCase() + id.slice(1) } : {};
  const head = resolve(
    { pages: PAGES },
    pathname,
    search,
    pending ? provisional : facts,
    siteBase(),
    pending,
  );
  const key = JSON.stringify([pathname, head]);
  useEffect(() => {
    // The server's head is already right for the page that was loaded.
    if (opts.off || (pending && serverHead && !navigated)) return;
    applyHead(head);
    // `key` stands for `head`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, pending, opts.off]);
  const first = pending ? serverPage() : null;
  return first ? { ...head, h1: first.h1, lead: first.lead } : head;
}

// The head a server would send and what the document head says now (AC-16).
import {
  curiosity,
  ingenuity,
  manifest,
  page,
  pending,
  perseverance,
  samplesResponse,
  spirit,
} from "./helpers";

export const SITE = "https://solindex.net";

/** Puts the server's tags into the jsdom head, as `app/api/page_head.py` renders them. */
export function serverHead(tags: {
  title: string;
  description?: string;
  canonical?: string;
  robots?: string;
  siteBase?: boolean;
}): void {
  const esc = (v: string) => v.replace(/&/g, "&amp;").replace(/"/g, "&quot;");
  document.head.innerHTML = [
    `<title>${esc(tags.title)}</title>`,
    tags.siteBase ? `<meta name="site-base" content="${SITE}">` : "",
    tags.description ? `<meta name="description" content="${esc(tags.description)}">` : "",
    tags.canonical ? `<link rel="canonical" href="${tags.canonical}">` : "",
    tags.canonical ? `<meta property="og:url" content="${tags.canonical}">` : "",
    tags.robots ? `<meta name="robots" content="${tags.robots}">` : "",
    `<meta property="og:title" content="${esc(tags.title)}">`,
  ].join("");
}

const attr = (selector: string, name: string): string | null =>
  document.head.querySelector(selector)?.getAttribute(name) ?? null;

export const currentHead = () => ({
  title: document.title,
  description: attr('meta[name="description"]', "content"),
  canonical: attr('link[rel="canonical"]', "href"),
  robots: attr('meta[name="robots"]', "content"),
});

/** The server's block inside the root, as `app/api/page_head.py` renders it. */
export function serverBlock(h1: string, lead: string[]): HTMLElement {
  const root = document.body.appendChild(document.createElement("div"));
  const block = root.appendChild(document.createElement("div"));
  block.className = "page-lead";
  block.appendChild(document.createElement("h1")).textContent = h1;
  for (const text of lead) block.appendChild(document.createElement("p")).textContent = text;
  return root;
}

export const ALL_ROVERS = [perseverance, curiosity, spirit, ingenuity, pending];

/** Empty answers for the data of every rover page. */
export function roverPageRoutes(): Record<string, object> {
  const routes: Record<string, object> = {
    "/api/v2/rovers": { items: ALL_ROVERS },
    "/api/v2/photos": page([]),
  };
  for (const r of ALL_ROVERS) {
    const base = `/api/v2/rovers/${r.id}`;
    const none = { rover: r.id, available: false, updated_at: null, source_max_sol: null };
    routes[base] = r;
    routes[`${base}/photos`] = page([]);
    routes[`${base}/cameras`] = { items: [] };
    routes[`${base}/manifest`] = manifest(r, []);
    routes[`${base}/traverse`] = { type: "FeatureCollection", features: [], ...none };
    routes[`${base}/location`] = { items: [], ...none };
  }
  routes["/api/v2/rovers/ingenuity/flights"] = { items: [] };
  routes["/api/v2/rovers/perseverance/samples"] = samplesResponse([]);
  return routes;
}

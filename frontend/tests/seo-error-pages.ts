// The pages of "the first API call fails": their address, the call and the texts.
export const SEARCH_LEAD =
  "Find photos from several rovers at once: by sol or date, camera, time of day on Mars and frame " +
  "size. For one rover and one sol, the rover photo browser is quicker.";
export const STATS_LEAD =
  "How many photos each rover has sent, by month, year or camera. Counts come from the same sync " +
  "summaries as the Timeline, so they are instant.";

const ROVERS_CALL = "/api/v2/rovers";

export interface ErrorPage {
  name: string;
  path: string;
  /** The first API call of the page. */
  call: string;
  h1: string;
  /** What the server sends (it knows the data). */
  serverLead: string;
  /** What the interface can write by itself: sentences that need data are left out. */
  ownLead: string | null;
  /** The server's `h1` when it differs from `h1` (it knows the photo's title). */
  serverH1?: string;
}

const same = (name: string, path: string, h1: string, lead: string): ErrorPage => ({
  name,
  path,
  call: ROVERS_CALL,
  h1,
  serverLead: lead,
  ownLead: lead,
});

export const ERROR_PAGES: ErrorPage[] = [
  {
    name: "photos",
    path: "/rovers/curiosity",
    call: ROVERS_CALL,
    h1: "Curiosity photos",
    serverLead:
      "1,184,530 raw photos taken by Curiosity on Mars, up to sol 5066. Landed on 2012-08-06.",
    ownLead: null,
  },
  same(
    "map",
    "/rovers/curiosity/map",
    "Curiosity route map",
    "The path Curiosity has driven on Mars, with photos taken along the way.",
  ),
  same(
    "timeline",
    "/rovers/curiosity/timeline",
    "Curiosity mission timeline",
    "Photos taken by Curiosity on Mars, counted per sol since landing. Select a sol to browse its photos.",
  ),
  same(
    "flights",
    "/rovers/ingenuity/flights",
    "Ingenuity flights",
    "The flight log of Ingenuity on Mars: date, sol, distance, altitude, speed and duration of each flight. Data published by NASA/JPL; sols are Perseverance sols.",
  ),
  same(
    "samples",
    "/rovers/perseverance/samples",
    "Perseverance rock samples",
    "Rock samples collected by Perseverance: where and when each was taken, with photos.",
  ),
  same("search", "/search", "Search photos", SEARCH_LEAD),
  same("stats", "/stats", "Stats", STATS_LEAD),
  {
    name: "photo",
    path: "/photos/81234",
    call: "/api/v2/photos/81234",
    h1: "Photo 81234",
    serverH1: "Mars Perseverance Sol 2031: SuperCam Camera",
    serverLead:
      "Mars photo taken by Perseverance with SuperCam Remote Micro Imager on sol 2031, 2026-11-06.",
    ownLead: null,
  },
];

// `Retry-After: 60` for 429: a short one is waited out and the call repeated.
export const FAILURES = [
  { status: 429, code: "rate_limited", headers: { "Retry-After": "60" } },
  { status: 503, code: "db_unavailable", headers: {} },
] as const;

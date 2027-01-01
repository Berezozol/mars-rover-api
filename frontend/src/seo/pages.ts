// All page texts of the interface for search engines and social cards, one entry per route template.
// The build emits them as `dist/seo.json` (the server puts them into the HTML) and the interface shows
// the same strings. No DOM and no runtime imports: the Vite config loads this file.
// Placeholders are the ones of `PLACEHOLDERS`; a sentence with an empty one is left out.

export const PLACEHOLDERS = [
  "rover",
  "rover_name",
  "photos",
  "photos_total",
  "max_sol",
  "landing_date",
  "sol",
  "earth_date",
  "photo_id",
  "photo_title",
  "camera_name",
  "credit",
];

export interface PageLink {
  href: string;
  text: string;
}

export interface PageEntry {
  lang: "en";
  /** False: the page always asks robots not to index it. */
  index: boolean;
  /** In the site map: yes, no, or for these rovers. */
  sitemap: boolean | string[];
  /** The rovers the page has content for; for any other one: noindex, no canonical, no lead. */
  rovers?: string[];
  /** Query parameters that make the page a filtered view (`noindex`). */
  filters: string[];
  title: string;
  description?: string;
  h1?: string;
  lead?: string[];
  links?: PageLink[];
}

/** Every rover of the registry: any other id in an address is "not found". */
export const ROVERS = ["curiosity", "perseverance", "opportunity", "spirit", "ingenuity"];
/** Positions are published for these only. */
const MAPPED = ["curiosity", "perseverance"];
/** These carry weather instruments. */
const WEATHER_DATA = ["curiosity", "perseverance"];

const HOME: PageLink = { href: "/", text: "All Mars photos" };
const SEARCH: PageLink = { href: "/search", text: "Search photos" };
const MARS: PageLink = { href: "/mars", text: "Map of Mars" };
const STATS: PageLink = { href: "/stats", text: "Photo counts" };
const WEATHER: PageLink = { href: "/data/weather", text: "Mars weather by sol" };
const ROVER: PageLink = { href: "/rovers/{rover}", text: "{rover_name} photos" };
const TIMELINE: PageLink = { href: "/rovers/{rover}/timeline", text: "{rover_name} timeline" };

const ROVER_LINKS: PageLink[] = [TIMELINE, MARS, SEARCH, HOME];
const SECTION_LINKS: PageLink[] = [ROVER, TIMELINE, HOME];

/** An entry whose description and lead are the same text. */
const page = (
  title: string,
  h1: string,
  text: string,
  rest: Pick<PageEntry, "sitemap" | "rovers" | "filters" | "links">,
): PageEntry => ({
  lang: "en",
  index: true,
  title,
  description: text,
  h1,
  lead: [text],
  ...rest,
});

/** A service page: never indexed, no lead. */
const service = (title: string, h1: string): PageEntry => ({
  lang: "en",
  index: false,
  sitemap: false,
  filters: [],
  title,
  h1,
  links: [HOME, SEARCH, MARS],
});

const PHOTO_FILTERS = [
  "earth_date",
  "camera",
  "sample_type",
  "site",
  "drive_from",
  "drive_to",
  "page",
  "per_page",
];
const DATA_FILTERS = ["rover", "from", "to", "param"];

const dataSet = (title: string, h1: string, text: string, sitemap = true): PageEntry =>
  page(title, h1, text, {
    sitemap,
    filters: DATA_FILTERS,
    links: [{ href: "/data", text: "All datasets" }, WEATHER, HOME],
  });

const rover = page(
  "{rover_name} photos from Mars — Sol Index",
  "{rover_name} photos",
  "{photos} raw photos taken by {rover_name} on Mars, up to sol {max_sol}. Landed on {landing_date}.",
  { sitemap: ROVERS, filters: PHOTO_FILTERS, links: ROVER_LINKS },
);

export const PAGES: Record<string, PageEntry> = {
  "/": page(
    "Mars photos: raw images from the Mars rovers — Sol Index",
    "Mars photos: every raw image from the rovers, sol by sol",
    "Browse more than {photos_total} million unprocessed photos from Mars taken by Curiosity, Perseverance, Opportunity, Spirit and the Ingenuity helicopter. Pick a Martian day, an Earth date or a camera. Free and unofficial.",
    {
      sitemap: true,
      filters: [],
      links: [
        { href: "/rovers/curiosity", text: "Curiosity photos" },
        { href: "/rovers/perseverance", text: "Perseverance photos" },
        { href: "/rovers/opportunity", text: "Opportunity photos" },
        { href: "/rovers/spirit", text: "Spirit photos" },
        { href: "/rovers/ingenuity", text: "Ingenuity helicopter photos" },
        MARS,
        WEATHER,
      ],
    },
  ),
  "/rovers/{rover}": rover,
  // The variant with `?sol=N`.
  "/rovers/{rover}?sol": {
    ...page(
      "{rover_name} photos, sol {sol} ({earth_date}) — Sol Index",
      "{rover_name} photos, sol {sol}",
      "{photos} raw photos taken by {rover_name} on Martian day {sol}, {earth_date} on Earth.",
      {
        sitemap: false,
        filters: PHOTO_FILTERS,
        links: [{ href: "/rovers/{rover}", text: "Latest {rover_name} photos" }, ...ROVER_LINKS],
      },
    ),
  },
  "/rovers/{rover}/timeline": page(
    "{rover_name} mission timeline — Sol Index",
    "{rover_name} mission timeline",
    "Photos taken by {rover_name} on Mars, counted per sol since landing. Select a sol to browse its photos.",
    { sitemap: ROVERS, filters: ["from_sol", "to_sol"], links: [ROVER, MARS, HOME] },
  ),
  "/rovers/{rover}/map": page(
    "{rover_name} route map on Mars — Sol Index",
    "{rover_name} route map",
    "The path {rover_name} has driven on Mars, with photos taken along the way.",
    {
      sitemap: MAPPED,
      rovers: MAPPED,
      filters: [
        "sol",
        "site",
        "drive",
        "from_sol",
        "to_sol",
        "near",
        "radius_km",
        "camera",
        "sol_min",
        "sol_max",
        "sort",
        "page",
        "per_page",
      ],
      links: SECTION_LINKS,
    },
  ),
  "/rovers/{rover}/flights": page(
    "{rover_name} flights on Mars — Sol Index",
    "{rover_name} flights",
    "The flight log of {rover_name} on Mars: date, sol, distance, altitude, speed and duration of each flight. Data published by NASA/JPL; sols are Perseverance sols.",
    { sitemap: ["ingenuity"], rovers: ["ingenuity"], filters: ["sort"], links: SECTION_LINKS },
  ),
  "/rovers/{rover}/samples": page(
    "{rover_name} rock samples from Mars — Sol Index",
    "{rover_name} rock samples",
    "Rock samples collected by {rover_name}: where and when each was taken, with photos.",
    {
      sitemap: ["perseverance"],
      rovers: ["perseverance"],
      filters: ["status", "type"],
      links: SECTION_LINKS,
    },
  ),
  "/rovers/{rover}/sols/{sol}/conditions": page(
    "{rover_name} weather on Mars, sol {sol} — Sol Index",
    "{rover_name} · sol {sol}",
    "Conditions on Mars on {rover_name} sol {sol}. Weather measurements come from Curiosity and Perseverance only.",
    {
      sitemap: false,
      rovers: WEATHER_DATA,
      filters: [],
      links: [{ href: "/rovers/{rover}?sol={sol}", text: "Photos of sol {sol}" }, WEATHER, HOME],
    },
  ),
  "/photos/{photo_id}": {
    lang: "en",
    index: true,
    sitemap: false,
    filters: [],
    title: "{rover_name}, {camera_name}, sol {sol} — photo {photo_id} — Sol Index",
    description:
      "Mars photo taken by {rover_name} with {camera_name} on sol {sol}, {earth_date}. Credit: {credit}.",
    h1: "{photo_title}",
    lead: [
      "Mars photo taken by {rover_name} with {camera_name} on sol {sol}, {earth_date}. Credit: {credit}.",
    ],
    links: [{ href: "/rovers/{rover}?sol={sol}", text: "All photos of sol {sol}" }, ROVER, HOME],
  },
  "/data": page(
    "Data — Sol Index",
    "Data",
    "Datasets that the rovers measure besides taking photos. Each one has its own page with a chart, the numbers and a description of the source.",
    {
      sitemap: true,
      filters: [],
      links: [
        { href: "/data/samples", text: "Rock samples" },
        { href: "/data/radiation", text: "Radiation" },
        WEATHER,
        HOME,
      ],
    },
  ),
  // The template stands for the three keys below it, which are looked up first.
  "/data/{data_set}": dataSet(
    "Data from Mars — Sol Index",
    "Data",
    "Datasets measured by the rovers on Mars.",
    false,
  ),
  "/data/samples": dataSet(
    "Rock samples from Mars — Sol Index",
    "Rock samples",
    "Sample tubes sealed by Perseverance for a possible return to Earth: where each came from, whether it is still on the rover or already left in the depot.",
  ),
  "/data/radiation": dataSet(
    "Radiation on Mars — Sol Index",
    "Radiation",
    "How much radiation reaches the surface of Mars: the daily absorbed dose rate measured by the RAD instrument on Curiosity.",
  ),
  "/data/weather": dataSet(
    "Mars weather by sol — Sol Index",
    "Weather",
    "Daily temperature, pressure and humidity on Mars measured by Curiosity and Perseverance.",
  ),
  "/search": page(
    "Search photos — Sol Index",
    "Search photos",
    "Find photos from several rovers at once: by sol or date, camera, time of day on Mars and frame size. For one rover and one sol, the rover photo browser is quicker.",
    {
      sitemap: true,
      filters: [
        "rovers",
        "camera",
        "sol",
        "sol_min",
        "sol_max",
        "earth_date",
        "date_min",
        "date_max",
        "sample_type",
        "sort",
        "golden_hour",
        "local_time_min",
        "local_time_max",
        "min_width",
        "min_height",
        "page",
        "per_page",
      ],
      links: [HOME, MARS, STATS],
    },
  ),
  "/mars": page(
    "Map of Mars with rover landing sites — Sol Index",
    "Whole Mars",
    "A map of the whole planet with the landing sites of the rovers.",
    {
      sitemap: true,
      filters: ["lat", "lon", "z"],
      links: [
        { href: "/rovers/curiosity/map", text: "Curiosity route map" },
        { href: "/rovers/perseverance/map", text: "Perseverance route map" },
        HOME,
      ],
    },
  ),
  "/stats": page(
    "Stats — Sol Index",
    "Stats",
    "How many photos each rover has sent, by month, year or camera. Counts come from the same sync summaries as the Timeline, so they are instant.",
    {
      sitemap: true,
      filters: [
        "rovers",
        "camera",
        "sol_min",
        "sol_max",
        "date_min",
        "date_max",
        "sample_type",
        "group_by",
        "view",
        "page",
      ],
      links: [HOME, SEARCH, MARS],
    },
  ),
  "/status": service("Status — Sol Index", "Status"),
  "/keys": service("Get an API key — Sol Index", "Get an API key"),
  "/keys/confirm": service("Show my key — Sol Index", "Your API key"),
  "/keys/manage": service("My keys — Sol Index", "My keys"),
  "/keys/delete": service("Delete my data — Sol Index", "Delete my data"),
};

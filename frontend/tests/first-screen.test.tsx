// Package 5 of the frontend review (docs/proposals/frontend-first-screen.md): the main object of a screen is in the
// first screen. Component part: what jsdom can tell without layout (state, order in the document, focus, scroll
// calls, keys). The geometry (px limits at 1280x800 and 375x812) is in e2e/first-screen.spec.ts.
// Written against the specification, not against the implementation. Tests are named `first-screen AC-N`.
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import type { Waypoint } from "../src/api/types";
import {
  apiError,
  curiosity,
  detail,
  ingenuity,
  mockApi,
  page,
  perseverance,
  photo,
  spirit,
} from "./helpers";

// jsdom must not load the real web component; the page imports it lazily on demand.
vi.mock("@google/model-viewer", () => ({}));

const PHOTOS = "/api/v2/photos";
const STATS = "/api/v2/photos/stats";

type Handler = Parameters<typeof mockApi>[0][string];
type Mock = ReturnType<typeof mockApi>;

const cam = (code: string) => ({ code, name: code.replaceAll("_", " "), total_photos: 100 });
const CURIOSITY_CAMS = ["CHEMCAM_RMI", "MAHLI", "MAST_LEFT", "NAVCAM_LEFT"].map(cam);
const PERSEVERANCE_CAMS = ["NAVCAM_LEFT", "SKYCAM", "SUPERCAM_RMI"].map(cam);

/** jsdom has no layout and no `matchMedia`; the pages treat that as a wide screen. These two make the width explicit. */
function screenWidth(wide: boolean) {
  vi.stubGlobal(
    "matchMedia",
    (query: string) =>
      ({
        matches: /min-width/.test(query) ? wide : false,
        media: query,
        addEventListener: () => {},
        removeEventListener: () => {},
        addListener: () => {},
        removeListener: () => {},
        onchange: null,
        dispatchEvent: () => false,
      }) as unknown as MediaQueryList,
  );
  window.matchMedia = globalThis.matchMedia;
}
const narrowScreen = () => screenWidth(false);
const wideScreen = () => screenWidth(true);

/** Every element that `scrollIntoView` was called on so far. */
const scrolledTo = () => vi.mocked(Element.prototype.scrollIntoView).mock.contexts as Element[];

/** True when the element sits in a folded part of a form (the `hidden` attribute or `data-collapsed="true"`). */
const isFolded = (el: Element) => el.closest('[hidden], [data-collapsed="true"]') !== null;

const calls = (m: Mock, path: string) => m.calls.filter((c) => c.pathname === path);

function open(path: string) {
  window.history.replaceState(null, "", path);
  return render(<App />);
}

// ---------------------------------------------------------------------------------------------- Search and Stats

function searchApp(photosHandler: Handler = page([photo(10), photo(9)], 2), start = "/search") {
  const m = mockApi({
    "/api/v2/rovers": { items: [perseverance, curiosity, spirit, ingenuity] },
    "/api/v2/rovers/perseverance/cameras": { items: PERSEVERANCE_CAMS },
    "/api/v2/rovers/curiosity/cameras": { items: CURIOSITY_CAMS },
    "/api/v2/rovers/spirit/cameras": { items: [cam("NAVCAM"), cam("PANCAM")] },
    "/api/v2/rovers/ingenuity/cameras": { items: [cam("HELI_NAV")] },
    [PHOTOS]: photosHandler,
  });
  const view = open(start);
  return { m, ...view };
}

const statsBody = {
  group_by: "rover",
  total_photos: 1764048,
  sols_with_photos: 20,
  first_date: "2012-08-06",
  last_date: "2026-11-06",
  groups: [
    {
      rover: "perseverance",
      camera: null,
      period: null,
      total_photos: 579518,
      sols_with_photos: 10,
      first_sol: 1,
      last_sol: 2031,
      first_date: "2021-02-19",
      last_date: "2026-11-06",
    },
    {
      rover: "curiosity",
      camera: null,
      period: null,
      total_photos: 1184530,
      sols_with_photos: 10,
      first_sol: 1,
      last_sol: 5066,
      first_date: "2012-08-06",
      last_date: "2026-11-07",
    },
  ],
};

function statsApp(start = "/stats") {
  const m = mockApi({
    "/api/v2/rovers": { items: [perseverance, curiosity, spirit, ingenuity] },
    "/api/v2/rovers/perseverance/cameras": { items: PERSEVERANCE_CAMS },
    "/api/v2/rovers/curiosity/cameras": { items: CURIOSITY_CAMS },
    "/api/v2/rovers/spirit/cameras": { items: [cam("NAVCAM")] },
    "/api/v2/rovers/ingenuity/cameras": { items: [cam("HELI_NAV")] },
    [STATS]: statsBody,
  });
  open(start);
  return m;
}

/** The button that folds and unfolds the camera list (its panel is `<prefix>-cameras`). */
const pickerButton = (prefix: "search" | "stats") =>
  document.querySelector<HTMLButtonElement>(`button[aria-controls="${prefix}-cameras"]`)!;
const cameraRequests = (m: Mock) => m.calls.filter((c) => /\/cameras$/.test(c.pathname));
const typeInto = (label: string, value: string) =>
  fireEvent.input(screen.getByLabelText(label), { target: { value } });

describe("first-screen AC-1 the camera list is folded", () => {
  it("first-screen AC-1 /search: the picker button is folded, says 'All cameras', no camera chip is offered", async () => {
    const { m } = searchApp();
    await screen.findByTestId("search-form");
    const toggle = pickerButton("search");
    expect(toggle, "a button controls the camera list").toBeTruthy();
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(document.body.textContent).toMatch(/All cameras/);
    for (const code of ["NAVCAM_LEFT", "CHEMCAM_RMI", "SKYCAM"]) {
      expect(screen.queryByRole("button", { name: new RegExp(`^${code}\\b`) })).toBeNull();
    }
    // the lists are fetched only when the picker is opened
    await screen.findAllByText(/NASA\/JPL-Caltech/);
    expect(cameraRequests(m)).toHaveLength(0);
  });

  it("first-screen AC-1 /search: the button opens the list and the lists are loaded then", async () => {
    const { m } = searchApp(page([photo(1)], 1), "/search?rovers=curiosity");
    await screen.findByTestId("search-form");
    fireEvent.click(pickerButton("search"));
    expect(pickerButton("search").getAttribute("aria-expanded")).toBe("true");
    expect(await screen.findByRole("button", { name: /^MAST_LEFT\b/ })).toBeTruthy();
    expect(calls(m, "/api/v2/rovers/curiosity/cameras").length).toBeGreaterThan(0);
    fireEvent.click(pickerButton("search"));
    expect(pickerButton("search").getAttribute("aria-expanded")).toBe("false");
  });

  it("first-screen AC-1 /search: cameras from the address are counted on the button and survive a submit", async () => {
    const { m } = searchApp(
      page([photo(1)], 1),
      "/search?rovers=curiosity&camera=MAST_LEFT,MAHLI&sol=1000",
    );
    await screen.findByTestId("search-form");
    const toggle = pickerButton("search");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(toggle.textContent).toMatch(/\b2\b/);
    expect(toggle.textContent).not.toMatch(/All cameras/);
    await waitFor(() => expect(calls(m, PHOTOS).length).toBeGreaterThan(0));
    expect(calls(m, PHOTOS).at(-1)!.searchParams.get("camera")).toBe("MAST_LEFT,MAHLI");
    const before = calls(m, PHOTOS).length;
    typeInto("From sol", "1001");
    typeInto("To sol", "1001");
    fireEvent.click(screen.getByTestId("search-submit"));
    await waitFor(() => expect(calls(m, PHOTOS).length).toBe(before + 1));
    const q = calls(m, PHOTOS).at(-1)!.searchParams;
    expect(q.get("camera")).toBe("MAST_LEFT,MAHLI");
    expect(decodeURIComponent(window.location.search)).toContain("camera=MAST_LEFT,MAHLI");
    expect(pickerButton("search").textContent).toMatch(/\b2\b/);
  });

  it("first-screen AC-1 /stats: the picker button is folded and no camera list is requested", async () => {
    const m = statsApp();
    await screen.findByTestId("stats-summary");
    const toggle = pickerButton("stats");
    expect(toggle, "a button controls the camera list").toBeTruthy();
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(document.body.textContent).toMatch(/All cameras/);
    expect(screen.queryByRole("button", { name: /^NAVCAM_LEFT\b/ })).toBeNull();
    expect(cameraRequests(m)).toHaveLength(0);
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(
      (await screen.findAllByRole("button", { name: /^NAVCAM_LEFT\b/ })).length,
    ).toBeGreaterThan(0);
  });

  it("first-screen AC-1 /stats: cameras from the address are counted on the button and survive a submit", async () => {
    const m = statsApp("/stats?rovers=curiosity&camera=MAST_LEFT,MAHLI");
    await screen.findByTestId("stats-summary");
    const toggle = pickerButton("stats");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(toggle.textContent).toMatch(/\b2\b/);
    const before = calls(m, STATS).length;
    fireEvent.click(screen.getByTestId("stats-submit"));
    // an unchanged form retries both requests (summary and tab): wait for the new ones, not for the first visit
    await waitFor(() => expect(calls(m, STATS).length).toBeGreaterThan(before));
    const fresh = calls(m, STATS).slice(before);
    for (const c of fresh) expect(c.searchParams.get("camera")).toBe("MAST_LEFT,MAHLI");
    expect(decodeURIComponent(window.location.search)).toContain("camera=MAST_LEFT,MAHLI");
  });
});

describe("first-screen AC-2 Search scrolls to the results after a submit", () => {
  const resultsHeading = () => screen.getByRole("heading", { level: 2, name: "Results" });

  it("first-screen AC-2 a submit by the button scrolls the results into view and focuses their heading", async () => {
    searchApp();
    await screen.findAllByText(/NASA\/JPL-Caltech/);
    const results = screen.getByTestId("search-results");
    // the first visit by address did not scroll and did not move the focus
    expect(scrolledTo()).not.toContain(results);
    expect(document.activeElement).not.toBe(resultsHeading());
    typeInto("From sol", "10");
    typeInto("To sol", "10");
    fireEvent.click(screen.getByTestId("search-submit"));
    await waitFor(() => expect(document.activeElement).toBe(resultsHeading()));
    expect(scrolledTo()).toContain(results);
  });

  it("first-screen AC-2 a submit by Enter (the form's submit event) does the same", async () => {
    searchApp();
    await screen.findAllByText(/NASA\/JPL-Caltech/);
    typeInto("From sol", "11");
    typeInto("To sol", "11");
    fireEvent.submit(screen.getByTestId("search-form"));
    await waitFor(() => expect(document.activeElement).toBe(resultsHeading()));
    expect(scrolledTo()).toContain(screen.getByTestId("search-results"));
  });

  it("first-screen AC-2 a submit of an unchanged form (the same address) scrolls and focuses as well", async () => {
    searchApp();
    await screen.findAllByText(/NASA\/JPL-Caltech/);
    fireEvent.click(screen.getByTestId("search-submit"));
    await waitFor(() => expect(document.activeElement).toBe(resultsHeading()));
    expect(scrolledTo()).toContain(screen.getByTestId("search-results"));
  });

  it("first-screen AC-2 on a phone the same happens (the form folds, the results are focused)", async () => {
    narrowScreen();
    searchApp();
    await screen.findAllByText(/NASA\/JPL-Caltech/);
    typeInto("From sol", "12");
    typeInto("To sol", "12");
    fireEvent.click(screen.getByTestId("search-submit"));
    await waitFor(() => expect(document.activeElement).toBe(resultsHeading()));
    expect(scrolledTo()).toContain(screen.getByTestId("search-results"));
  });

  it("first-screen AC-2 the pager scrolls as before but does not put the focus on the heading", async () => {
    searchApp(page([photo(1)], 100, 1, 24));
    const nav = await screen.findByRole("navigation", { name: "Pagination" });
    expect(scrolledTo()).not.toContain(screen.getByTestId("search-results"));
    fireEvent.click(within(nav).getByRole("link", { name: "Page 2" }));
    await waitFor(() => expect(window.location.search).toContain("page=2"));
    await waitFor(() => expect(scrolledTo()).toContain(screen.getByTestId("search-results")));
    await screen.findAllByText(/NASA\/JPL-Caltech/);
    expect(document.activeElement).not.toBe(resultsHeading());
  });

  it("first-screen AC-2 an answer with an error leaves the focus off the results heading and does not scroll to it", async () => {
    let n = 0;
    searchApp(() =>
      ++n === 1
        ? page([photo(1)], 1)
        : apiError(422, "validation_error", "Invalid query parameters", [
            { field: "sol_min", message: "bad" },
          ]),
    );
    await screen.findAllByText(/NASA\/JPL-Caltech/);
    typeInto("From sol", "13");
    typeInto("To sol", "13");
    fireEvent.click(screen.getByTestId("search-submit"));
    await screen.findByRole("alert");
    expect(document.activeElement).not.toBe(resultsHeading());
    expect(scrolledTo()).not.toContain(screen.getByTestId("search-results"));
  });

  it("first-screen AC-2 a field error found before the request keeps the focus at the field", async () => {
    searchApp();
    await screen.findAllByText(/NASA\/JPL-Caltech/);
    fireEvent.click(screen.getByLabelText("Custom window"));
    typeInto("From (local)", "06:00");
    typeInto("Until (local)", "06:00");
    fireEvent.click(screen.getByTestId("search-submit"));
    await screen.findByRole("alert");
    await waitFor(() =>
      expect(["search-time-min", "search-time-max"]).toContain(document.activeElement?.id),
    );
    expect(scrolledTo()).not.toContain(screen.getByTestId("search-results"));
  });
});

// ---------------------------------------------------------------------------------------------- Photos

function photosApp(start: string, total = 60) {
  const m = mockApi({
    "/api/v2/rovers": { items: [perseverance, curiosity] },
    "/api/v2/rovers/curiosity/cameras": { items: CURIOSITY_CAMS },
    "/api/v2/rovers/curiosity/photos": (url: URL) => {
      const per = Number(url.searchParams.get("per_page") ?? 24);
      return page(
        Array.from({ length: Math.min(per, total) }, (_, i) =>
          photo(100 + i, { rover: "curiosity", sol: 344 }),
        ),
        total,
        Number(url.searchParams.get("page") ?? 1),
        per,
      );
    },
  });
  open(start);
  return m;
}

const filtersBar = () =>
  document.querySelector<HTMLElement>('.filters-bar[data-testid="photos-filters-summary"]')!;
const filtersToggle = () => filtersBar().querySelector<HTMLButtonElement>(".filters-toggle")!;
const fullFormMarker = () => screen.getByRole("button", { name: "Latest sol", hidden: true });

describe("first-screen AC-3 Photos filters on a phone", () => {
  it("first-screen AC-3 375 px: the form is a one-line summary, the toggle is folded", async () => {
    narrowScreen();
    photosApp("/rovers/curiosity?sol=344");
    await screen.findAllByRole("img");
    expect(filtersBar(), "the summary bar").toBeTruthy();
    const toggle = filtersToggle();
    expect(toggle.textContent).toMatch(/Filters/);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(filtersBar().textContent).toContain("Sol 344 · All cameras");
    expect(isFolded(fullFormMarker()), "the full form is folded").toBe(true);
  });

  it("first-screen AC-3 the toggle counts the filters that are set", async () => {
    narrowScreen();
    photosApp("/rovers/curiosity?sol=344&camera=NAVCAM_LEFT&sample_type=full");
    await screen.findAllByRole("img");
    // "Filters2 active": the count follows the word without a space in the text content
    expect(filtersToggle().textContent).toMatch(/2/);
    expect(filtersBar().textContent).toContain("NAVCAM_LEFT");
    expect(filtersBar().textContent).toMatch(/Sol 344/);
  });

  it("first-screen AC-3 the toggle unfolds and folds the full form", async () => {
    narrowScreen();
    photosApp("/rovers/curiosity?sol=344");
    await screen.findAllByRole("img");
    fireEvent.click(filtersToggle());
    expect(filtersToggle().getAttribute("aria-expanded")).toBe("true");
    expect(isFolded(fullFormMarker())).toBe(false);
    expect(screen.getByLabelText("Earth date (UTC)")).toBeTruthy();
    fireEvent.click(filtersToggle());
    expect(filtersToggle().getAttribute("aria-expanded")).toBe("false");
    expect(isFolded(fullFormMarker())).toBe(true);
  });

  it("first-screen AC-3 the sol arrows stay outside the folded part and keep the camera and per_page", async () => {
    narrowScreen();
    photosApp("/rovers/curiosity?sol=344&camera=NAVCAM_LEFT&per_page=48");
    await screen.findAllByRole("img");
    expect(filtersToggle().getAttribute("aria-expanded")).toBe("false");
    const prev = screen.getByRole("link", { name: "Previous sol" });
    const next = screen.getByRole("link", { name: "Next sol" });
    expect(isFolded(prev)).toBe(false);
    expect(isFolded(next)).toBe(false);
    fireEvent.click(next);
    await waitFor(() => expect(window.location.search).toContain("sol=345"));
    for (const part of ["camera=NAVCAM_LEFT", "per_page=48"]) {
      expect(window.location.search).toContain(part);
    }
    fireEvent.click(screen.getByRole("link", { name: "Previous sol" }));
    await waitFor(() => expect(window.location.search).toContain("sol=344"));
    expect(window.location.search).toContain("camera=NAVCAM_LEFT");
    expect(window.location.search).toContain("per_page=48");
  });

  it("first-screen AC-3 760 px and wider: the form is unfolded as before", async () => {
    wideScreen();
    photosApp("/rovers/curiosity?sol=344");
    await screen.findAllByRole("img");
    expect(isFolded(fullFormMarker())).toBe(false);
    const toggle = document.querySelector<HTMLElement>(".filters-bar .filters-toggle");
    if (toggle) expect(toggle.getAttribute("aria-expanded")).not.toBe("false");
    expect(screen.getByLabelText("Earth date (UTC)")).toBeTruthy();
  });
});

/** A `matchMedia` whose width can change while the page is open: `resize(false)` is a window narrower than 760 px. */
function resizableScreen(wide: boolean) {
  let matches = wide;
  const listeners = new Set<() => void>();
  vi.stubGlobal(
    "matchMedia",
    (query: string) =>
      ({
        get matches() {
          return /min-width/.test(query) ? matches : false;
        },
        media: query,
        addEventListener: (_: string, fn: () => void) => listeners.add(fn),
        removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
        addListener: () => {},
        removeListener: () => {},
        onchange: null,
        dispatchEvent: () => false,
      }) as unknown as MediaQueryList,
  );
  window.matchMedia = globalThis.matchMedia;
  return {
    resize(next: boolean) {
      act(() => {
        matches = next;
        listeners.forEach((fn) => fn());
      });
    },
  };
}

describe("first-screen AC-9 the focus follows the folding of the Photos filters", () => {
  it("first-screen AC-9 the focus was in the form body (the sol field): the window narrows, the focus is on 'Filters'", async () => {
    const screenSize = resizableScreen(true);
    photosApp("/rovers/curiosity?sol=344");
    await screen.findAllByRole("img");
    const sol = document.getElementById("sol") as HTMLInputElement;
    sol.focus();
    expect(document.activeElement).toBe(sol);
    screenSize.resize(false);
    await waitFor(() => expect(document.activeElement).toBe(filtersToggle()));
    expect(filtersToggle().getAttribute("aria-expanded")).toBe("false");
  });

  it("first-screen AC-9 the focus was outside the form body: it is not moved", async () => {
    const screenSize = resizableScreen(true);
    photosApp("/rovers/curiosity?sol=344");
    await screen.findAllByRole("img");
    const perPage = document.getElementById("per-page") as HTMLSelectElement;
    perPage.focus();
    screenSize.resize(false);
    await waitFor(() => expect(filtersToggle().getAttribute("aria-expanded")).toBe("false"));
    expect(document.activeElement).toBe(perPage);
  });

  it("first-screen AC-9 no focus in the page at all: nothing takes it", async () => {
    const screenSize = resizableScreen(true);
    photosApp("/rovers/curiosity?sol=344");
    await screen.findAllByRole("img");
    (document.activeElement as HTMLElement | null)?.blur();
    screenSize.resize(false);
    await waitFor(() => expect(filtersToggle().getAttribute("aria-expanded")).toBe("false"));
    expect(document.activeElement).not.toBe(filtersToggle());
  });
});

describe("first-screen AC-4 the 3D model is the last block of Photos", () => {
  it("first-screen AC-4 section.rover3d follows the results and the pager; the model is not loaded", async () => {
    const m = photosApp("/rovers/curiosity?sol=344", 60);
    const container = document.body;
    const nav = await screen.findByRole("navigation", { name: "Pagination" });
    const model = container.querySelector("section.rover3d")!;
    expect(model, "the 3D model block").toBeTruthy();
    const results = container.querySelector("#results, section[aria-labelledby='result-title']")!;
    const follows = (a: Node, b: Node) =>
      (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
    expect(follows(results, model), "after the results").toBe(true);
    expect(follows(nav, model), "after the pager").toBe(true);
    expect(follows(filtersOrForm(), model), "after the filter form").toBe(true);
    expect(container.querySelector("model-viewer")).toBeNull();
    expect(m.calls.some((c) => c.pathname.endsWith(".glb"))).toBe(false);
    // the button is still there, and it still loads the viewer
    fireEvent.click(within(model as HTMLElement).getByRole("button", { name: /^Show 3D model/ }));
    await waitFor(() => expect(container.querySelector("model-viewer")).not.toBeNull());
  });
});

function filtersOrForm(): Element {
  return document.querySelector("form[aria-label='Photo filters']")!;
}

// ---------------------------------------------------------------------------------------------- Route map

const wp = (sol: number, site: number, drive: number, lon: number, lat: number): Waypoint => ({
  sol,
  site,
  drive,
  lon,
  lat,
  elev_geoid: -2489.7,
  easting: null,
  northing: null,
  roll: null,
  pitch: null,
  yaw: null,
  tilt: null,
  dist_m: 112.4,
  dist_total_m: 33874.9,
});
const STOPS = [
  wp(10, 1, 0, 77.0, 18.0),
  wp(20, 2, 4, 77.002, 18.001),
  wp(30, 3, 8, 77.003, 18.002),
  wp(40, 4, 12, 77.004, 18.004),
];

function mapApp(rover: "perseverance" | "curiosity" = "perseverance") {
  const line = (a: [number, number], b: [number, number], sol: number) => ({
    type: "Feature" as const,
    geometry: { type: "LineString" as const, coordinates: [a, b] },
    properties: { sol, length_m: 20 },
  });
  const location = (items: Waypoint[]) => ({
    rover,
    available: true,
    updated_at: "2026-10-28T15:05:06Z",
    source_max_sol: 40,
    items,
  });
  const m = mockApi({
    // photos reach sol 50, the positions end at sol 40: the banner with the note is shown
    "/api/v2/rovers": {
      items: [
        { ...perseverance, max_sol: 50 },
        { ...curiosity, max_sol: 50 },
      ],
    },
    [`/api/v2/rovers/${rover}/traverse`]: {
      type: "FeatureCollection",
      rover,
      available: true,
      updated_at: "2026-10-28T15:05:03Z",
      source_max_sol: 40,
      features: [
        line([77.0, 18.0], [77.002, 18.001], 20),
        line([77.002, 18.001], [77.003, 18.002], 30),
        line([77.003, 18.002], [77.004, 18.004], 40),
      ],
    },
    [`/api/v2/rovers/${rover}/location`]: (url: URL) =>
      url.searchParams.get("latest") === "true" ? location([STOPS.at(-1)!]) : location(STOPS),
  });
  open(`/rovers/${rover}/map`);
  return m;
}

const mapCard = () => document.querySelector<HTMLElement>("section.mp-card")!;
const mapCanvas = () => screen.getByRole("group", { name: /Route map\. Use left and right/ });

describe("first-screen AC-5 the route map keeps one latest position, under the map", () => {
  for (const rover of ["perseverance", "curiosity"] as const) {
    it(`first-screen AC-5 ${rover}: the order is heading, map, latest position, banner, summary`, async () => {
      mapApp(rover);
      await screen.findByRole("table");
      const latest = await screen.findByRole("region", { name: "Latest position" });
      expect(latest.matches("section.latest-pos")).toBe(true);
      const heading = screen.getByRole("heading", { level: 1 });
      const canvas = mapCanvas();
      const banner = document.querySelector(".banner")!;
      const summary = screen.getByRole("region", { name: "Route summary" });
      expect(banner, "the note about the end of the position data").toBeTruthy();
      const follows = (a: Node, b: Node) =>
        (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
      expect(follows(heading, canvas)).toBe(true);
      expect(follows(canvas, latest), "the card is under the map").toBe(true);
      expect(follows(latest, banner), "the banner is under the card").toBe(true);
      expect(follows(banner, summary), "the tiles are under the banner").toBe(true);
    });
  }

  it("first-screen AC-5 the latest position is shown once: a card, and no 'Latest stop' tile", async () => {
    mapApp();
    await screen.findByRole("table");
    await screen.findByRole("region", { name: "Latest position" });
    expect(document.querySelectorAll("section.latest-pos")).toHaveLength(1);
    const summary = screen.getByRole("region", { name: "Route summary" });
    expect(summary.textContent).not.toContain("Latest stop");
    expect(summary.querySelectorAll(".tile-stat")).toHaveLength(3);
    expect(summary.textContent).toContain("Stops");
    expect(summary.textContent).toContain("Distance");
    expect(summary.textContent).toContain("Updated");
    expect(screen.getAllByText("Sol 40 · site 4, drive 12")).toHaveLength(1);
  });
});

describe("first-screen AC-6 'Show on map' leads to the map", () => {
  it("first-screen AC-6 selects the latest stop, scrolls the map into view and focuses it", async () => {
    mapApp();
    await screen.findByRole("table");
    const latest = await screen.findByRole("region", { name: "Latest position" });
    expect(scrolledTo()).not.toContain(mapCard());
    fireEvent.click(within(latest).getByRole("button", { name: "Show on map" }));
    const panel = await screen.findByRole("region", { name: "Selected stop" });
    // the last stop (sol 40, site 4, drive 12) is the selected one
    expect(within(panel).getByText("40")).toBeTruthy();
    expect(panel.textContent).toContain("12");
    // map-polish decision 1: the card (toolbar first) is scrolled to, the focus goes to the canvas
    expect(scrolledTo()).toContain(mapCard());
    expect(mapCanvas().getAttribute("tabindex")).toBe("0");
    expect(document.activeElement).toBe(mapCanvas());
  });
});

// ---------------------------------------------------------------------------------------------- Photo keys

function photoApp(
  inSol: { position: number; total: number; newer_id: number | null; older_id: number | null } = {
    position: 17,
    total: 52,
    newer_id: 3,
    older_id: 1,
  },
) {
  mockApi({
    "/api/v2/rovers": { items: [perseverance] },
    "/api/v2/photos/2": detail(2, { in_sol: inSol }),
    "/api/v2/photos/1": detail(1, { in_sol: { ...inSol, position: 18, newer_id: 2 } }),
    "/api/v2/photos/3": detail(3, { in_sol: { ...inSol, position: 16, older_id: 2 } }),
    "/api/v2/rovers/perseverance/photos": page([], 0),
  });
  const from = "/rovers/perseverance?sol=2031&camera=supercam_rmi&sample_type=full&page=3";
  return open("/photos/2?from=" + encodeURIComponent(from));
}

const where = () => window.location.pathname + window.location.search;
const key = (target: Element | Document, k: string, init: KeyboardEventInit = {}) =>
  fireEvent.keyDown(target, { key: k, bubbles: true, ...init });

describe("first-screen AC-8 the arrow keys step through the photos of a sol", () => {
  it("first-screen AC-8 ArrowRight opens the Older photo, as the link does (same `from`)", async () => {
    photoApp();
    const older = await screen.findByRole("link", { name: /Older/ });
    expect(older.getAttribute("rel")).toBe("next");
    const href = older.getAttribute("href")!;
    expect(href).toContain("/photos/1?from=");
    key(document.body, "ArrowRight");
    await waitFor(() => expect(window.location.pathname).toBe("/photos/1"));
    expect(where()).toBe(href);
  });

  it("first-screen AC-8 ArrowLeft opens the Newer photo, as the link does (same `from`)", async () => {
    photoApp();
    const newer = await screen.findByRole("link", { name: /Newer/ });
    expect(newer.getAttribute("rel")).toBe("prev");
    const href = newer.getAttribute("href")!;
    key(document.body, "ArrowLeft");
    await waitFor(() => expect(window.location.pathname).toBe("/photos/3"));
    expect(where()).toBe(href);
  });

  it("first-screen AC-8 at the edge of the sol the key does nothing", async () => {
    photoApp({ position: 1, total: 52, newer_id: null, older_id: 1 });
    await screen.findByRole("link", { name: /Older/ });
    const start = where();
    key(document.body, "ArrowLeft");
    await Promise.resolve();
    expect(where()).toBe(start);
    expect(screen.queryByRole("link", { name: /Newer/ })).toBeNull();
  });

  it("first-screen AC-8 the key does nothing when the focus is in a field", async () => {
    photoApp();
    await screen.findByRole("link", { name: /Older/ });
    const start = where();
    const field = (tag: string) => {
      const el = document.createElement(tag);
      document.body.appendChild(el);
      el.focus();
      return el;
    };
    for (const tag of ["input", "textarea", "select"]) {
      const el = field(tag);
      key(el, "ArrowRight");
      key(el, "ArrowLeft");
      el.remove();
    }
    await Promise.resolve();
    expect(where()).toBe(start);
  });

  it("first-screen AC-8 on the size radio the arrows are the radio's, not the photo's", async () => {
    photoApp();
    await screen.findByRole("link", { name: /Older/ });
    const start = where();
    const radio = screen.getByLabelText("Large") as HTMLInputElement;
    radio.focus();
    expect(radio.type).toBe("radio");
    key(radio, "ArrowRight");
    key(radio, "ArrowLeft");
    await Promise.resolve();
    expect(where()).toBe(start);
  });

  it("first-screen AC-8 Ctrl, Alt, Meta and Shift with an arrow are left to the browser", async () => {
    photoApp();
    await screen.findByRole("link", { name: /Older/ });
    const start = where();
    for (const mod of ["ctrlKey", "altKey", "metaKey", "shiftKey"] as const) {
      key(document.body, "ArrowRight", { [mod]: true });
      key(document.body, "ArrowLeft", { [mod]: true });
    }
    await Promise.resolve();
    expect(where()).toBe(start);
  });

  it("first-screen AC-8 other keys do nothing, and after leaving the page the arrows do nothing", async () => {
    const view = photoApp();
    await screen.findByRole("link", { name: /Older/ });
    const start = where();
    key(document.body, "ArrowUp");
    key(document.body, "a");
    await Promise.resolve();
    expect(where()).toBe(start);
    view.unmount();
    key(document.body, "ArrowRight");
    key(document.body, "ArrowLeft");
    await Promise.resolve();
    expect(where()).toBe(start);
  });
});

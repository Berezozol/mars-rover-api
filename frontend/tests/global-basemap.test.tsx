import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import type { Traverse, Waypoint } from "../src/api/types";
import { curiosity, mockApi, page, perseverance, photo, spirit } from "./helpers";
import { CREDIT_BODY, makeManifest, type RoverId } from "./fixtures/basemap/manifest";
import {
  CTX_CREDIT,
  THEMIS_CREDIT,
  SITES,
  bandHeight,
  globalLevel,
  globalTileUrls,
  makeGlobalManifest,
  rowsAround,
  tileWidth,
  type GlobalManifestJson,
  type Rows,
} from "./fixtures/basemap/global";

// docs/proposals/global-basemap-a.md, AC-20..AC-25 (component layer): the layer `mars` under the rover layer on the
// route map and in "Photos near a point". Written from the specification. The tiles are found by their URL
// (`/tiles/v1/mars/...` against `/tiles/v1/{rover}/...`), not by class names: the implementation may group them as it likes.
// jsdom has no layout: the map is 600 x 440 (the fallback of both maps), devicePixelRatio is 1.
// Owner decision: no "whole Mars" screen; the layer lives only under the two maps.

const KEY = "solindex.map.basemap";

const wp = (sol: number, lon: number, lat: number): Waypoint => ({
  sol,
  site: sol / 10,
  drive: 0,
  lon,
  lat,
  elev_geoid: -2489.7,
  easting: null,
  northing: null,
  roll: null,
  pitch: null,
  yaw: null,
  tilt: null,
  dist_m: 100,
  dist_total_m: 1000,
});

const STOPS: Record<RoverId, Waypoint[]> = {
  curiosity: [
    wp(10, 137.291, -4.541),
    wp(20, 137.293, -4.543),
    wp(30, 137.295, -4.545),
    wp(40, 137.297, -4.547),
  ],
  perseverance: [
    wp(10, 77.231, 18.5985),
    wp(20, 77.233, 18.5965),
    wp(30, 77.235, 18.5955),
    wp(40, 77.237, 18.5945),
  ],
};

const traverseOf = (rover: RoverId): Traverse => {
  const s = STOPS[rover];
  return {
    type: "FeatureCollection",
    rover,
    available: true,
    updated_at: "2026-10-28T15:05:03Z",
    source_max_sol: 40,
    features: s.slice(1).map((b, i) => ({
      type: "Feature" as const,
      geometry: {
        type: "LineString" as const,
        coordinates: [
          [s[i]!.lon, s[i]!.lat],
          [b.lon, b.lat],
        ],
      },
      properties: { sol: b.sol, length_m: 20 },
    })),
  };
};

const locationOf = (rover: RoverId, latest = false) => ({
  rover,
  available: true,
  updated_at: "2026-10-28T15:05:06Z",
  source_max_sol: 40,
  items: latest ? [] : STOPS[rover],
});

type Handler = Parameters<typeof mockApi>[0][string];
const notFound: Handler = () => new Response("Not found", { status: 404 });

interface Opts {
  mars?: Handler;
  rover?: Handler | null;
}

function open(rover: RoverId, path: string, { mars, rover: own }: Opts = {}) {
  const m = mockApi({
    "/api/v2/rovers": { items: [perseverance, curiosity, spirit] },
    [`/api/v2/rovers/${rover}/traverse`]: traverseOf(rover),
    [`/api/v2/rovers/${rover}/location`]: (url: URL) =>
      locationOf(rover, url.searchParams.get("latest") === "true"),
    "/api/v2/photos": page([photo(7)], 1),
    [`/tiles/${rover}.json`]: own === undefined ? makeManifest(rover) : (own ?? notFound),
    "/tiles/mars.json": mars === undefined ? makeGlobalManifest() : mars,
  });
  window.history.replaceState(null, "", path);
  render(<App />);
  return m;
}

const openRoute = (rover: RoverId, o?: Opts) => open(rover, `/rovers/${rover}/map`, o);
const nearQ = (lat: number, lon: number, radius = 0.2) => `?near=${lat},${lon}&radius_km=${radius}`;
const openNear = (rover: RoverId, query: string, o?: Opts) =>
  open(rover, `/rovers/${rover}/map${query}`, o);
/** The query of a point on the first stop (inside the HiRISE tiles of the fixture). */
const insideQ = (rover: RoverId) => nearQ(STOPS[rover][0]!.lat, STOPS[rover][0]!.lon);

const hrefOf = (el: Element) => el.getAttribute("href") ?? el.getAttribute("xlink:href") ?? "";
const allImages = () => [...document.querySelectorAll("svg image")];
const marsImages = () => allImages().filter((e) => hrefOf(e).includes("/tiles/v1/mars/"));
const roverImages = (rover: RoverId) =>
  allImages().filter((e) => hrefOf(e).includes(`/tiles/v1/${rover}/`));
const tileImages = () => allImages().filter((e) => hrefOf(e).startsWith("/tiles/"));
const waitMars = () => waitFor(() => expect(marsImages().length).toBeGreaterThan(0));
const waitRover = (rover: RoverId) =>
  waitFor(() => expect(roverImages(rover).length).toBeGreaterThan(0));
const toggle = () => screen.getByRole("checkbox", { name: /basemap/i }) as HTMLInputElement;
const credit = () => screen.queryByTestId("basemap-credit");
const label = () => screen.getByTestId("basemap-credit").firstElementChild;
const lines = () =>
  screen.getAllByTestId("basemap-credit-line").map((e) => (e.textContent ?? "").trim());
const settle = async () => {
  await act(async () => {});
  await act(async () => {});
};
const follows = (a: Element, b: Element) =>
  !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
const lastOf = (els: Element[]) => els[els.length - 1]!;
const mapReady = async () => {
  await waitFor(() => expect(document.querySelector("svg.near-svg, svg[role=img]")).not.toBeNull());
};

beforeEach(() => localStorage.clear());

describe("AC-20 the route map: the layer mars under the layer of the rover", () => {
  for (const rover of ["curiosity", "perseverance"] as const) {
    it(`AC-20 ${rover}: mars tiles are drawn, all of them before (under) the HiRISE tiles of the rover`, async () => {
      openRoute(rover);
      await screen.findByRole("table");
      await waitMars();
      await waitRover(rover);
      const urls = new Set(globalTileUrls());
      for (const t of marsImages()) expect(urls.has(hrefOf(t)), hrefOf(t)).toBe(true);
      // the chosen level is one of the two of the small set (96 or 48 m)
      for (const t of marsImages()) expect(hrefOf(t)).toMatch(/\/tiles\/v1\/mars\/[67]\//);
      // under: the last mars tile precedes the first HiRISE tile in the document
      expect(follows(lastOf(marsImages()), roverImages(rover)[0]!)).toBe(true);
      // and both lie under the grid and the route, like the layer of the rover alone
      const route = document.querySelector("svg path.route-base");
      expect(route).not.toBeNull();
      expect(follows(lastOf(marsImages()), route!)).toBe(true);
    });

    it(`AC-20 ${rover}: the mars layer is decoration (hidden from assistive technology) and costs no tab stop`, async () => {
      openRoute(rover);
      await screen.findByRole("table");
      await waitMars();
      for (const t of marsImages()) {
        expect(t.closest("[aria-hidden=true]"), hrefOf(t)).not.toBeNull();
        expect(t.getAttribute("tabindex")).toBeNull();
      }
    });
  }

  it("AC-20 the rover layer alone looks as before: its tiles are drawn once, none is duplicated by the new layer", async () => {
    openRoute("curiosity");
    await screen.findByRole("table");
    await waitMars();
    await waitRover("curiosity");
    const hrefs = allImages().map(hrefOf);
    expect(new Set(hrefs).size).toBe(hrefs.length);
  });
});

describe('AC-21 "Photos near a point": inside and outside the HiRISE corridor', () => {
  it("AC-21 a point outside the corridor (Curiosity): mars tiles are drawn, no HiRISE tile, the route is still there", async () => {
    openNear("curiosity", nearQ(-4.6, 137.4, 0.5));
    await screen.findByTestId("near-mode");
    await waitMars();
    await settle();
    expect(roverImages("curiosity")).toHaveLength(0);
    expect(document.querySelector("[data-testid=near-mode] svg path.route-base")).not.toBeNull();
    const urls = new Set(globalTileUrls());
    for (const t of marsImages()) expect(urls.has(hrefOf(t)), hrefOf(t)).toBe(true);
  });

  for (const rover of ["curiosity", "perseverance"] as const) {
    it(`AC-21 ${rover}: a point inside the corridor shows HiRISE on top of mars`, async () => {
      openNear(rover, insideQ(rover));
      await screen.findByTestId("near-mode");
      await waitMars();
      await waitRover(rover);
      expect(follows(lastOf(marsImages()), roverImages(rover)[0]!)).toBe(true);
    });
  }

  it("AC-21 the near mode without a point still shows mars under the rover tiles", async () => {
    openNear("curiosity", "?near=");
    await screen.findByTestId("near-mode");
    await waitMars();
    await waitRover("curiosity");
    expect(follows(lastOf(marsImages()), roverImages("curiosity")[0]!)).toBe(true);
  });
});

describe("AC-22 no usable /tiles/mars.json: the maps are as before", () => {
  const cases: [string, Handler][] = [
    ["404", notFound],
    ["500", () => new Response("boom", { status: 500 })],
    ["a body that is not JSON", () => new Response("<html>", { status: 200 })],
    ["a network error", () => Promise.reject(new TypeError("Failed to fetch")) as never],
    ["JSON that is not a description", () => ({ hello: "world" })],
    ["the old format (format 1)", () => ({ ...makeGlobalManifest(), format: 1 })],
    ["another layer", () => ({ ...makeGlobalManifest(), layer: "curiosity" })],
    ["a null body", () => new Response("null", { status: 200 })],
  ];

  for (const [name, mars] of cases) {
    it(`AC-22 route map, ${name}: only the rover layer, the switch and the rover credit, no alert, nothing in the console`, async () => {
      const err = vi.spyOn(console, "error").mockImplementation(() => {});
      const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
      openRoute("curiosity", { mars });
      await screen.findByRole("table");
      await waitRover("curiosity");
      await settle();
      expect(marsImages()).toHaveLength(0);
      expect(toggle().checked).toBe(true);
      expect(lines()).toEqual([CREDIT_BODY]);
      expect(credit()?.textContent).not.toContain(CTX_CREDIT);
      expect(screen.queryByRole("alert")).toBeNull();
      expect(err).not.toHaveBeenCalled();
      expect(warn).not.toHaveBeenCalled();
    });
  }

  it("AC-22 near mode, 404: only the rover layer, no alert, nothing in the console", async () => {
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    openNear("curiosity", insideQ("curiosity"), { mars: notFound });
    await screen.findByTestId("near-mode");
    await waitRover("curiosity");
    await settle();
    expect(marsImages()).toHaveLength(0);
    expect(document.querySelector("[data-testid=near-mode] [role=alert]")).toBeNull();
    expect(err).not.toHaveBeenCalled();
  });

  it("AC-22 no description of either layer: a plain map, no switch, no credit (as before the stage)", async () => {
    openRoute("curiosity", { mars: notFound, rover: null });
    await screen.findByRole("table");
    await settle();
    expect(tileImages()).toHaveLength(0);
    expect(screen.queryByTestId("basemap-toggle")).toBeNull();
    expect(credit()).toBeNull();
  });

  it("AC-22 a bad description does not hold up the route: the table and the map appear without waiting", async () => {
    openRoute("curiosity", { mars: () => new Promise<Response>(() => {}) });
    expect(await screen.findByRole("table")).toBeTruthy();
    await waitRover("curiosity");
    expect(marsImages()).toHaveLength(0);
  });

  it("AC-22 the description is asked for once per visit, after the route data, in parallel with the rover description", async () => {
    const m = openRoute("curiosity");
    await screen.findByRole("table");
    await waitMars();
    const paths = m.calls.map((c) => c.pathname);
    expect(paths.filter((p) => p === "/tiles/mars.json")).toHaveLength(1);
    expect(paths.filter((p) => p === "/tiles/curiosity.json")).toHaveLength(1);
    expect(paths.indexOf("/tiles/mars.json")).toBeGreaterThan(
      paths.indexOf("/api/v2/rovers/curiosity/traverse"),
    );
  });
});

describe("AC-23 a level without tiles in the view: a coarser level, no request for a missing tile", () => {
  const [lonC, latC] = SITES.curiosity;

  it("AC-23 route map: level 7 exists only elsewhere, so the tiles drawn are level 6 and every one of them exists", async () => {
    const json = makeGlobalManifest({
      levels: [
        globalLevel(6, rowsAround(6, [[lonC, latC]])),
        globalLevel(7, rowsAround(7, [SITES.perseverance])),
      ],
    });
    openRoute("curiosity", { mars: json });
    await screen.findByRole("table");
    await waitMars();
    const urls = new Set(globalTileUrls(json));
    for (const t of marsImages()) {
      expect(hrefOf(t)).toMatch(/\/tiles\/v1\/mars\/6\//);
      expect(urls.has(hrefOf(t)), hrefOf(t)).toBe(true);
    }
  });

  it("AC-23 a level with empty rows adds no image and no request: level 8 is not drawn", async () => {
    const json = makeGlobalManifest({
      levels: [
        globalLevel(6, rowsAround(6, [[lonC, latC]])),
        globalLevel(7, rowsAround(7, [[lonC, latC]])),
        globalLevel(8, {}),
      ],
    });
    openRoute("curiosity", { mars: json });
    await screen.findByRole("table");
    await waitMars();
    const urls = new Set(globalTileUrls(json));
    for (const t of marsImages()) {
      expect(hrefOf(t)).not.toMatch(/\/tiles\/v1\/mars\/8\//);
      expect(urls.has(hrefOf(t)), hrefOf(t)).toBe(true);
    }
  });

  it("AC-23 near mode, a point where there is no tile at any level: no mars image, no error", async () => {
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    openNear("curiosity", nearQ(60, -60));
    await screen.findByTestId("near-mode");
    await settle();
    expect(marsImages()).toHaveLength(0);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(err).not.toHaveBeenCalled();
  });
});

/** Every tile of levels 6 and 7 over the planet (ranges only): the worst case for the tile count. */
function planet(): GlobalManifestJson {
  const rows = (z: number): Rows => {
    const out: Rows = {};
    const n = Math.ceil(180 / bandHeight(z) - 1e-9);
    for (let y = 0; y < n; y++) {
      out[String(y)] = [[0, Math.ceil(360 / tileWidth(z, y) - 1e-9) - 1]];
    }
    return out;
  };
  return makeGlobalManifest({ levels: [globalLevel(6, rows(6)), globalLevel(7, rows(7))] });
}

describe("AC-24 the number of tiles", () => {
  for (const [name, path, rover] of [
    ["route map, Curiosity", "/rovers/curiosity/map", "curiosity"],
    ["route map, Perseverance", "/rovers/perseverance/map", "perseverance"],
    ["near mode, Curiosity", `/rovers/curiosity/map${nearQ(-4.6, 137.4, 5)}`, "curiosity"],
    [
      "near mode, a wide circle",
      `/rovers/curiosity/map${nearQ(-4.5441, 137.294, 50)}`,
      "curiosity",
    ],
  ] as const) {
    it(`AC-24 ${name}: at most 48 tiles of the mars layer, at most 48 of the rover layer, at most 150 in all`, async () => {
      open(rover, path, { mars: planet() });
      await mapReady();
      await waitMars();
      await settle();
      expect(marsImages().length).toBeLessThanOrEqual(48);
      expect(roverImages(rover).length).toBeLessThanOrEqual(48);
      expect(tileImages().length).toBeLessThanOrEqual(150);
      const hrefs = marsImages().map(hrefOf);
      expect(new Set(hrefs).size).toBe(hrefs.length);
    });
  }

  it("AC-24 the planet-wide description is valid: with all tiles of two levels the maps still open", async () => {
    openRoute("curiosity", { mars: planet() });
    await screen.findByRole("table");
    await waitMars();
  });
});

describe("AC-25 the switch and the credit cover both layers", () => {
  it("AC-25 switched off, both layers go (no image of either), the choice is remembered; switched on, both return", async () => {
    openRoute("curiosity");
    await screen.findByRole("table");
    await waitMars();
    await waitRover("curiosity");
    fireEvent.click(toggle());
    await waitFor(() => expect(tileImages()).toHaveLength(0));
    expect(localStorage.getItem(KEY)).toBe("off");
    expect(credit()).toBeNull();
    expect(toggle().checked).toBe(false);
    fireEvent.click(toggle());
    await waitMars();
    await waitRover("curiosity");
    expect(localStorage.getItem(KEY)).not.toBe("off");
  });

  it("AC-25 the stored choice 'off' opens the map with neither layer and without the credit", async () => {
    localStorage.setItem(KEY, "off");
    openRoute("curiosity");
    await screen.findByRole("table");
    await screen.findByTestId("basemap-toggle");
    await settle();
    expect(toggle().checked).toBe(false);
    expect(tileImages()).toHaveLength(0);
    expect(credit()).toBeNull();
  });

  it("AC-25 the choice made on the route map holds in near mode (one switch for both layers on both maps)", async () => {
    openRoute("curiosity");
    await screen.findByRole("table");
    await waitMars();
    fireEvent.click(toggle());
    await waitFor(() => expect(tileImages()).toHaveLength(0));
    cleanup();
    openNear("curiosity", insideQ("curiosity"));
    await screen.findByTestId("near-mode");
    await screen.findByTestId("basemap-toggle");
    await settle();
    expect(toggle().checked).toBe(false);
    expect(tileImages()).toHaveLength(0);
  });

  it("AC-25 with both descriptions loaded the credit has the rover HiRISE, CTX and THEMIS lines; plain text, not a control", async () => {
    openRoute("curiosity");
    await screen.findByRole("table");
    await waitMars();
    await waitRover("curiosity");
    const text = (await screen.findByTestId("basemap-credit")).textContent ?? "";
    expect(text).toContain(CREDIT_BODY);
    expect(text).toContain(CTX_CREDIT);
    expect(text).toContain(THEMIS_CREDIT);
    const c = screen.getByTestId("basemap-credit");
    expect(c.closest("svg")).toBeNull();
    expect(c.querySelectorAll("button, input, [tabindex]")).toHaveLength(0);
  });

  // AC-28 (docs/proposals/global-basemap-a.md): the lines follow the set of loaded descriptions, not the view,
  // so a point with no HiRISE tile, a coarse level or a view beyond the CTX belt still show all three lines.
  it("AC-25/AC-28 with no HiRISE tile in view (a point outside the corridor) all three lines stay", async () => {
    openNear("curiosity", nearQ(-4.6, 137.4, 0.5));
    await screen.findByTestId("near-mode");
    await waitMars();
    await settle();
    expect(roverImages("curiosity")).toHaveLength(0);
    expect(lines()).toEqual([CREDIT_BODY, CTX_CREDIT, THEMIS_CREDIT]);
  });

  it("AC-25/AC-28 a coarse level (96 m) inside the belt: all three lines", async () => {
    const json = makeGlobalManifest({
      levels: [globalLevel(6, rowsAround(6, [SITES.curiosity]))],
    });
    openNear("curiosity", nearQ(-4.6, 137.4, 0.5), { mars: json });
    await screen.findByTestId("near-mode");
    await waitMars();
    await settle();
    expect(lines()).toEqual([CREDIT_BODY, CTX_CREDIT, THEMIS_CREDIT]);
  });

  it("AC-25/AC-28 a view wholly outside the belt (beyond 30 degrees of latitude) still lists CTX (a spare line is allowed)", async () => {
    const site: [number, number] = [100, 60];
    const json = makeGlobalManifest({
      levels: [globalLevel(6, rowsAround(6, [site])), globalLevel(7, rowsAround(7, [site]))],
    });
    openNear("curiosity", nearQ(60, 100, 0.5), { mars: json });
    await screen.findByTestId("near-mode");
    await waitMars();
    await settle();
    expect(lines()).toEqual([CREDIT_BODY, CTX_CREDIT, THEMIS_CREDIT]);
  });

  // The optional min/max_m_per_px stay in the format (section 6.2) but AC-28 makes the lines independent of the view.
  it.todo(
    "QUESTION: does the client still honour optional min/max_m_per_px of a credit entry? AC-28 says the set of lines depends only on loaded descriptions",
  );

  it("AC-25 the credit text of mars is kept whole, whatever the description's text says (authorship is always shown)", async () => {
    const json = makeGlobalManifest({
      credit: [{ text: "Custom Credit Line 1 / Author X", lat: [-90, 90] }],
    });
    openRoute("curiosity", { mars: json });
    await screen.findByRole("table");
    await waitMars();
    expect((await screen.findByTestId("basemap-credit")).textContent).toContain(
      "Custom Credit Line 1 / Author X",
    );
  });

  it("AC-25 there is no NASA/JPL logo (no image but tiles in the map) and no wording of approval", async () => {
    openRoute("curiosity");
    await screen.findByRole("table");
    await waitMars();
    for (const el of document.querySelectorAll("img, image")) {
      expect(hrefOf(el) || el.getAttribute("src") || "").not.toMatch(/logo|nasa|jpl/i);
    }
    const text = (credit()?.textContent ?? "").toLowerCase();
    expect(text).not.toMatch(/endorse|approved by|official/);
  });
});

describe("AC-29 the credit: one label, one line per source", () => {
  const imageryLabel = (text: string) => (text.match(/Imagery:/g) ?? []).length;

  it('AC-29 both descriptions: one label "Imagery:" first, then HiRISE, CTX and THEMIS, each on its own line, texts unchanged', async () => {
    openRoute("curiosity");
    await screen.findByRole("table");
    await waitMars();
    await waitRover("curiosity");
    await screen.findAllByTestId("basemap-credit-line");
    const c = screen.getByTestId("basemap-credit");
    expect(c.textContent?.trim().startsWith("Imagery:")).toBe(true);
    expect(imageryLabel(c.textContent ?? "")).toBe(1);
    expect(lines()).toEqual([CREDIT_BODY, CTX_CREDIT, THEMIS_CREDIT]);
    // the leading "Basemap: " of the rover credit is gone, nothing else of it changed
    expect(c.textContent).not.toContain("Basemap:");
    // the label is not one of the lines and the lines are separate elements, not joined by a separator
    for (const l of screen.getAllByTestId("basemap-credit-line")) {
      expect(l.textContent).not.toContain("Imagery:");
      expect(l.textContent).not.toContain(" · ");
    }
  });

  it('AC-29 a rover credit without the leading "Basemap: " is shown as is', async () => {
    const credit = "HiRISE tiles by Example Survey";
    openRoute("curiosity", { rover: makeManifest("curiosity", { credit }) });
    await screen.findByRole("table");
    await waitMars();
    await screen.findAllByTestId("basemap-credit-line");
    expect(lines()).toEqual([credit, CTX_CREDIT, THEMIS_CREDIT]);
  });

  it("AC-29 only the rover description (mars unusable): the label and one line", async () => {
    openRoute("curiosity", { mars: notFound });
    await screen.findByRole("table");
    await waitRover("curiosity");
    await screen.findAllByTestId("basemap-credit-line");
    const c = screen.getByTestId("basemap-credit");
    expect(c.textContent?.trim().startsWith("Imagery:")).toBe(true);
    expect(imageryLabel(c.textContent ?? "")).toBe(1);
    expect(lines()).toEqual([CREDIT_BODY]);
  });

  it("AC-29 only the mars description (rover has none): the label and the CTX and THEMIS lines", async () => {
    openRoute("curiosity", { rover: null });
    await screen.findByRole("table");
    await waitMars();
    await screen.findAllByTestId("basemap-credit-line");
    expect(imageryLabel(screen.getByTestId("basemap-credit").textContent ?? "")).toBe(1);
    expect(lines()).toEqual([CTX_CREDIT, THEMIS_CREDIT]);
  });
});

describe("AC-28 the lines and the switch do not move with the view", () => {
  const svg = () => document.querySelector("svg.near-svg, svg[role=img]") as SVGSVGElement;
  const drag = (dx: number) => {
    fireEvent.pointerDown(svg(), { clientX: 300, clientY: 200, pointerType: "mouse", button: 0 });
    fireEvent.pointerMove(svg(), { clientX: 300 + dx / 2, clientY: 200, pointerType: "mouse" });
    fireEvent.pointerMove(svg(), { clientX: 300 + dx, clientY: 200, pointerType: "mouse" });
    fireEvent.pointerUp(svg(), { clientX: 300 + dx, clientY: 200, pointerType: "mouse" });
  };
  const zoom = (deltaY: number) =>
    fireEvent.wheel(svg(), { deltaY, ctrlKey: true, clientX: 300, clientY: 200 });

  for (const [name, start] of [
    ["route map", () => openRoute("curiosity")],
    ["near mode", () => openNear("curiosity", insideQ("curiosity"))],
  ] as const) {
    it(`AC-28 ${name}: after both descriptions are loaded, panning past the HiRISE edge, back, zooming in and out keep the same lines`, async () => {
      start();
      await mapReady();
      await waitMars();
      await waitRover("curiosity");
      await screen.findAllByTestId("basemap-credit-line");
      const before = lines();
      expect(before).toEqual([CREDIT_BODY, CTX_CREDIT, THEMIS_CREDIT]);
      for (const step of [() => drag(-580), () => drag(580), () => zoom(-100), () => zoom(100)]) {
        step();
        await settle();
        expect(lines()).toEqual(before);
      }
    });
  }

  it("AC-28 the Basemap checkbox precedes the credit in the document", async () => {
    openRoute("curiosity");
    await screen.findByRole("table");
    await waitMars();
    await screen.findAllByTestId("basemap-credit-line");
    expect(follows(toggle(), screen.getByTestId("basemap-credit"))).toBe(true);
    expect(label()).not.toBeNull();
  });

  it("AC-28 near mode: the Basemap checkbox precedes the credit in the document", async () => {
    openNear("curiosity", insideQ("curiosity"));
    await screen.findByTestId("near-mode");
    await waitMars();
    await screen.findAllByTestId("basemap-credit-line");
    expect(follows(toggle(), screen.getByTestId("basemap-credit"))).toBe(true);
  });
});

import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import { parseGlobalManifest, parseManifest, planBasemap } from "../src/lib/basemap";
import type { Traverse, Waypoint } from "../src/api/types";
import { fitView, prepare, project } from "../src/lib/mapgeo";
import { curiosity, mockApi, perseverance, spirit } from "./helpers";
import { marsManifest } from "./mars-helpers";
import {
  CREDIT_BODY,
  makeManifest,
  referenceManifest,
  type RoverId,
} from "./fixtures/basemap/manifest";

// docs/proposals/route-map-basemap.md, AC-10..AC-14 and AC-18 (the route page with a mocked /tiles/{rover}.json),
// plus the pixels of AC-7/AC-8 as the <image> elements show them. Written from the spec.
// jsdom has no layout: the map is 600 x 440 (RouteMap's own fallback), devicePixelRatio is 1.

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

// Routes that lie on the tiles of the reference description (origin of Gale / of Jezero in fixtures/basemap).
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

function traverseOf(rover: RoverId): Traverse {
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
}

const locationOf = (rover: RoverId, latest: boolean) => ({
  rover,
  available: true,
  updated_at: "2026-10-28T15:05:06Z",
  source_max_sol: 40,
  items: latest ? [] : STOPS[rover],
});

type Handler = Parameters<typeof mockApi>[0][string];

/** Opens the map of a rover; `manifest` answers /tiles/{rover}.json. */
function openMap(rover: RoverId, manifest: Handler, mars?: Handler) {
  const m = mockApi({
    "/api/v2/rovers": { items: [perseverance, curiosity, spirit] },
    [`/api/v2/rovers/${rover}/traverse`]: traverseOf(rover),
    [`/api/v2/rovers/${rover}/location`]: (url: URL) =>
      locationOf(rover, url.searchParams.get("latest") === "true"),
    [`/tiles/${rover}.json`]: manifest,
    ...(mars ? { "/tiles/mars.json": mars } : {}),
  });
  window.history.replaceState(null, "", `/rovers/${rover}/map`);
  const r = render(<App />);
  return { ...r, m };
}

const ok = (rover: RoverId = "curiosity") => makeManifest(rover);
const mapSvg = () => screen.getByRole("img", { name: /route with \d+ stops/ });
const layer = () => mapSvg().querySelector("g.basemap");
const tiles = () => [...(layer()?.querySelectorAll("image") ?? [])];
const hrefOf = (el: Element) => el.getAttribute("href") ?? el.getAttribute("xlink:href") ?? "";
const tileEl = (suffix: string) => tiles().find((t) => hrefOf(t).endsWith(suffix));
const toggle = () => screen.getByRole("checkbox", { name: /basemap/i }) as HTMLInputElement;
const settle = async () => {
  await act(async () => {});
  await act(async () => {});
};
const waitForTiles = () => waitFor(() => expect(tiles().length).toBeGreaterThan(0));
const num = (el: Element, a: string) => Number(el.getAttribute(a));

const ALL = [
  "/tiles/v1/curiosity/5/0/0.webp",
  "/tiles/v1/curiosity/7/0/0.webp",
  "/tiles/v1/curiosity/7/1/0.webp",
  "/tiles/v1/curiosity/7/0/1.webp",
];

beforeEach(() => localStorage.clear());

describe("AC-10 the tile layer is the first child of the map svg", () => {
  it("<g class=basemap aria-hidden> first, with <image> of the visible tiles, then the grid and the route", async () => {
    openMap("curiosity", ok());
    await screen.findByRole("table");
    await waitForTiles();
    const svg = mapSvg();
    const g = svg.firstElementChild!;
    expect(g.tagName.toLowerCase()).toBe("g");
    expect(g.classList.contains("basemap")).toBe(true);
    expect(g.getAttribute("aria-hidden")).toBe("true");
    const imgs = tiles();
    for (const i of imgs) expect(i.getAttribute("preserveAspectRatio")).toBe("none");
    // exactly the tiles of the description that meet the view: the level chosen for the whole route
    // (z=7 here) and the coarse underlay two levels up (z=5)
    expect(imgs.map(hrefOf).sort()).toEqual([...ALL].sort());
    // everything else is after the layer, as before: the route and the stops
    for (const sel of ["path.route-base", "path.stops-base"]) {
      const p = svg.querySelector(sel)!;
      expect(p, sel).not.toBeNull();
      expect(g.compareDocumentPosition(p) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    expect(svg.querySelectorAll("path.route-base")).toHaveLength(1);
    expect(svg.querySelectorAll("path.stops-base")).toHaveLength(1);
    expect(imgs.every((i) => i.closest("svg") === (svg as Element))).toBe(true);
  });

  it("images are decorative and come only from our own /tiles/ path", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    for (const t of tiles())
      expect(hrefOf(t)).toMatch(/^\/tiles\/v\d+\/curiosity\/\d+\/\d+\/\d+\.webp$/);
    expect(document.querySelectorAll("img[src*='nasa' i], img[alt*='nasa' i]")).toHaveLength(0);
  });
});

describe("AC-7 / AC-8 the pixels of the tiles", () => {
  it.each<RoverId>(["curiosity", "perseverance"])(
    "%s: every <image> sits where project() puts the tile corners (kx of its own route)",
    async (rover) => {
      const raw = ok(rover);
      openMap(rover, raw);
      await screen.findByRole("table");
      await waitForTiles();
      const prep = prepare(traverseOf(rover), {
        rover,
        available: true,
        updated_at: null,
        source_max_sol: 40,
        items: STOPS[rover],
      } as never)!;
      // the first view of the page: the whole route fitted into the 600 x 440 jsdom canvas
      const view = fitView(prep.bounds, 600, 440);
      const imgs = tiles();
      expect(imgs.length).toBeGreaterThan(0);
      for (const img of imgs) {
        const [, z, x, y] = hrefOf(img)
          .match(/\/(\d+)\/(\d+)\/(\d+)\.webp$/)!
          .map(Number) as [number, number, number, number];
        const lv = raw.levels.find((l) => l.z === z)!;
        const lon0 = raw.origin.lon + 512 * x * lv.dlon;
        const lat0 = raw.origin.lat - 512 * y * lv.dlat;
        const [l, t] = project(view, prep.kx, lon0, lat0);
        const [r, b] = project(view, prep.kx, lon0 + 512 * lv.dlon, lat0 - 512 * lv.dlat);
        const msg = hrefOf(img);
        expect(num(img, "x"), msg).toBeCloseTo(l, 1);
        expect(num(img, "y"), msg).toBeCloseTo(t, 1);
        // width and height carry a 0.5 px overlap so that no hairline seams show (spec 6.5)
        expect(Math.abs(num(img, "width") - (r - l)), msg).toBeLessThanOrEqual(0.6);
        expect(num(img, "width"), msg).toBeGreaterThanOrEqual(r - l - 0.011);
        expect(Math.abs(num(img, "height") - (b - t)), msg).toBeLessThanOrEqual(0.6);
        expect(num(img, "height"), msg).toBeGreaterThanOrEqual(b - t - 0.011);
      }
    },
  );

  it("neighbouring tiles of one level touch: no gap, overlap at most 1 px", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    const a = tileEl("/7/0/0.webp")!;
    const right = tileEl("/7/1/0.webp")!;
    const below = tileEl("/7/0/1.webp")!;
    const gapX = num(right, "x") - (num(a, "x") + num(a, "width"));
    const gapY = num(below, "y") - (num(a, "y") + num(a, "height"));
    expect(gapX).toBeLessThanOrEqual(0.0001);
    expect(gapX).toBeGreaterThanOrEqual(-1);
    expect(gapY).toBeLessThanOrEqual(0.0001);
    expect(gapY).toBeGreaterThanOrEqual(-1);
  });

  it("the tiles follow the view: after 'Zoom in' they are bigger, after 'Whole route' as before", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    const w0 = num(tileEl("/7/0/0.webp")!, "width");
    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    await waitFor(() => expect(num(tileEl("/7/0/0.webp")!, "width")).toBeGreaterThan(w0 * 1.2));
    fireEvent.click(screen.getByRole("button", { name: "Whole route" }));
    await waitFor(() => expect(num(tileEl("/7/0/0.webp")!, "width")).toBeCloseTo(w0, 1));
  });

  it("zoomed to the maximum (deeper than 0.5 m/px) the layer keeps z=7 and stays small", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    for (let i = 0; i < 14; i++) fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    await settle();
    const imgs = tiles();
    expect(imgs.length).toBeLessThanOrEqual(48);
    for (const t of imgs) expect(hrefOf(t)).toMatch(/\/(5|7)\/\d+\/\d+\.webp$/);
  });
});

describe("AC-11 the 'Basemap' checkbox", () => {
  it("is on by default; clearing it removes tiles and credit but not the route; the choice is remembered", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    expect(toggle().checked).toBe(true);
    expect(screen.getByTestId("basemap-credit")).toBeTruthy();
    expect(screen.getByTestId("basemap-toggle")).toBeTruthy();

    fireEvent.click(toggle());
    await waitFor(() => expect(layer()).toBeNull());
    expect(screen.queryByTestId("basemap-credit")).toBeNull();
    expect(mapSvg().querySelector("path.route-base")).not.toBeNull();
    expect(mapSvg().querySelector("path.stops-base")).not.toBeNull();
    expect(localStorage.getItem(KEY)).toBe("off");

    // a new visit: the box stays off, no tiles
    cleanup();
    openMap("curiosity", ok());
    await screen.findByRole("table");
    await waitFor(() =>
      expect(screen.queryByRole("checkbox", { name: /basemap/i })).not.toBeNull(),
    );
    expect(toggle().checked).toBe(false);
    expect(layer()).toBeNull();
    expect(screen.queryByTestId("basemap-credit")).toBeNull();

    // on again: the tiles are back
    fireEvent.click(toggle());
    await waitForTiles();
    expect(tiles().map(hrefOf).sort()).toEqual([...ALL].sort());
    expect(screen.getByTestId("basemap-credit")).toBeTruthy();
    expect(localStorage.getItem(KEY)).not.toBe("off");
  });

  it("with the stored 'off' the tiles are not shown from the very start", async () => {
    localStorage.setItem(KEY, "off");
    openMap("curiosity", ok());
    await screen.findByRole("table");
    await settle();
    expect(layer()).toBeNull();
    expect(screen.queryByTestId("basemap-credit")).toBeNull();
  });
});

describe("the legend note follows the basemap state", () => {
  it("says 'orbital imagery' while the basemap is on and 'Plain background' when off or absent", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    expect(screen.getByText(/Background: orbital imagery/)).toBeTruthy();
    expect(screen.queryByText(/no imagery/)).toBeNull();
    fireEvent.click(toggle());
    await waitFor(() => expect(layer()).toBeNull());
    expect(screen.getByText(/Plain background: no imagery/)).toBeTruthy();
  });
});

describe("AC-12 no description: the map is the map without a basemap", () => {
  const failures: [string, Handler][] = [
    ["404", () => new Response("Not found", { status: 404 })],
    [
      "network error",
      () => {
        throw new TypeError("Failed to fetch");
      },
    ],
    ["invalid JSON", () => new Response("{not json", { status: 200 })],
    ["the app's HTML page", () => new Response("<!doctype html><title>x</title>", { status: 200 })],
    [
      "a description of another shape",
      () => new Response(JSON.stringify({ format: 7 }), { status: 200 }),
    ],
  ];

  // buttons of the map itself (the credit is plain text now: it has no buttons of its own)
  const controlsOf = () =>
    screen.getAllByRole("button").map((b) => b.getAttribute("aria-label") ?? b.textContent);

  it.each(failures)(
    "%s: no checkbox, credit or tiles, no message; same controls as with a basemap",
    async (_n, handler) => {
      const first = openMap("curiosity", handler);
      await screen.findByRole("table");
      await waitFor(() =>
        expect(first.m.calls.some((c) => c.pathname === "/tiles/curiosity.json")).toBe(true),
      );
      await settle();
      expect(screen.queryByRole("checkbox", { name: /basemap/i })).toBeNull();
      expect(screen.queryByTestId("basemap-toggle")).toBeNull();
      expect(screen.queryByTestId("basemap-credit")).toBeNull();
      expect(layer()).toBeNull();
      expect(mapSvg().getAttribute("aria-label")).not.toMatch(/orbital imagery/i);
      // no error is shown to the visitor because of it
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.queryByText(/basemap|orbital|tiles?\b/i)).toBeNull();
      // the route, the stops and the controls are all there
      expect(mapSvg().querySelector("path.route-base")).not.toBeNull();
      expect(mapSvg().querySelector("path.stops-base")).not.toBeNull();
      expect(screen.getAllByRole("row")).toHaveLength(1 + STOPS.curiosity.length);
      const without = controlsOf();
      cleanup();

      openMap("curiosity", ok());
      await waitForTiles();
      expect(controlsOf()).toEqual(without);
    },
  );

  it("Perseverance without a description (404 is the default of mockApi): the page is as before", async () => {
    openMap("perseverance", () => new Response("Not found", { status: 404 }));
    await screen.findByRole("table");
    await settle();
    expect(layer()).toBeNull();
    expect(screen.queryByTestId("basemap-credit")).toBeNull();
    expect(mapSvg().getAttribute("aria-label")).not.toMatch(/orbital imagery/i);
  });

  it("the route does not wait for the description: it is drawn while the description is pending", async () => {
    let release!: (r: Response) => void;
    const pending = new Promise<Response>((res) => (release = res));
    openMap("curiosity", () => pending as never);
    await screen.findByRole("table");
    expect(mapSvg().querySelector("path.route-base")).not.toBeNull();
    expect(layer()).toBeNull();
    release(new Response(JSON.stringify(ok()), { status: 200 }));
    await waitForTiles();
  });
});

describe("AC-13 a tile that fails to load", () => {
  it("is removed and not asked for again; the others and the coarse level under it stay", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    const bad = tileEl("/7/0/0.webp")!;
    fireEvent.error(bad);
    await waitFor(() => expect(tileEl("/7/0/0.webp")).toBeUndefined());
    for (const s of ["/7/1/0.webp", "/7/0/1.webp", "/5/0/0.webp"]) {
      expect(tileEl(s), s).toBeTruthy();
    }
    // the same view again (zoom and back, off and on): the broken tile is still not in the layer
    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "Whole route" }));
    await settle();
    expect(tileEl("/7/0/0.webp")).toBeUndefined();
    fireEvent.click(toggle());
    await waitFor(() => expect(layer()).toBeNull());
    fireEvent.click(toggle());
    await waitForTiles();
    expect(tileEl("/7/0/0.webp")).toBeUndefined();
    expect(tileEl("/7/1/0.webp")).toBeTruthy();
    expect(tileEl("/5/0/0.webp")).toBeTruthy();
  });

  it("a failing coarse tile does not hide the fine ones, and the page shows no error", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    fireEvent.error(tileEl("/5/0/0.webp")!);
    await waitFor(() => expect(tileEl("/5/0/0.webp")).toBeUndefined());
    expect(tiles().map(hrefOf).sort()).toEqual(ALL.filter((h) => !h.includes("/5/")).sort());
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("all tiles failing leaves the route and the credit-less map working", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    for (const t of tiles()) fireEvent.error(t);
    await waitFor(() => expect(tiles()).toHaveLength(0));
    expect(mapSvg().querySelector("path.route-base")).not.toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("AC-14 the credit", () => {
  it("shows the text of the description as plain text under the map, and only while the basemap is on", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    const credit = screen.getByTestId("basemap-credit");
    expect(credit.classList.contains("basemap-credit")).toBe(true);
    expect(credit.textContent).toContain(CREDIT_BODY);
    expect(credit.closest("svg")).toBeNull();
    // under the map (basemap-polish AC-1), not inside the map area
    expect(credit.closest(".mp-wrap")).toBeNull();
    // the unofficial project: credit to the authors, no endorsement
    expect(credit.textContent).not.toMatch(/endors|approv|official/i);
    fireEvent.click(toggle());
    await waitFor(() => expect(screen.queryByTestId("basemap-credit")).toBeNull());
  });

  it("the credit comes from the description, not from the page (another text, shown as is)", async () => {
    const credit = "Imagery: Example Survey, test credit line.";
    openMap("curiosity", makeManifest("curiosity", { credit }));
    await waitForTiles();
    expect(screen.getByTestId("basemap-credit").textContent).toContain(credit);
  });
});

describe("AC-18 keyboard and screen reader", () => {
  it("the checkbox has a visible label, takes focus, and the tile layer is hidden from assistive technology", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    const box = toggle();
    expect(box.labels?.[0]?.textContent ?? "").toMatch(/basemap/i);
    box.focus();
    expect(document.activeElement).toBe(box);
    expect(layer()!.getAttribute("aria-hidden")).toBe("true");
  });

  it("the svg label says 'on orbital imagery' while the basemap is on", async () => {
    openMap("curiosity", ok());
    await waitForTiles();
    expect(mapSvg().getAttribute("aria-label")).toMatch(/route with 4 stops.*on orbital imagery/i);
    fireEvent.click(toggle());
    await waitFor(() => expect(layer()).toBeNull());
    expect(mapSvg().getAttribute("aria-label")).not.toMatch(/orbital imagery/i);
    expect(mapSvg().getAttribute("aria-label")).toMatch(/Curiosity route with 4 stops/);
  });
});

describe("the committed reference description", () => {
  it("is the one the tests above use (z=5 and z=7, four tiles, our own paths)", () => {
    const m = referenceManifest();
    expect(m.levels.map((l) => l.z)).toEqual([5, 7]);
    expect(m.base).toBe("v1/curiosity");
    expect(m.tile_px).toBe(512);
  });
});

// ----- docs/proposals/mars-p3-polish.md (`mars-p3 AC-N`), route map -----

const zoomButton = (name: "Zoom in" | "Zoom out") =>
  screen.getByRole("button", { name }) as HTMLButtonElement;
const detail = () => screen.queryByTestId("detail-layer")?.querySelectorAll("image") ?? [];
const marsTiles = () => tiles().filter((t) => hrefOf(t).includes("/mars/"));

describe("mars-p3 AC-1: a small detail layer is not drawn", () => {
  it.each<RoverId>(["curiosity", "perseverance"])(
    "AC-1 %s: gone when under a quarter of the map width, the planet layer stays; back after zooming in",
    async (rover) => {
      openMap(rover, ok(rover), marsManifest());
      await screen.findByRole("table");
      await waitFor(() => expect(detail().length).toBeGreaterThan(0));
      // width of the coverage of the rover layer in the 600 px canvas, at the first view
      const raw = ok(rover);
      const prep = prepare(traverseOf(rover), locationOf(rover, false) as never)!;
      const view = fitView(prep.bounds, 600, 440);
      const { min_lon, max_lon, min_lat } = raw.coverage;
      let share =
        (project(view, prep.kx, max_lon, min_lat)[0] -
          project(view, prep.kx, min_lon, min_lat)[0]) /
        600;
      let steps = 0;
      while (share >= 0.15) {
        if (share > 0.4) expect(detail().length, `share ${share}`).toBeGreaterThan(0);
        fireEvent.click(zoomButton("Zoom out"));
        share /= 2; // AC-10: the step of the buttons
        steps++;
        await settle();
      }
      await waitFor(() => expect(detail()).toHaveLength(0));
      expect(tiles().filter((t) => hrefOf(t).includes(`/${rover}/`))).toHaveLength(0);
      expect(marsTiles().length).toBeGreaterThan(0);
      for (let i = 0; i < steps; i++) fireEvent.click(zoomButton("Zoom in"));
      await waitFor(() => expect(detail().length).toBeGreaterThan(0));
    },
  );
});

describe("mars-p3 AC-1: the threshold of planBasemap is a quarter of the view width", () => {
  const W = 600;
  const rover = parseManifest(makeManifest("curiosity"), "curiosity")!;
  const global = parseGlobalManifest(marsManifest())!;
  const { min_lon, max_lon, min_lat, max_lat } = makeManifest("curiosity").coverage;
  const lat = (min_lat + max_lat) / 2;
  const kx = Math.cos((lat * Math.PI) / 180);
  /** A view centred on the rover layer in which that layer is `share` of the width. */
  const plan = (share: number, globalMap: typeof global | null = global) => {
    const ppu = (share * W) / (rover.lonSpan! * kx);
    const view = { W, H: 440, ppu, cx: ((min_lon + max_lon) / 2) * kx, cy: -lat };
    return planBasemap(rover, globalMap, view, kx, 1);
  };

  it("AC-1 just under a quarter: no rover tiles and no rover credit, the planet layer is there", () => {
    const p = plan(0.249);
    expect(p.rover.flat()).toHaveLength(0);
    expect(p.credits).not.toContain(rover.credit);
    expect(p.mars.flat().length).toBeGreaterThan(0);
  });

  it("AC-1 just over a quarter: the rover layer is drawn and credited", () => {
    const p = plan(0.251);
    expect(p.rover.flat().length).toBeGreaterThan(0);
    expect(p.credits).toContain(rover.credit);
  });

  it("AC-1 without the planet layer a small rover layer is still drawn", () => {
    expect(plan(0.249, null).rover.flat().length).toBeGreaterThan(0);
  });
});

describe("mars-p3 AC-7: route map, a swipe does not switch it on, a tap does", () => {
  const takesWheel = () => !fireEvent.wheel(mapSvg(), { deltaY: -120 });
  const finger = (y: number) => ({
    pointerId: 7,
    pointerType: "touch",
    isPrimary: true,
    button: 0,
    clientX: 300,
    clientY: y,
  });
  /** The listeners attach after the first paint: switch on by mouse and off again, so that "inactive" means something. */
  const ready = async () => {
    const mouse = { pointerId: 1, pointerType: "mouse", button: 0, clientX: 10, clientY: 10 };
    await waitFor(() => {
      fireEvent.pointerDown(mapSvg(), mouse);
      fireEvent.pointerUp(mapSvg(), mouse);
      expect(takesWheel()).toBe(true);
    });
    fireEvent.pointerDown(document.body, mouse);
    await waitFor(() => expect(takesWheel()).toBe(false));
  };

  it("AC-7 a swipe leaves the map inactive, a tap without movement switches it on", async () => {
    openMap("curiosity", ok());
    await screen.findByRole("table");
    await ready();
    fireEvent.pointerDown(mapSvg(), finger(300));
    fireEvent.pointerMove(mapSvg(), finger(240));
    fireEvent.pointerCancel(mapSvg(), finger(180));
    await settle();
    expect(takesWheel()).toBe(false);
    fireEvent.pointerDown(mapSvg(), finger(220));
    fireEvent.pointerUp(mapSvg(), finger(220));
    await settle();
    expect(takesWheel()).toBe(true);
  });
});

describe("mars-p3 AC-10: the zoom step of the route map is 2", () => {
  const width = () => num(tileEl("/7/0/0.webp")!, "width") - 0.5; // 0.5 px of overlap

  it.each([
    ["the 'Zoom in' button", () => fireEvent.click(zoomButton("Zoom in"))],
    [
      "the '+' key",
      () => fireEvent.keyDown(screen.getByRole("group", { name: /^Route map/ }), { key: "+" }),
    ],
  ] as const)("AC-10 %s doubles the scale", async (_n, press) => {
    openMap("curiosity", ok());
    await screen.findByRole("table");
    await waitForTiles();
    const before = width();
    press();
    await waitFor(() => expect(width() / before).toBeCloseTo(2, 2));
  });
});

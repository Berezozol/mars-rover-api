import { readFileSync } from "node:fs";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import { fitView, prepare, project } from "../src/lib/mapgeo";
import type { Traverse, Waypoint } from "../src/api/types";
import { curiosity, mockApi, perseverance, spirit } from "./helpers";
import { CREDIT_BODY, makeManifest } from "./fixtures/basemap/manifest";

// docs/proposals/route-map-basemap-polish.md: AC-1, AC-4, AC-5, AC-7, AC-9 (component layer). Written from the
// specification. jsdom has no layout: the map is 600 x 440 (RouteMap's fallback). map.css is not loaded by
// the test setup; AC-7 injects it by hand to read the cascade.

const KEY = "solindex.map.basemap";

const wp = (sol: number, lon: number, lat: number): Waypoint => ({
  sol,
  site: sol / 10,
  drive: sol / 10 + 4,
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

const STOPS = [
  wp(10, 137.291, -4.541),
  wp(20, 137.293, -4.543),
  wp(30, 137.295, -4.545),
  wp(40, 137.297, -4.547),
];

const traverse: Traverse = {
  type: "FeatureCollection",
  rover: "curiosity",
  available: true,
  updated_at: "2026-10-28T15:05:03Z",
  source_max_sol: 40,
  features: STOPS.slice(1).map((b, i) => ({
    type: "Feature" as const,
    geometry: {
      type: "LineString" as const,
      coordinates: [
        [STOPS[i]!.lon, STOPS[i]!.lat],
        [b.lon, b.lat],
      ],
    },
    properties: { sol: b.sol, length_m: 20 },
  })),
};

function openMap(query = "", manifest: unknown = makeManifest("curiosity"), latest = false) {
  mockApi({
    "/api/v2/rovers": { items: [perseverance, curiosity, spirit] },
    "/api/v2/rovers/curiosity/traverse": traverse,
    "/api/v2/rovers/curiosity/location": (url: URL) => ({
      rover: "curiosity",
      available: true,
      updated_at: "2026-10-28T15:05:06Z",
      source_max_sol: 40,
      items: url.searchParams.get("latest") === "true" ? (latest ? [STOPS[3]!] : []) : STOPS,
    }),
    "/tiles/curiosity.json": manifest as never,
  });
  window.history.replaceState(null, "", `/rovers/curiosity/map${query}`);
  return render(<App />);
}

const mapSvg = () => screen.getByRole("img", { name: /route with \d+ stops/ });
const canvas = () => screen.getByTestId("route-map-canvas");
const toggle = () => screen.getByRole("checkbox", { name: /basemap/i }) as HTMLInputElement;
const waitForTiles = () =>
  waitFor(() => expect(mapSvg().querySelectorAll("g.basemap image").length).toBeGreaterThan(0));
const routeD = () => mapSvg().querySelector("path.route-base")!.getAttribute("d");
const settle = async () => {
  await act(async () => {});
  await act(async () => {});
};

beforeEach(() => localStorage.clear());

describe("AC-1 the credit is plain text under the map", () => {
  it("AC-1 a data-testid=basemap-credit block outside the svg and the map area, before the legend; no button, no aria-expanded, not in the Tab order", async () => {
    openMap();
    await waitForTiles();
    const credit = screen.getByTestId("basemap-credit");
    expect(credit.classList.contains("basemap-credit")).toBe(true);
    expect(credit.textContent).toContain(CREDIT_BODY);
    expect(credit.closest("svg")).toBeNull();
    expect(credit.closest(".mp-wrap")).toBeNull();
    expect(canvas().contains(credit)).toBe(false);
    expect(credit.hasAttribute("aria-expanded")).toBe(false);
    expect(credit.hasAttribute("tabindex")).toBe(false);
    expect(credit.closest("button")).toBeNull();
    expect(credit.querySelectorAll("button, a, input, [tabindex]")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: new RegExp(CREDIT_BODY.slice(0, 20)) })).toBeNull();
    // below the map area and above the legend line
    expect(
      canvas().compareDocumentPosition(credit) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    const legend = document.querySelector(".mp-legend-foot")!;
    expect(legend).not.toBeNull();
    // AC-28: the legend with the Basemap checkbox stands above the credit
    expect(legend.compareDocumentPosition(credit) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("AC-1 a click on the credit does nothing (no state to toggle)", async () => {
    openMap();
    await waitForTiles();
    const credit = screen.getByTestId("basemap-credit");
    const before = credit.outerHTML;
    fireEvent.click(credit);
    await settle();
    expect(screen.getByTestId("basemap-credit").outerHTML).toBe(before);
  });
});

describe("AC-4 the credit follows the basemap switch", () => {
  it("AC-4 off: no credit in the DOM; on again: it is back", async () => {
    openMap();
    await waitForTiles();
    expect(screen.getByTestId("basemap-credit")).toBeTruthy();
    fireEvent.click(toggle());
    await waitFor(() => expect(screen.queryByTestId("basemap-credit")).toBeNull());
    fireEvent.click(toggle());
    expect((await screen.findByTestId("basemap-credit")).textContent).toContain(CREDIT_BODY);
  });

  it("AC-4 stored 'off' from the start: no credit", async () => {
    localStorage.setItem(KEY, "off");
    openMap();
    await screen.findByRole("table");
    await settle();
    expect(screen.queryByTestId("basemap-credit")).toBeNull();
  });
});

describe("AC-5 halos under the range, the range dots and the selection ring", () => {
  const Q = "?from_sol=20&to_sol=30&sol=30&site=3&drive=8";

  it("AC-5 with the basemap: halos of both polarities lie under the range line, its dots and the ring", async () => {
    openMap(Q);
    await screen.findByRole("table");
    await waitForTiles();
    const svg = mapSvg();
    const pairs: [string, string][] = [
      ["route-halo-hi", "path.route-hi"],
      ["route-halo-hi-dots", "path.stops-hi"],
      ["sel-ring-halo", "circle.sel-ring"],
    ];
    for (const [halo, line] of pairs) {
      const own = svg.querySelector(line);
      expect(own, line).not.toBeNull();
      const hs = [...svg.querySelectorAll(`.${halo}`)];
      expect(hs.length, halo).toBeGreaterThanOrEqual(1);
      for (const pol of ["halo-light", "halo-dark"]) {
        expect(svg.querySelector(`.${halo}.${pol}`), `${halo}.${pol}`).not.toBeNull();
      }
      for (const h of hs) {
        expect(
          h.compareDocumentPosition(own!) & Node.DOCUMENT_POSITION_FOLLOWING,
          halo,
        ).toBeTruthy();
      }
    }
    // the sel-ring halo has the shape of the ring (as the hover ring's halo does)
    const ring = svg.querySelector("circle.sel-ring")!;
    for (const h of svg.querySelectorAll("circle.sel-ring-halo")) {
      expect(h.getAttribute("cx")).toBe(ring.getAttribute("cx"));
      expect(h.getAttribute("cy")).toBe(ring.getAttribute("cy"));
    }
    // the older halos get both polarities too
    for (const halo of ["route-halo", "route-halo-dots"]) {
      for (const pol of ["halo-light", "halo-dark"]) {
        expect(svg.querySelector(`.${halo}.${pol}`), `${halo}.${pol}`).not.toBeNull();
      }
    }
  });

  it("AC-5 the halos of the range follow the range: none without a range or without a selection", async () => {
    openMap("");
    await screen.findByRole("table");
    await waitForTiles();
    expect(
      mapSvg().querySelector(".route-halo-hi, .route-halo-hi-dots, .sel-ring-halo"),
    ).toBeNull();
  });

  it("AC-5 without the basemap there are no halos at all (the plain look as before)", async () => {
    localStorage.setItem(KEY, "off");
    openMap(Q);
    await screen.findByRole("table");
    await settle();
    expect(mapSvg().querySelector("path.route-hi")).not.toBeNull();
    expect(mapSvg().querySelector("circle.sel-ring")).not.toBeNull();
    expect(mapSvg().querySelector("[class*='halo']")).toBeNull();
  });
});

describe("AC-7 the north arrow has an outline", () => {
  const css = readFileSync("src/map.css", "utf8");
  const north = () => {
    const n = mapSvg().querySelector("text.north")!;
    return { n, arrow: n.parentElement!.querySelector("path")! };
  };

  // jsdom does not resolve var() in SVG paint properties, so the computed outline of the arrow and the N is
  // checked in the browser (e2e/basemap.spec.ts, AC-7). Here: the outline is bound to the basemap state, and the
  // stylesheet gives the north text the same outline recipe as .scale-text.
  const ruleFor = (selectorPart: string) =>
    [...css.matchAll(/([^{}]+)\{([^}]*)\}/g)]
      .filter((m) => m[1]!.split(",").some((sel) => sel.includes(selectorPart)))
      .map((m) => m[2]!)
      .join(";");

  it("AC-7 with the basemap: the map is marked as having one, and the stylesheet outlines the N in --map-bg, painted under the fill", async () => {
    openMap();
    await waitForTiles();
    expect(mapSvg().classList.contains("has-basemap")).toBe(true);
    const { n, arrow } = north();
    expect(n.closest("svg")).toBe(mapSvg());
    expect(arrow.closest("svg")).toBe(mapSvg());
    const rule = ruleFor(".has-basemap .north");
    expect(rule.replace(/\s/g, "")).toContain("stroke:var(--map-bg)");
    expect(rule).toMatch(/paint-order:\s*stroke/);
  });

  it("AC-7 without the basemap: the map is not marked, so no outline rule applies (as before)", async () => {
    localStorage.setItem(KEY, "off");
    openMap();
    await screen.findByRole("table");
    await settle();
    expect(mapSvg().classList.contains("has-basemap")).toBe(false);
    // the base rule of .north itself has no outline
    expect(ruleFor(".north").length).toBeGreaterThan(0);
    const plain = [...css.matchAll(/(^|\})\s*\.north\s*\{([^}]*)\}/g)].map((m) => m[2]).join(";");
    expect(plain).not.toMatch(/stroke:/);
  });
});

describe("AC-9 wheel zoom needs an active map", () => {
  const wheel = (el: Element, init: WheelEventInit = {}) =>
    fireEvent.wheel(el, { deltaY: -100, clientX: 300, clientY: 200, ...init });
  const active = () => canvas().getAttribute("data-active");
  const ready = async () => {
    openMap();
    await screen.findByRole("table");
    await waitForTiles();
    await settle();
  };

  it("AC-9 inactive: a plain wheel is not cancelled (the page scrolls) and the scale stays", async () => {
    await ready();
    expect(active()).toBe("false");
    const d0 = routeD();
    const notPrevented = wheel(canvas());
    await settle();
    expect(notPrevented, "the wheel event is left alone").toBe(true);
    expect(routeD()).toBe(d0);
  });

  it("AC-9 a click on the map activates it: the plain wheel zooms around the cursor and is cancelled; up is closer", async () => {
    await ready();
    const svg = mapSvg();
    fireEvent.pointerDown(svg, { clientX: 5, clientY: 400, pointerType: "mouse" });
    fireEvent.pointerUp(svg, { clientX: 5, clientY: 400, pointerType: "mouse" });
    await waitFor(() => expect(active()).toBe("true"));
    const d0 = routeD();
    const w0 = Number(document.querySelector("g.basemap image")!.getAttribute("width"));
    const notPrevented = wheel(canvas(), { deltaY: -100 });
    expect(notPrevented, "the page does not scroll").toBe(false);
    await waitFor(() => expect(routeD()).not.toBe(d0));
    await waitFor(() =>
      expect(
        Number(document.querySelector("g.basemap image")!.getAttribute("width")),
      ).toBeGreaterThan(w0),
    );
    // down is farther out again
    const w1 = Number(document.querySelector("g.basemap image")!.getAttribute("width"));
    wheel(canvas(), { deltaY: 100 });
    await waitFor(() =>
      expect(Number(document.querySelector("g.basemap image")!.getAttribute("width"))).toBeLessThan(
        w1,
      ),
    );
  });

  it("AC-9 a click outside the map deactivates it (keyboard focus is checked in the browser: e2e)", async () => {
    await ready();
    const d0 = routeD();
    expect(wheel(canvas())).toBe(true);
    expect(routeD()).toBe(d0);

    // click, then a click outside the map
    const svg = mapSvg();
    fireEvent.pointerDown(svg, { clientX: 5, clientY: 400, pointerType: "mouse" });
    fireEvent.pointerUp(svg, { clientX: 5, clientY: 400, pointerType: "mouse" });
    await waitFor(() => expect(active()).toBe("true"));
    const outside = screen.getByRole("heading", { level: 1 });
    fireEvent.pointerDown(outside);
    fireEvent.mouseDown(outside);
    fireEvent.click(outside);
    await waitFor(() => expect(active()).toBe("false"));
    expect(wheel(canvas())).toBe(true);
  });

  it("AC-9 Ctrl and Cmd + wheel zoom even when the map is inactive", async () => {
    await ready();
    expect(active()).toBe("false");
    for (const mod of [{ ctrlKey: true }, { metaKey: true }]) {
      const d0 = routeD();
      expect(wheel(canvas(), mod), JSON.stringify(mod)).toBe(false);
      await waitFor(() => expect(routeD()).not.toBe(d0));
    }
  });

  const firstTile = () => document.querySelector("g.basemap image")!;
  const widthNow = () => Number(firstTile().getAttribute("width"));

  it("AC-9 a click on a stop ON THE MAP selects it and activates the map", async () => {
    await ready();
    const data = prepare(traverse, {
      rover: "curiosity",
      available: true,
      updated_at: null,
      source_max_sol: 40,
      items: STOPS,
    } as never)!;
    const view = fitView(data.bounds, 600, 440);
    const [x, y] = project(view, data.kx, STOPS[1]!.lon, STOPS[1]!.lat);
    expect(active()).toBe("false");
    fireEvent.pointerDown(mapSvg(), { clientX: x + 2, clientY: y + 1, pointerType: "mouse" });
    fireEvent.pointerUp(mapSvg(), { clientX: x + 2, clientY: y + 1, pointerType: "mouse" });
    const panel = await screen.findByRole("region", { name: "Selected stop" });
    expect(panel.textContent).toMatch(/sol 20/i);
    expect(active()).toBe("true");
  });

  it("AC-9 the list button 'Select stop' still selects a stop", async () => {
    await ready();
    fireEvent.click(screen.getByRole("button", { name: /Select stop: sol 20/ }));
    expect(await screen.findByRole("region", { name: "Selected stop" })).toBeTruthy();
  });

  it("AC-9 a drag that starts on the map and is released outside keeps the map active and the selection as it was", async () => {
    await ready();
    fireEvent.click(screen.getByRole("button", { name: /Select stop: sol 20/ }));
    const panel = await screen.findByRole("region", { name: "Selected stop" });
    const before = panel.textContent;
    fireEvent.pointerDown(mapSvg(), { clientX: 5, clientY: 400, pointerType: "mouse" });
    await waitFor(() => expect(active()).toBe("true"));
    fireEvent.pointerMove(mapSvg(), { clientX: 60, clientY: 380, pointerType: "mouse" });
    fireEvent.pointerMove(mapSvg(), { clientX: 700, clientY: 380, pointerType: "mouse" });
    fireEvent.pointerUp(document.body, { clientX: 900, clientY: 380, pointerType: "mouse" });
    await settle();
    expect(active()).toBe("true");
    expect(screen.getByRole("region", { name: "Selected stop" }).textContent).toBe(before);
  });

  it("AC-9 'Show on map' by mouse leaves the map inactive: the plain wheel still scrolls the page", async () => {
    openMap("", makeManifest("curiosity"), true);
    await screen.findByRole("table");
    await waitForTiles();
    fireEvent.pointerDown(await screen.findByRole("button", { name: "Show on map" }));
    fireEvent.click(screen.getByRole("button", { name: "Show on map" }));
    await screen.findByRole("region", { name: "Selected stop" });
    await settle();
    expect(active()).toBe("false");
    const w0 = widthNow();
    expect(wheel(canvas()), "the wheel is not cancelled").toBe(true);
    expect(widthNow()).toBe(w0);
  });

  it("AC-9 a wheel with deltaY 0 does nothing, even on an active map", async () => {
    await ready();
    fireEvent.pointerDown(mapSvg(), { clientX: 5, clientY: 400, pointerType: "mouse" });
    await waitFor(() => expect(active()).toBe("true"));
    const w0 = widthNow();
    const d0 = routeD();
    expect(wheel(canvas(), { deltaY: 0 }), "not prevented").toBe(true);
    await settle();
    expect(widthNow()).toBe(w0);
    expect(routeD()).toBe(d0);
  });

  it("AC-9 the zoom step follows the wheel: ten tiny events zoom moderately, far less than ten full steps", async () => {
    await ready();
    fireEvent.pointerDown(mapSvg(), { clientX: 5, clientY: 400, pointerType: "mouse" });
    await waitFor(() => expect(active()).toBe("true"));
    const w0 = widthNow();
    for (let i = 0; i < 10; i++) wheel(canvas(), { deltaY: -4 });
    await settle();
    const ratio = widthNow() / w0;
    expect(ratio).toBeGreaterThan(1);
    expect(ratio).toBeLessThan(1.25 ** 10 / 4);
    expect(ratio).toBeLessThan(1.3);
  });

  it("AC-9 the point under the cursor stays under the cursor while zooming", async () => {
    await ready();
    fireEvent.pointerDown(mapSvg(), { clientX: 5, clientY: 400, pointerType: "mouse" });
    await waitFor(() => expect(active()).toBe("true"));
    const cx = 150;
    const cy = 100;
    const frac = () => {
      const t = firstTile();
      const g = (a: string) => Number(t.getAttribute(a));
      return { fx: (cx - g("x")) / g("width"), fy: (cy - g("y")) / g("height"), w: g("width") };
    };
    const a = frac();
    wheel(canvas(), { deltaY: -100, clientX: cx, clientY: cy });
    await waitFor(() => expect(frac().w).toBeGreaterThan(a.w));
    const b = frac();
    expect(b.fx).toBeCloseTo(a.fx, 2);
    expect(b.fy).toBeCloseTo(a.fy, 2);
  });

  it("AC-9 the footer says how: click the map, then scroll", async () => {
    await ready();
    const hint = screen.getByText(/click the map/i);
    expect(hint.textContent).toMatch(/scroll/i);
    expect(hint.textContent).toMatch(/zoom/i);
  });
});

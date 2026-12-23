// Shared setup of the rover map tests of stage 25 (AC-28..AC-30): both maps ("route" and "Photos near a point") over
// the mocked API, a planet-wide `mars.json`, and what a visitor can read off the drawing (scale bar, tiles).
// Written from docs/proposals/stage-25-whole-mars.md; nothing here reads the implementation.
import { fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { expect } from "vitest";
import { App } from "../src/App";
import type { Traverse, Waypoint } from "../src/api/types";
import { curiosity, mockApi, page, perseverance, photo, spirit } from "./helpers";
import { fakeLayout, marsManifest } from "./mars-helpers";
import { makeManifest } from "./fixtures/basemap/manifest";

export type RoverId = "curiosity" | "perseverance";
export type Mode = "route" | "near";
export const ROVER_IDS: RoverId[] = ["curiosity", "perseverance"];
export const MODES: Mode[] = ["route", "near"];

/** Width and height of the map on a 375 px phone and on a 1280 px desktop (approximately). */
export const SIZES: [number, number, number][] = [
  [375, 343, 420],
  [1280, 856, 560],
];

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

/** The last stop is far (0.05 degrees and more) from the centre of the route: the two cannot be confused. */
export const STOPS: Record<RoverId, Waypoint[]> = {
  curiosity: [
    wp(10, 137.3, -4.54),
    wp(20, 137.32, -4.55),
    wp(30, 137.34, -4.57),
    wp(40, 137.44, -4.66),
  ],
  perseverance: [
    wp(10, 77.2, 18.62),
    wp(20, 77.22, 18.6),
    wp(30, 77.25, 18.58),
    wp(40, 77.36, 18.48),
  ],
};

export function routeCentre(rover: RoverId) {
  const mid = (v: number[]) => (Math.min(...v) + Math.max(...v)) / 2;
  return { lat: mid(STOPS[rover].map((s) => s.lat)), lon: mid(STOPS[rover].map((s) => s.lon)) };
}

const traverseOf = (rover: RoverId): Traverse => {
  const s = STOPS[rover];
  return {
    type: "FeatureCollection",
    rover,
    available: true,
    updated_at: "2026-12-17T10:00:00Z",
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

export const canvasOf = (mode: Mode) =>
  document.querySelector<HTMLElement>(
    `[data-testid=${mode === "route" ? "route" : "near"}-map-canvas]`,
  )!;

/** Opens the map with a given size of the drawing area and waits for the route and the `mars` tiles. */
export async function openMap(rover: RoverId, mode: Mode, w = 856, h = 560) {
  fakeLayout(w, h);
  // the /mars screen (where "Whole Mars" leads) asks for the position of the other rover too
  const other: RoverId = rover === "curiosity" ? "perseverance" : "curiosity";
  mockApi({
    "/api/v2/rovers": { items: [perseverance, curiosity, spirit] },
    [`/api/v2/rovers/${other}/location`]: {
      rover: other,
      available: true,
      updated_at: "2026-12-17T10:00:00Z",
      source_max_sol: 40,
      items: [STOPS[other].at(-1)!],
    },
    [`/api/v2/rovers/${rover}/traverse`]: traverseOf(rover),
    [`/api/v2/rovers/${rover}/location`]: (url: URL) => ({
      rover,
      available: true,
      updated_at: "2026-12-17T10:00:00Z",
      source_max_sol: 40,
      items: url.searchParams.get("latest") === "true" ? [STOPS[rover].at(-1)!] : STOPS[rover],
    }),
    "/api/v2/photos": page([photo(7)], 1),
    [`/tiles/${rover}.json`]: makeManifest(rover),
    "/tiles/mars.json": marsManifest(),
  });
  const p = STOPS[rover][0]!;
  const query = mode === "near" ? `?near=${p.lat},${p.lon}&radius_km=0.2` : "";
  window.history.replaceState(null, "", `/rovers/${rover}/map${query}`);
  render(<App />);
  await waitFor(() => expect(canvasOf(mode)?.querySelector("path.route-base")).toBeTruthy());
  await waitFor(() =>
    expect(canvasOf(mode).querySelectorAll("g.basemap image").length).toBeGreaterThan(0),
  );
}

export const zoomIn = () => screen.getByRole("button", { name: "Zoom in" }) as HTMLButtonElement;
export const zoomOut = () => screen.getByRole("button", { name: "Zoom out" }) as HTMLButtonElement;

/** Presses a zoom button until it is disabled (at most 60 times: far more than the whole zoom range needs). */
export function pressToLimit(button: () => HTMLButtonElement) {
  for (let i = 0; i < 60 && !button().disabled; i++) fireEvent.click(button());
}

/** The scale bar as a visitor reads it: its length in km and its width in the units of the drawing. */
export function scaleOf(mode: Mode): { km: number; px: number } {
  const svg = canvasOf(mode).querySelector("svg")!;
  const label = svg.querySelector(".scale-text")!.textContent ?? "";
  const d = svg.querySelector(".scale-line")!.getAttribute("d") ?? "";
  const end = /H(-?[\d.]+)/.exec(d)![1];
  const start = /^M(-?[\d.]+)/.exec(d)![1];
  return { km: parseFloat(label.replace(/,/g, "")), px: Number(end) - Number(start) };
}

/** Width of the visible map in km, by the scale bar. */
export const viewKm = (mode: Mode, width: number) => {
  const s = scaleOf(mode);
  return (s.km * width) / s.px;
};

/** Points of a grid over the drawing area (corners included) that no `mars` tile covers. */
export function uncovered(mode: Mode, w: number, h: number): string[] {
  const rects = [...canvasOf(mode).querySelectorAll("g.basemap image")]
    .filter((e) => (e.getAttribute("href") ?? "").includes("/mars/"))
    .map((e) => {
      const n = (a: string) => Number(e.getAttribute(a));
      return { x: n("x"), y: n("y"), r: n("x") + n("width"), b: n("y") + n("height") };
    });
  const holes: string[] = [];
  for (let i = 0; i <= 10; i++) {
    for (let j = 0; j <= 10; j++) {
      const x = (w * i) / 10;
      const y = (h * j) / 10;
      if (!rects.some((t) => x >= t.x && x <= t.r && y >= t.y && y <= t.b)) holes.push(`${x},${y}`);
    }
  }
  return holes;
}

/** Every "Whole Mars" link on the screen as a parsed URL (there is at least one). */
export async function wholeMarsUrls(): Promise<URL[]> {
  const links = await screen.findAllByRole("link", { name: /whole mars/i });
  return links.map((a) => new URL(a.getAttribute("href") ?? "", "http://localhost"));
}

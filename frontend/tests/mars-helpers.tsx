// Shared setup of the /mars tests (stage 25): the mocked API, a `mars.json` with a realistic layout (coarse levels cover
// the planet, the fine ones only the belt of the 24 m mosaic), the size of the map in jsdom, the address of the screen.
// Written from docs/proposals/stage-25-whole-mars.md; nothing here reads the implementation.
import { act, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { expect, vi } from "vitest";
import { App } from "../src/App";
import type { Waypoint } from "../src/api/types";
import { bandHeight, nCols, nRows } from "../src/lib/globalGrid";
import { curiosity, ingenuity, mockApi, perseverance, spirit } from "./helpers";
import {
  CTX_CREDIT,
  THEMIS_CREDIT,
  globalLevel,
  makeGlobalManifest,
  type GlobalManifestJson,
  type Rows,
} from "./fixtures/basemap/global";

export { CTX_CREDIT, THEMIS_CREDIT };

export const KEY = "solindex.map.basemap";

export const opportunity = {
  ...spirit,
  id: "opportunity",
  name: "Opportunity",
  landing_date: "2004-01-25",
  end_date: "2018-06-12",
  max_sol: 5111,
  max_date: "2018-02-13",
};
export const ROVERS = [perseverance, curiosity, spirit, opportunity, ingenuity];

export const POS = {
  curiosity: { lat: -4.702, lon: 137.364 },
  perseverance: { lat: 18.466, lon: 77.402 },
};

const stop = (sol: number, lat: number, lon: number): Waypoint => ({
  sol,
  site: 1,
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

export const locationOf = (id: "curiosity" | "perseverance") => ({
  rover: id,
  available: true,
  updated_at: "2026-12-17T10:00:00Z",
  source_max_sol: id === "curiosity" ? 5066 : 2031,
  items: [stop(id === "curiosity" ? 5066 : 2031, POS[id].lat, POS[id].lon)],
});

/** Existing tiles: levels 0..5 cover the planet, levels 6..8 only latitudes -40..40 (like the real layer). */
export function marsManifest(over: Partial<GlobalManifestJson> = {}): GlobalManifestJson {
  const levels = [];
  for (let z = 0; z <= 8; z++) {
    const rows: Rows = {};
    const bh = bandHeight(z);
    for (let y = 0; y < nRows(z); y++) {
      const top = 90 - y * bh;
      const bottom = top - bh;
      if (z >= 6 && (top < -40 || bottom > 40)) continue;
      rows[String(y)] = [[0, nCols(z, y) - 1]];
    }
    levels.push(globalLevel(z, rows));
  }
  return makeGlobalManifest({ levels, ...over });
}

export const tileExists = (m: GlobalManifestJson, href: string): boolean => {
  const hit = /\/tiles\/(.+)\/(\d+)\/(\d+)\/(\d+)\.webp$/.exec(href);
  if (!hit || hit[1] !== m.base) return false;
  const [z, x, y] = [Number(hit[2]), Number(hit[3]), Number(hit[4])];
  const lv = m.levels.find((l) => l.z === z);
  return !!lv?.rows[String(y)]?.some(([a, b]) => x >= a && x <= b);
};

type Handler = Parameters<typeof mockApi>[0][string];
export const notFound: Handler = () => new Response("Not found", { status: 404 });
export const serverError: Handler = () => new Response("boom", { status: 500 });
export const networkDown: Handler = () => {
  throw new TypeError("Failed to fetch");
};

export interface Opts {
  rovers?: Handler;
  curiosity?: Handler;
  perseverance?: Handler;
  mars?: Handler;
  /** Size of the map in jsdom (it has no layout). */
  size?: [number, number];
  /** localStorage value of the shared "Basemap" choice. */
  basemap?: "off";
  /** A screen of at most 640 px (`matchMedia` answers yes to max-width queries). */
  phone?: boolean;
  /** Width in px of the coordinate readout (bottom right corner, 8 px from the edges). */
  readout?: number;
}

/** jsdom has no `matchMedia`; without it the screen is a wide one. */
function fakeMedia(phone: boolean) {
  const w = window as { matchMedia?: (q: string) => MediaQueryList };
  if (!phone) {
    delete w.matchMedia;
    return;
  }
  w.matchMedia = (query) =>
    ({
      matches: /max-width/.test(query),
      media: query,
      addEventListener() {},
      removeEventListener() {},
      addListener() {},
      removeListener() {},
    }) as unknown as MediaQueryList;
}

/** Map size on a 375 px phone. */
export const PHONE: [number, number] = [343, 308];

/** Give every element a box: the map reads its size from `getBoundingClientRect`. */
export function fakeLayout(w: number, h: number) {
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
    () =>
      ({
        x: 0,
        y: 0,
        left: 0,
        top: 0,
        right: w,
        bottom: h,
        width: w,
        height: h,
        toJSON: () => ({}),
      }) as DOMRect,
  );
}

/** As `fakeLayout`, but the coordinate readout has its own box: `rw` px wide in the bottom right corner. */
function fakeReadout(w: number, h: number, rw: number) {
  const isReadout = (el: Element) => el.getAttribute("data-testid") === "coord-readout";
  const rect = (x: number, y: number, width: number, height: number) =>
    ({
      x,
      y,
      left: x,
      top: y,
      right: x + width,
      bottom: y + height,
      width,
      height,
      toJSON: () => ({}),
    }) as DOMRect;
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    return isReadout(this) ? rect(w - 8 - rw, h - 32, rw, 24) : rect(0, 0, w, h);
  });
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return isReadout(this) ? rw : w;
  });
  vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return isReadout(this) ? w - 8 - rw : 0;
  });
}

export function openMars(path = "/mars", o: Opts = {}) {
  const [w, h] = o.size ?? [1280, 560];
  if (o.readout === undefined) fakeLayout(w, h);
  else fakeReadout(w, h, o.readout);
  fakeMedia(o.phone ?? false);
  if (o.basemap) window.localStorage.setItem(KEY, o.basemap);
  else window.localStorage.removeItem(KEY);
  const m = mockApi({
    "/api/v2/rovers": o.rovers ?? { items: ROVERS },
    "/api/v2/rovers/curiosity/location": o.curiosity ?? (() => locationOf("curiosity")),
    "/api/v2/rovers/perseverance/location": o.perseverance ?? (() => locationOf("perseverance")),
    "/tiles/mars.json": o.mars ?? marsManifest(),
  });
  window.history.replaceState(null, "", path);
  const err = vi.spyOn(console, "error");
  const out = render(<App />);
  return { ...m, err, ...out };
}

export const settle = async () => {
  await act(async () => {});
  await act(async () => {});
};

/** Both `location` answers (or failures) have arrived and the screen has drawn them. */
export async function loaded(calls: URL[]) {
  await waitFor(() => expect(calls.filter((c) => c.pathname.endsWith("/location")).length).toBe(2));
  await settle();
}
export const mapEl = () => screen.getByRole("group", { name: /map of mars/i });
export const nameRe = (rover: string, kind: "current position" | "landing site") =>
  new RegExp(`${rover},? ${kind}`, "i");
export const markers = (rover: string, kind: "current position" | "landing site") =>
  screen.queryAllByRole("button", { name: nameRe(rover, kind), hidden: true });

/** Current view from the address: `lat`, `lon`, `z` (NaN when absent). */
export const view = () => {
  const p = new URLSearchParams(window.location.search);
  return {
    lat: Number(p.get("lat") ?? NaN),
    lon: Number(p.get("lon") ?? NaN),
    z: Number(p.get("z") ?? NaN),
  };
};

const hrefOf = (el: Element) => el.getAttribute("href") ?? el.getAttribute("xlink:href") ?? "";
export const tileImages = () =>
  [...document.querySelectorAll("svg image")].filter((e) => hrefOf(e).startsWith("/tiles/"));
export const tileHrefs = () => tileImages().map(hrefOf);
/** Sublayers of `mars`, bottom first (as drawn: the coarse underlay, then the chosen level). */
export const sublayers = () =>
  [...document.querySelectorAll('[data-layer="mars"]')].map((g) => [
    ...g.querySelectorAll("image"),
  ]);
export const zOf = (href: string) => Number(/\/mars\/(\d+)\//.exec(href)?.[1] ?? NaN);

/** x of an `<image>` in map pixels, counting `translate(...)` of its ancestors. */
export function boxOf(el: Element) {
  let dx = 0;
  let dy = 0;
  for (let n: Element | null = el; n && n.tagName.toLowerCase() !== "svg"; n = n.parentElement) {
    const t = /translate\(\s*(-?[\d.e+-]+)[ ,]+(-?[\d.e+-]+)?\s*\)/.exec(
      n.getAttribute("transform") ?? "",
    );
    if (t) {
      dx += Number(t[1]);
      dy += Number(t[2] ?? 0);
    }
  }
  const n = (a: string) => Number(el.getAttribute(a) ?? 0);
  return { x: n("x") + dx, y: n("y") + dy, w: n("width"), h: n("height") };
}

export const keyOn = (el: Element, key: string, times = 1) => {
  for (let i = 0; i < times; i++) fireEvent.keyDown(el, { key });
};

/** One-finger or mouse drag on an element by (dx, dy) pixels. */
export function drag(el: Element, dx: number, dy: number, from = { x: 600, y: 280 }) {
  for (const k of ["setPointerCapture", "releasePointerCapture"] as const) {
    (el as unknown as Record<string, unknown>)[k] = vi.fn();
  }
  fireEvent.pointerDown(el, {
    pointerId: 1,
    pointerType: "mouse",
    button: 0,
    buttons: 1,
    clientX: from.x,
    clientY: from.y,
  });
  fireEvent.pointerMove(el, {
    pointerId: 1,
    pointerType: "mouse",
    buttons: 1,
    clientX: from.x + dx,
    clientY: from.y + dy,
  });
  fireEvent.pointerUp(el, {
    pointerId: 1,
    pointerType: "mouse",
    clientX: from.x + dx,
    clientY: from.y + dy,
  });
}

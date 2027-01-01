// Orbital-imagery basemap under the route map: layer description (manifest), level choice and
// the tiles that cover a view. Pure functions; tiles are static files of our own host (`/tiles/`).
import {
  bandHeight,
  globalTileBounds,
  mPerPx as gridMPerPx,
  nCols,
  nRows,
  tileWidthDeg,
  TILE_PX,
  Z_MAX,
  type GridParams,
} from "./globalGrid";
import type { View } from "./mapgeo";

export interface BasemapLevel {
  z: number;
  m_per_px: number;
  /** Degrees of latitude per pixel (and of longitude per pixel times cos(lat_ref)). */
  dlat: number;
  dlon: number;
  /** Row `y` -> inclusive column ranges `[x_from, x_to]` of existing tiles. */
  rows: Record<string, [number, number][]>;
}

export interface Basemap {
  rover: string;
  base: string;
  tilePx: number;
  origin: { lon: number; lat: number };
  levels: BasemapLevel[];
  credit: string;
  /** Width of the imagery in degrees of longitude (always set by `parseManifest`). */
  lonSpan?: number;
}

export interface TileRef {
  z: number;
  x: number;
  y: number;
}

/** Most tiles one level draws; a normal view needs under ten. */
const MAX_TILES = 48;
/** Sanity limits for a manifest we do not control (a tampered one must not freeze the tab). */
const MIN_DEG_PER_PX = 1e-7; // z7 is about 8.4e-6
const M_PER_DEG = 59274; // metres per degree of latitude on Mars
const MAX_SPAN = 10_000; // widest row range, and the highest row index is 10x that
const MAX_TILES_TOTAL = 100_000;
const MAX_ITER = 200; // tiles per axis scanned for one view
const WINDOW = 32; // global layer: tiles per axis around the view centre that are ever listed
const BASE_RE = /^v[0-9]+\/[a-z]+$/;
const ABSOLUTE_RE = /^\s*([a-z][a-z0-9+.-]*:)?\/\//i;

const isObj = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);
const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/** Validate a layer description; any deviation returns null (the map then has no basemap). */
export function parseManifest(json: unknown, rover: string): Basemap | null {
  if (!isObj(json)) return null;
  const { format, base, tile_px, ext, origin, levels, credit } = json;
  if (format !== 1 || json.rover !== rover || tile_px !== 512 || ext !== "webp") return null;
  if (typeof base !== "string" || !BASE_RE.test(base) || ABSOLUTE_RE.test(base)) return null;
  if (typeof credit !== "string" || credit.trim() === "" || ABSOLUTE_RE.test(credit)) return null;
  if (!isNum(json.lat_ref)) return null;
  if (!isObj(origin) || !isNum(origin.lon) || !isNum(origin.lat)) return null;
  if (!Array.isArray(levels) || levels.length === 0) return null;
  const out: BasemapLevel[] = [];
  let total = 0;
  const seen = new Set<number>();
  for (const l of levels) {
    if (!isObj(l) || !isNum(l.z) || !Number.isInteger(l.z) || l.z < 0 || l.z > 12) return null;
    if (seen.has(l.z)) return null;
    seen.add(l.z);
    if (!isNum(l.m_per_px) || !isNum(l.dlat) || !isNum(l.dlon)) return null;
    if (l.m_per_px <= 0 || l.dlat < MIN_DEG_PER_PX || l.dlon < MIN_DEG_PER_PX) return null;
    // dlat is the pixel size in degrees of latitude; it must agree with the metric size.
    const ratio = (l.dlat * M_PER_DEG) / l.m_per_px;
    if (!(ratio > 0.5 && ratio < 2)) return null;
    if (!isObj(l.rows)) return null;
    const rows: BasemapLevel["rows"] = {};
    for (const [y, ranges] of Object.entries(l.rows)) {
      if (!/^\d+$/.test(y) || !Array.isArray(ranges)) return null;
      const rs: [number, number][] = [];
      for (const r of ranges) {
        if (!Array.isArray(r) || r.length !== 2) return null;
        const [a, b] = r as unknown[];
        if (!Number.isInteger(a) || !Number.isInteger(b)) return null;
        const from = a as number;
        const to = b as number;
        if (from < 0 || from > to || to - from >= MAX_SPAN) return null;
        total += to - from + 1;
        if (total > MAX_TILES_TOTAL) return null;
        rs.push([from, to]);
      }
      if (Number(y) > MAX_SPAN * 10) return null;
      rows[y] = rs;
    }
    out.push({ z: l.z, m_per_px: l.m_per_px, dlat: l.dlat, dlon: l.dlon, rows });
  }
  out.sort((a, b) => a.z - b.z);
  return {
    rover,
    base,
    tilePx: 512,
    origin: { lon: origin.lon, lat: origin.lat },
    levels: out,
    credit: credit.trim(),
    lonSpan: lonSpanOf(json.coverage, out[out.length - 1]!),
  };
}

/** `coverage` of the manifest; without a usable one, the columns of the finest level. */
function lonSpanOf(coverage: unknown, finest: BasemapLevel): number {
  if (isObj(coverage) && isNum(coverage.min_lon) && isNum(coverage.max_lon)) {
    const span = coverage.max_lon - coverage.min_lon;
    if (span > 0) return span;
  }
  const ranges = Object.values(finest.rows).flat();
  if (ranges.length === 0) return 0;
  const from = ranges.reduce((a, [x]) => Math.min(a, x), Infinity);
  const to = ranges.reduce((a, [, x]) => Math.max(a, x), -Infinity);
  return (to - from + 1) * 512 * finest.dlon;
}

export const levelOf = (m: Basemap, z: number): BasemapLevel | undefined =>
  m.levels.find((l) => l.z === z);

/**
 * The level for a view: the coarsest one whose pixel is at most 1.5 times the screen pixel
 * (`dpr` counts up to 2). Deeper than the finest level the finest is used (stretched).
 */
export function chooseLevel(m: Basemap, ppu: number, dpr: number): number {
  const step = 1 / (ppu * Math.min(Math.max(dpr, 1), 2));
  let best: BasemapLevel | null = null;
  for (const l of m.levels) {
    if (l.dlat <= 1.5 * step && (!best || l.dlat > best.dlat)) best = l;
  }
  if (best) return best.z;
  return m.levels.reduce((a, l) => (l.dlat < a.dlat ? l : a)).z;
}

/** Tiles of level `z` (existing in `rows`) that touch the view widened by `margin` px. */
export function visibleTiles(
  m: Basemap,
  z: number,
  view: View,
  kx: number,
  margin = 64,
  maxTiles = MAX_TILES,
): TileRef[] {
  const lv = levelOf(m, z);
  if (!lv) return [];
  const { W, H, ppu, cx, cy } = view;
  const lonMin = ((-margin - W / 2) / ppu + cx) / kx;
  const lonMax = ((W + margin - W / 2) / ppu + cx) / kx;
  const latMax = -((-margin - H / 2) / ppu + cy);
  const latMin = -((H + margin - H / 2) / ppu + cy);
  const tx = m.tilePx * lv.dlon;
  const ty = m.tilePx * lv.dlat;
  const x0 = Math.floor((lonMin - m.origin.lon) / tx);
  const x1 = Math.floor((lonMax - m.origin.lon) / tx);
  const y0 = Math.floor((m.origin.lat - latMax) / ty);
  const y1 = Math.floor((m.origin.lat - latMin) / ty);
  if (![x0, x1, y0, y1].every(Number.isFinite)) return [];
  const out: TileRef[] = [];
  const yEnd = Math.min(y1, Math.max(y0, 0) + MAX_ITER);
  for (let y = Math.max(y0, 0); y <= yEnd; y++) {
    const ranges = lv.rows[String(y)];
    if (!ranges) continue;
    for (const [a, b] of ranges) {
      const xs = Math.max(a, x0);
      const xe = Math.min(b, x1, xs + MAX_ITER);
      for (let x = xs; x <= xe; x++) out.push({ z, x, y });
    }
  }
  if (out.length <= maxTiles) return out;
  // Absurd zoom-out: keep the tiles nearest to the view centre.
  const mx = (x0 + x1) / 2;
  const my = (y0 + y1) / 2;
  const d = (t: TileRef) => (t.x - mx) ** 2 + (t.y - my) ** 2;
  return out.sort((a, b) => d(a) - d(b)).slice(0, maxTiles);
}

/** Corners of a tile in degrees: west/east longitude, north/south latitude. */
export function tileBounds(m: Basemap, z: number, x: number, y: number) {
  const lv = levelOf(m, z)!;
  const tx = m.tilePx * lv.dlon;
  const ty = m.tilePx * lv.dlat;
  return {
    west: m.origin.lon + x * tx,
    east: m.origin.lon + (x + 1) * tx,
    north: m.origin.lat - y * ty,
    south: m.origin.lat - (y + 1) * ty,
  };
}

export const tileHref = (m: Basemap, z: number, x: number, y: number): string =>
  `/tiles/${m.base}/${z}/${x}/${y}.webp`;

/** Fetch and validate the layer description; every failure (404, network, bad JSON) is null. */
export async function loadBasemap(rover: string, signal?: AbortSignal): Promise<Basemap | null> {
  try {
    const res = await fetch(`/tiles/${rover}.json`, { signal });
    if (!res.ok) return null;
    return parseManifest(await res.json(), rover);
  } catch {
    return null;
  }
}

// ---------- global layer `mars` (stage 24): format 2, one planet-wide grid ----------

export interface GlobalLevel {
  z: number;
  m_per_px: number;
  /** Band row `y` -> inclusive column ranges `[x_from, x_to]` of existing tiles. */
  rows: Record<string, [number, number][]>;
}

export interface GlobalCredit {
  text: string;
  /** Latitude range `[south, north]` the text applies to (the whole planet when omitted). */
  lat: [number, number];
  min_m_per_px?: number;
  max_m_per_px?: number;
}

export interface GlobalBasemap {
  layer: "mars";
  base: string;
  grid: GridParams;
  levels: GlobalLevel[];
  credit: GlobalCredit[];
}

/** Limits for a description we do not control. */
export const MAX_GLOBAL_RANGES = 200_000;
/** Largest description text accepted by the loader (the published one is under 2 MB). */
export const MAX_GLOBAL_BYTES = 2 * 1024 * 1024;
const MAX_GLOBAL_CREDITS = 8;
/** Underlay (two levels coarser) draws few tiles: it only fills while the fine ones load. */
export const UNDER_MAX_TILES = 16;
const GLOBAL_BASE_RE = /^v[0-9]+\/mars$/;

const isInt = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v);

/** Validate the `mars` layer description; any deviation returns null (no global layer). */
export function parseGlobalManifest(json: unknown): GlobalBasemap | null {
  if (!isObj(json)) return null;
  const { format, layer, base, tile_px, ext, grid, levels, credit } = json;
  if (format !== 2 || layer !== "mars" || tile_px !== TILE_PX || ext !== "webp") return null;
  if (typeof base !== "string" || !GLOBAL_BASE_RE.test(base)) return null;
  if (!isObj(grid) || !isObj(grid.origin)) return null;
  if (!isNum(grid.m_per_deg) || grid.m_per_deg < 50_000 || grid.m_per_deg > 70_000) return null;
  if (grid.band_rows !== TILE_PX) return null;
  if (!isNum(grid.max_ref_lat) || grid.max_ref_lat <= 0 || grid.max_ref_lat >= 90) return null;
  if (grid.origin.lon !== 0 || grid.origin.lat !== 90) return null;
  const g: GridParams = {
    mPerDeg: grid.m_per_deg,
    bandRows: grid.band_rows,
    maxRefLat: grid.max_ref_lat,
  };
  if (!Array.isArray(levels) || levels.length === 0) return null;
  if (!Array.isArray(credit) || credit.length === 0 || credit.length > MAX_GLOBAL_CREDITS) {
    return null;
  }
  const outCredit: GlobalCredit[] = [];
  for (const c of credit) {
    if (!isObj(c) || typeof c.text !== "string" || c.text.trim() === "") return null;
    if (ABSOLUTE_RE.test(c.text)) return null;
    let lat: [number, number] = [-90, 90];
    if (c.lat !== undefined) {
      if (!Array.isArray(c.lat) || c.lat.length !== 2) return null;
      const [a, b] = c.lat as unknown[];
      if (!isNum(a) || !isNum(b)) return null;
      lat = [Math.min(a, b), Math.max(a, b)];
    }
    const entry: GlobalCredit = { text: c.text.trim(), lat };
    for (const k of ["min_m_per_px", "max_m_per_px"] as const) {
      if (c[k] === undefined) continue;
      if (!isNum(c[k]) || c[k] <= 0) return null;
      entry[k] = c[k];
    }
    outCredit.push(entry);
  }
  const out: GlobalLevel[] = [];
  const seen = new Set<number>();
  let ranges = 0;
  for (const l of levels) {
    if (!isObj(l) || !isInt(l.z) || l.z < 0 || l.z > Z_MAX || seen.has(l.z)) return null;
    seen.add(l.z);
    if (!isNum(l.m_per_px) || Math.abs(l.m_per_px / gridMPerPx(l.z) - 1) > 1e-9) return null;
    if (!isObj(l.rows)) return null;
    const rowsN = nRows(l.z, g);
    const rows: GlobalLevel["rows"] = {};
    for (const [y, rs] of Object.entries(l.rows)) {
      if (!/^\d+$/.test(y) || !Array.isArray(rs) || Number(y) >= rowsN) return null;
      const cols = nCols(l.z, Number(y), g);
      const list: [number, number][] = [];
      for (const r of rs) {
        if (!Array.isArray(r) || r.length !== 2 || !isInt(r[0]) || !isInt(r[1])) return null;
        if (r[0] < 0 || r[0] > r[1] || r[1] >= cols) return null;
        if (++ranges > MAX_GLOBAL_RANGES) return null;
        list.push([r[0], r[1]]);
      }
      rows[y] = list;
    }
    out.push({ z: l.z, m_per_px: l.m_per_px, rows });
  }
  out.sort((a, b) => a.z - b.z);
  return { layer: "mars", base, grid: g, levels: out, credit: outCredit };
}

export const globalLevelOf = (m: GlobalBasemap, z: number): GlobalLevel | undefined =>
  m.levels.find((l) => l.z === z);

/** Same rule as `chooseLevel`: the coarsest level whose pixel is at most 1.5 screen pixels. */
export function chooseGlobalLevel(m: GlobalBasemap, ppu: number, dpr: number): number {
  const step = 1 / (ppu * Math.min(Math.max(dpr, 1), 2));
  let best: GlobalLevel | null = null;
  for (const l of m.levels) {
    const d = l.m_per_px / m.grid.mPerDeg;
    if (d <= 1.5 * step && (!best || l.m_per_px > best.m_per_px)) best = l;
  }
  if (best) return best.z;
  return m.levels.reduce((a, l) => (l.m_per_px < a.m_per_px ? l : a)).z;
}

function tilesOfLevel(
  m: GlobalBasemap,
  lv: GlobalLevel,
  view: View,
  kx: number,
  margin: number,
  maxTiles: number,
): TileRef[] {
  const { W, H, ppu, cx, cy } = view;
  const g = m.grid;
  const lonMin = ((-margin - W / 2) / ppu + cx) / kx;
  const lonMax = ((W + margin - W / 2) / ppu + cx) / kx;
  const latMax = -((-margin - H / 2) / ppu + cy);
  const latMin = -((H + margin - H / 2) / ppu + cy);
  if (![lonMin, lonMax, latMax, latMin].every(Number.isFinite)) return [];
  const bh = bandHeight(lv.z, g);
  const last = nRows(lv.z, g) - 1;
  const cLon = (lonMin + lonMax) / 2;
  const cLat = (latMin + latMax) / 2;
  // An absurdly wide view is cut to a window around its centre before any tile is listed.
  const yc = Math.floor((90 - cLat) / bh);
  const y0 = Math.max(Math.floor((90 - latMax) / bh), yc - WINDOW, 0);
  const y1 = Math.min(Math.floor((90 - latMin) / bh), yc + WINDOW, last);
  const found: { t: TileRef; d: number }[] = [];
  for (let y = y0; y <= y1; y++) {
    const ranges = lv.rows[String(y)];
    if (!ranges) continue;
    const tw = tileWidthDeg(lv.z, y, g);
    const xc = Math.floor(cLon / tw);
    const x0 = Math.max(Math.floor(lonMin / tw), xc - WINDOW);
    const x1 = Math.min(Math.floor(lonMax / tw), xc + WINDOW);
    for (const [a, b] of ranges) {
      const xe = Math.min(b, x1);
      for (let x = Math.max(a, x0); x <= xe; x++) {
        // Distance of the tile centre from the view centre, in tiles.
        found.push({ t: { z: lv.z, x, y }, d: (x - xc) ** 2 + (y - yc) ** 2 });
      }
    }
  }
  if (found.length > maxTiles) {
    found.sort((p, q) => p.d - q.d);
    found.length = maxTiles;
  }
  return found.map((f) => f.t);
}

/**
 * Tiles to draw for level `z` over the view widened by `margin` px. Where the level has no tile
 * in the view (e.g. latitudes beyond the 24 m belt) the nearest coarser level that has some is used
 * instead, so nothing is requested for tiles that do not exist. Each tile carries its own `z`.
 */
export function visibleGlobalTiles(
  m: GlobalBasemap,
  z: number,
  view: View,
  kx: number,
  margin = 64,
  maxTiles = MAX_TILES,
): TileRef[] {
  const lower = m.levels.filter((l) => l.z <= z).sort((a, b) => b.z - a.z);
  for (const lv of lower) {
    const t = tilesOfLevel(m, lv, view, kx, margin, maxTiles);
    if (t.length > 0) return t;
  }
  return [];
}

export const globalTileHref = (m: GlobalBasemap, z: number, x: number, y: number): string =>
  `/tiles/${m.base}/${z}/${x}/${y}.webp`;

/** Credits of the global layer that apply to the shown levels `zs` and the latitudes of the view. */
export function globalCredits(m: GlobalBasemap, view: View, zs: readonly number[]): string[] {
  if (zs.length === 0) return [];
  const { H, ppu, cy } = view;
  const latMax = -((0 - H / 2) / ppu + cy);
  const latMin = -((H - H / 2) / ppu + cy);
  const mpps = zs.map(gridMPerPx);
  // A credit applies while the view crosses its latitude band and, if it sets a scale range, a shown level is in it.
  return m.credit
    .filter(
      (c) =>
        c.lat[0] <= latMax &&
        c.lat[1] >= latMin &&
        mpps.some((v) => v >= (c.min_m_per_px ?? 0) && v <= (c.max_m_per_px ?? Infinity)),
    )
    .map((c) => c.text);
}

/** Fetch and validate `mars.json`; every failure (404, network, bad or huge JSON) is null. */
export async function loadGlobalBasemap(signal?: AbortSignal): Promise<GlobalBasemap | null> {
  try {
    const res = await fetch("/tiles/mars.json", { signal });
    if (!res.ok) return null;
    const declared = Number(res.headers.get("content-length"));
    if (declared > MAX_GLOBAL_BYTES) return null;
    const buf = await res.arrayBuffer();
    if (buf.byteLength > MAX_GLOBAL_BYTES) return null;
    return parseGlobalManifest(JSON.parse(new TextDecoder().decode(buf)));
  } catch {
    return null;
  }
}

// ---------- both layers of a map: what is drawn and which credit lines go with it ----------

export interface BasemapPlan {
  /** Sublayers of `mars`, bottom first (the coarse underlay, then the chosen level). */
  mars: TileRef[][];
  /** Sublayers of the rover layer, bottom first. */
  rover: TileRef[][];
  /** Credit lines of the layers whose tiles are on screen, rover first. */
  credits: string[];
}

/** Credit lines of every loaded layer description (rover first, then `mars`), independent of the view. */
export function loadedCredits(rover: Basemap | null, globalMap: GlobalBasemap | null): string[] {
  return [
    ...(rover ? [rover.credit] : []),
    ...(globalMap ? globalMap.credit.map((c) => c.text) : []),
  ];
}

/** The tiles of both layers for a view; `mars` goes under the rover layer. */
export function planBasemap(
  rover: Basemap | null,
  globalMap: GlobalBasemap | null,
  view: View,
  kx: number,
  dpr: number,
): BasemapPlan {
  const plan: BasemapPlan = { mars: [], rover: [], credits: [] };
  // A rover layer narrower than a quarter of the map is only a blot on the planet layer: not drawn.
  if (rover && !(globalMap && (rover.lonSpan ?? Infinity) * kx * view.ppu < view.W / 4)) {
    const z = chooseLevel(rover, view.ppu, dpr);
    if (levelOf(rover, z - 2))
      plan.rover.push(visibleTiles(rover, z - 2, view, kx, 64, UNDER_MAX_TILES));
    plan.rover.push(visibleTiles(rover, z, view, kx));
  }
  let marsTop: TileRef[] = [];
  if (globalMap) {
    const z = chooseGlobalLevel(globalMap, view.ppu, dpr);
    marsTop = visibleGlobalTiles(globalMap, z, view, kx);
    const shown = new Set(marsTop.map((t) => `${t.z}/${t.x}/${t.y}`));
    const under = z >= 2 ? visibleGlobalTiles(globalMap, z - 2, view, kx, 64, UNDER_MAX_TILES) : [];
    plan.mars.push(
      under.filter((t) => !shown.has(`${t.z}/${t.x}/${t.y}`)),
      marsTop,
    );
  }
  // Without the global layer the rover credit is always shown (as before).
  if (rover && (!globalMap || plan.rover.some((l) => l.length > 0)))
    plan.credits.push(rover.credit);
  if (globalMap && marsTop.length > 0) {
    plan.credits.push(...globalCredits(globalMap, view, [...new Set(marsTop.map((t) => t.z))]));
  }
  return plan;
}

// ---------- the whole-planet screen: copies of the world across 0/360 ----------

/** A tile of the copy `k` of the world: drawn `k * 360` degrees east of its grid position. */
export interface WrappedTile extends TileRef {
  k: number;
}

/** Tag the tiles of one copy of the world; the copy is part of the key of a drawn tile. */
export function wrapTiles(tiles: readonly TileRef[], k: number): WrappedTile[] {
  return tiles.map((t) => ({ ...t, k }));
}

/** The tiles of the whole-planet screen: `mars` sublayers (coarse underlay, then the chosen level) and the credits. */
export interface WrappedPlan {
  mars: WrappedTile[][];
  credits: string[];
}

/**
 * Tiles of `mars` for a view whose centre is at east longitude `eastLon` (0..360, any value is wrapped by
 * the caller): every copy of the world the view touches is planned on its own and merged, nearest to the
 * centre first, so that one sublayer stays within its limit however many copies there are.
 */
export function planGlobalWrapped(
  globalMap: GlobalBasemap,
  view: { W: number; H: number; ppu: number; lat: number },
  eastLon: number,
  kx: number,
  dpr: number,
  copies: readonly number[],
): WrappedPlan {
  const out: WrappedTile[][] = [[], []];
  const credits: string[] = [];
  for (const k of copies) {
    // In the frame of copy k the view is centred 360 * k degrees to the west.
    const v: View = {
      W: view.W,
      H: view.H,
      ppu: view.ppu,
      cx: (eastLon - 360 * k) * kx,
      cy: -view.lat,
    };
    const plan = planBasemap(null, globalMap, v, kx, dpr);
    plan.mars.forEach((tiles, i) => out[i]!.push(...wrapTiles(tiles, k)));
    for (const c of plan.credits) if (!credits.includes(c)) credits.push(c);
  }
  const g = globalMap.grid;
  const cap = [UNDER_MAX_TILES, MAX_TILES];
  const dist = (t: WrappedTile): number => {
    const b = globalTileBounds(t.z, t.y, t.x, g);
    const lon = (b.west + b.east) / 2 + 360 * t.k;
    const lat = (b.north + b.south) / 2;
    return ((lon - eastLon) * kx) ** 2 + (lat - view.lat) ** 2;
  };
  const sublayers = out.map((tiles, i) => {
    if (tiles.length <= cap[i]!) return tiles;
    return tiles
      .map((t) => ({ t, d: dist(t) }))
      .sort((a, b) => a.d - b.d)
      .slice(0, cap[i])
      .map((e) => e.t)
      .sort((a, b) => a.k - b.k); // column 0 of the next copy covers the overlap past 360
  });
  return { mars: sublayers, credits };
}

// Orbital-imagery basemap under the route map: layer description (manifest), level choice and
// the tiles that cover a view. Pure functions; tiles are static files of our own host (`/tiles/`).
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
  };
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
  if (out.length <= MAX_TILES) return out;
  // Absurd zoom-out: keep the tiles nearest to the view centre.
  const mx = (x0 + x1) / 2;
  const my = (y0 + y1) / 2;
  const d = (t: TileRef) => (t.x - mx) ** 2 + (t.y - my) ** 2;
  return out.sort((a, b) => d(a) - d(b)).slice(0, MAX_TILES);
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

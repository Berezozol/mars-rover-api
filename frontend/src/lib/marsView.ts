// View of the whole-Mars screen (`/mars`): address parameters, longitude wrap, zoom limits and the layout of
// rover markers. Pure functions, no DOM. Longitude is east-positive; the screen keeps it in -180..180 and the
// tile grid uses 0..360, so tiles and markers are drawn in copies of the world shifted by k * 360 degrees.
import { DEFAULT_GRID } from "./globalGrid";

/** The projection scale of the longitude never goes below cos 70 degrees. */
export const COS_LIMIT = Math.cos((70 * Math.PI) / 180);
/** Highest zoom: level z8 (24 m per pixel) magnified x2, i.e. 12 m per screen pixel. */
export const MAX_PPD = DEFAULT_GRID.mPerDeg / 12;
const BASE_M_PER_PX = 24;
const Z_REF = 8;

/** Map position: centre (latitude, longitude -180..180) and pixels per degree of latitude. */
export interface MarsPos {
  lat: number;
  lon: number;
  ppd: number;
}

// ---------- longitude ----------

/** Longitude in -180..180 (180 becomes -180). */
export const wrapLon = (lon: number): number => lon - 360 * Math.floor((lon + 180) / 360);

/** East longitude in 0..360 (the tile grid) from a longitude in any range. */
export const toEast360 = (lon: number): number => lon - 360 * Math.floor(lon / 360);

/**
 * The copies of the world (shift `k * 360` degrees, in the 0..360 frame) that a view from `lonMin` to
 * `lonMax` touches, in ascending order. A view across 0/360 gives two copies.
 */
export function worldCopies(lonMin: number, lonMax: number): number[] {
  if (!Number.isFinite(lonMin) || !Number.isFinite(lonMax)) return [0];
  const k0 = Math.floor(lonMin / 360);
  const k1 = Math.max(k0, Math.ceil(lonMax / 360) - 1);
  const out: number[] = [];
  for (let k = k0; k <= Math.min(k1, k0 + 4); k++) out.push(k);
  return out;
}

/** Longitude scale of the projection at latitude `lat`. */
export const kxAt = (lat: number): number => Math.max(Math.cos((lat * Math.PI) / 180), COS_LIMIT);

// ---------- address parameters ----------

export interface MarsQuery {
  lat?: number;
  lon?: number;
  /** Zoom as a tile level (-5..10, fractional; below 0 is coarser than level 0): the view where one screen pixel is one pixel of level `z`. */
  z?: number;
}

/** Range of `z` in the address: a phone shows the whole planet at about z = -3.3. */
const Z_MIN = -5;
const Z_MAX = 10;

const NUMBER_RE = /^-?\d+(\.\d+)?$/;

function number(raw: string | null, lo: number, hi: number): number | undefined {
  if (raw === null || !NUMBER_RE.test(raw)) return undefined;
  const v = Number(raw);
  return Number.isFinite(v) && v >= lo && v <= hi ? v : undefined;
}

/** `?lat=&lon=&z=` -> the parameters that are valid; the others are left out (the default view is used). */
export function parseMarsQuery(search: string): MarsQuery {
  const p = new URLSearchParams(search);
  const out: MarsQuery = {};
  const lat = number(p.get("lat"), -90, 90);
  const lon = number(p.get("lon"), -180, 180);
  const z = number(p.get("z"), Z_MIN, Z_MAX);
  if (lat !== undefined) out.lat = lat;
  if (lon !== undefined) out.lon = lon;
  if (z !== undefined) out.z = z;
  return out;
}

const trim = (v: number, digits: number): string => String(Number(v.toFixed(digits)));

/**
 * The address query (with `?`) of a view. `z` is the tile level under the view, kept in -5..10, with at
 * most two digits after the point.
 */
export function marsQuery(view: { lat: number; lon: number; z?: number | null }): string {
  const lat = Math.min(90, Math.max(-90, view.lat));
  const lon = wrapLon(view.lon);
  let q = `?lat=${trim(lat, 4)}&lon=${trim(lon, 4)}`;
  if (view.z !== undefined && view.z !== null && Number.isFinite(view.z)) {
    q += `&z=${trim(Math.min(Math.max(view.z, Z_MIN), Z_MAX), 2)}`;
  }
  return q;
}

/** Pixels per degree of latitude at which one screen pixel is one pixel of tile level `z`. */
export const ppdOfZ = (z: number, mPerDeg = DEFAULT_GRID.mPerDeg): number =>
  mPerDeg / (BASE_M_PER_PX * 2 ** (Z_REF - z));

/** The inverse of `ppdOfZ`. */
export const zOfPpd = (ppd: number, mPerDeg = DEFAULT_GRID.mPerDeg): number =>
  Z_REF + Math.log2((ppd * BASE_M_PER_PX) / mPerDeg);

// ---------- view geometry ----------

/** Lowest zoom: the whole planet fits the width of the map. */
export const minPpd = (W: number): number => (W > 0 ? W / 360 : 0);

/**
 * Default view: the whole planet by width. Phones: 210 degrees centred on 85°E, which holds the 44 x 44 hit
 * areas of all the landing sites (Meridiani at 5.5°W to Gusev at 175.5°E) on maps 326 px wide and up.
 */
export function defaultPos(W: number, phone: boolean): MarsPos {
  return phone
    ? { lat: 0, lon: 85, ppd: Math.max(W / 210, minPpd(W)) }
    : { lat: 0, lon: 100, ppd: minPpd(W) };
}

const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), hi);

/** Keep the position valid: zoom limits, longitude wrapped, the map edge never past a pole. */
export function clampPos(p: MarsPos, W: number, H: number): MarsPos {
  const ppd = clamp(Number.isFinite(p.ppd) ? p.ppd : MAX_PPD, minPpd(W) || 1e-6, MAX_PPD);
  const lim = Math.max(0, 90 - H / 2 / ppd);
  const lat = Number.isFinite(p.lat) ? clamp(p.lat, -lim, lim) : 0;
  return { lat, lon: Number.isFinite(p.lon) ? wrapLon(p.lon) : 0, ppd };
}

/** Pan by (dx, dy) screen pixels (the map follows the finger). */
export function panBy(p: MarsPos, dx: number, dy: number, W: number, H: number): MarsPos {
  const kx = kxAt(p.lat);
  return clampPos({ ...p, lon: p.lon - dx / (p.ppd * kx), lat: p.lat + dy / p.ppd }, W, H);
}

/** Zoom by factor `f` around the screen point (ax, ay): the point under it stays. */
export function zoomAround(
  p: MarsPos,
  f: number,
  ax: number,
  ay: number,
  W: number,
  H: number,
): MarsPos {
  const kx = kxAt(p.lat);
  const ppd = clamp(p.ppd * f, minPpd(W) || 1e-6, MAX_PPD);
  const lonA = p.lon + (ax - W / 2) / (p.ppd * kx);
  const latA = p.lat - (ay - H / 2) / p.ppd;
  return clampPos(
    { ppd, lon: lonA - (ax - W / 2) / (ppd * kx), lat: latA + (ay - H / 2) / ppd },
    W,
    H,
  );
}

/** Screen x of a longitude in the copy `k` of the world, for a map of width `W` centred on `pos`. */
export const screenX = (pos: MarsPos, W: number, lon: number, k = 0): number =>
  W / 2 + (lon + 360 * k - pos.lon) * pos.ppd * kxAt(pos.lat);

export const screenY = (pos: MarsPos, H: number, lat: number): number =>
  H / 2 - (lat - pos.lat) * pos.ppd;

// ---------- labels ----------

const trimTo = (v: number, digits: number) => String(Number(v.toFixed(digits)));
/** Grid / readout label of a latitude: `4.6°S`, `0°`. */
export const fmtLat = (v: number, digits = 1): string =>
  `${trimTo(Math.abs(v), digits)}°${v < 0 ? "S" : v > 0 ? "N" : ""}`;
/** Grid / readout label of a longitude in -180..180: `137.4°E`, `5.5°W`, `180°`. */
export function fmtLon(v: number, digits = 1): string {
  const w = wrapLon(v);
  return `${trimTo(Math.abs(w), digits)}°${Math.abs(w) === 180 || w === 0 ? "" : w < 0 ? "W" : "E"}`;
}

/** Round grid steps in degrees; the first one with at least `minPx` between lines is used. */
const GRID_STEPS = [
  0.0005, 0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 45, 90,
];
export const gridStep = (pxPerDeg: number, minPx: number): number =>
  GRID_STEPS.find((s) => s * pxPerDeg >= minPx) ?? 90;
/** Digits after the point that tell lines apart at step `s`. */
export const stepDigits = (s: number): number => (s >= 1 ? 0 : s >= 0.1 ? 1 : s >= 0.01 ? 2 : 3);

// ---------- marker layout ----------

export interface MarkerSpot {
  kind: "cur" | "land";
  /** Where the marker is drawn (may be moved aside from its true point), screen px. */
  x: number;
  y: number;
  /** Its true point. */
  tx: number;
  ty: number;
  moved: boolean;
}

export interface MarkerGroup {
  key: string;
  id: string;
  cur?: MarkerSpot;
  land: MarkerSpot;
  /** The group is part of a numbered cluster: its own markers are not drawn. */
  clustered: boolean;
}

export interface MarkerCluster {
  ids: string[];
  x: number;
  y: number;
}

/** Hit areas are 44 x 44: closer than this on both axes they overlap. */
const HIT = 44;
/** A "position + landing site" pair closer than this is drawn apart. */
const PAIR_APART = 56;

/**
 * Place the markers of several rovers (all in screen px, `cur` optional): a pair of one rover that is too
 * close is spread apart (a leader line shows the true point); rovers whose hit areas still overlap merge
 * into one numbered cluster.
 */
export function layoutMarkers(
  input: {
    key: string;
    id: string;
    cur?: { x: number; y: number };
    land: { x: number; y: number };
  }[],
): { groups: MarkerGroup[]; clusters: MarkerCluster[] } {
  const spot = (kind: "cur" | "land", p: { x: number; y: number }): MarkerSpot => ({
    kind,
    x: p.x,
    y: p.y,
    tx: p.x,
    ty: p.y,
    moved: false,
  });
  const groups: MarkerGroup[] = input.map((g) => ({
    key: g.key,
    id: g.id,
    cur: g.cur ? spot("cur", g.cur) : undefined,
    land: spot("land", g.land),
    clustered: false,
  }));
  const spots = (g: MarkerGroup) => (g.cur ? [g.cur, g.land] : [g.land]);

  // Spread a close pair away from the nearest foreign marker.
  for (const g of groups) {
    if (!g.cur || Math.hypot(g.cur.x - g.land.x, g.cur.y - g.land.y) >= PAIR_APART) continue;
    const others = groups.filter((o) => o !== g).flatMap(spots);
    let best: [number, number] = [24, -22];
    let bestScore = -1;
    for (const [dx, dy] of [
      [24, -22],
      [-24, 22],
      [24, 22],
      [-24, -22],
    ] as [number, number][]) {
      const pts = [
        { x: g.cur.tx + dx, y: g.cur.ty + dy },
        { x: g.land.tx - dx, y: g.land.ty - dy },
      ];
      const score = Math.min(
        999,
        ...others.flatMap((m) =>
          pts.map((p) => Math.max(Math.abs(m.x - p.x), Math.abs(m.y - p.y))),
        ),
      );
      if (score > bestScore) {
        bestScore = score;
        best = [dx, dy];
      }
    }
    g.cur.x += best[0];
    g.cur.y += best[1];
    g.land.x -= best[0];
    g.land.y -= best[1];
    g.cur.moved = g.land.moved = true;
  }

  // Merge rovers whose hit areas overlap.
  const root = groups.map((_, i) => i);
  const find = (i: number): number => (root[i] === i ? i : (root[i] = find(root[i]!)));
  for (let i = 0; i < groups.length; i++) {
    for (let j = i + 1; j < groups.length; j++) {
      if (groups[i]!.id === groups[j]!.id) continue;
      const near = spots(groups[i]!).some((a) =>
        spots(groups[j]!).some((b) => Math.abs(a.x - b.x) < HIT && Math.abs(a.y - b.y) < HIT),
      );
      if (near) root[find(i)] = find(j);
    }
  }
  const byRoot = new Map<number, MarkerGroup[]>();
  groups.forEach((g, i) => byRoot.set(find(i), [...(byRoot.get(find(i)) ?? []), g]));
  const clusters: MarkerCluster[] = [];
  for (const list of byRoot.values()) {
    const ids = [...new Set(list.map((g) => g.id))];
    if (ids.length < 2) continue;
    const pts = list.flatMap(spots);
    list.forEach((g) => (g.clustered = true));
    clusters.push({
      ids,
      x: pts.reduce((a, m) => a + m.tx, 0) / pts.length,
      y: pts.reduce((a, m) => a + m.ty, 0) / pts.length,
    });
  }
  return { groups, clusters };
}

// ---------- label placement ----------

/** Where a label sits: top, bottom, left, right of its point; `bs` / `be`: below, starting / ending at it. */
export type LabelSide = "t" | "b" | "l" | "r" | "bs" | "be";

export interface Box {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export const boxAround = (x: number, y: number, size: number): Box => ({
  x0: x - size / 2,
  y0: y - size / 2,
  x1: x + size / 2,
  y1: y + size / 2,
});

const LABEL_H = 15;
/** Distance from the marker point to the near edge of its label (the same as in `.mars-lab-*`). */
const LABEL_GAP = 20;

/** Estimated width of a 12 px semi-bold label. */
export const labelWidth = (text: string): number => text.length * 6.8;

export function labelBox(x: number, y: number, side: LabelSide, w: number): Box {
  if (side === "r" || side === "l") {
    const x0 = side === "r" ? x + LABEL_GAP : x - LABEL_GAP - w;
    return { x0, x1: x0 + w, y0: y - LABEL_H / 2, y1: y + LABEL_H / 2 };
  }
  const x0 = side === "bs" ? x - 22 : side === "be" ? x + 22 - w : x - w / 2;
  const y0 = side === "t" ? y - LABEL_GAP - LABEL_H : y + LABEL_GAP;
  return { x0, x1: x0 + w, y0, y1: y0 + LABEL_H };
}

const overlap = (a: Box, b: Box): number =>
  Math.max(0, Math.min(a.x1, b.x1) - Math.max(a.x0, b.x0)) *
  Math.max(0, Math.min(a.y1, b.y1) - Math.max(a.y0, b.y0));

/**
 * The first of `sides` where the label stays inside the map (`W` x `H`) and covers none of `avoid`;
 * if there is none, the side that covers the least.
 */
export function placeLabel(
  x: number,
  y: number,
  w: number,
  sides: readonly LabelSide[],
  avoid: readonly Box[],
  W: number,
  H: number,
): { side: LabelSide; box: Box } {
  const map = { x0: 0, y0: 0, x1: W, y1: H };
  let best = { side: sides[0]!, box: labelBox(x, y, sides[0]!, w) };
  let bestCost = Infinity;
  for (const side of sides) {
    const box = labelBox(x, y, side, w);
    const outside = w * LABEL_H - overlap(box, map);
    const cost = avoid.reduce((sum, b) => sum + overlap(box, b), Math.max(0, outside));
    if (cost < bestCost) {
      best = { side, box };
      bestCost = cost;
    }
    if (cost < 0.5) break;
  }
  return best;
}

// Builders of /tiles/mars.json (docs/proposals/global-basemap-a.md, section 6.2, `format: 2`).
// Written from the specification: the grid formulas below are the ones of 6.2, not read from the implementation.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const here = (name: string) => resolve(process.cwd(), "tests/fixtures/basemap", name);

export const G = { m_per_deg: 59274.7, tile_px: 512, band_rows: 512, max_ref_lat: 80 } as const;

const rad = (d: number) => (d * Math.PI) / 180;

/** Metres per pixel of level z: 24 * 2^(8 - z). */
export const mpp = (z: number) => 24 * 2 ** (8 - z);
export const dlatOf = (z: number) => mpp(z) / G.m_per_deg;
export const bandHeight = (z: number) => G.band_rows * dlatOf(z);
export const latTop = (z: number, y: number) => 90 - y * bandHeight(z);
export const latRef = (z: number, y: number) => latTop(z, y) - bandHeight(z) / 2;
export const dlonOf = (z: number, y: number) =>
  dlatOf(z) / Math.max(Math.cos(rad(latRef(z, y))), Math.cos(rad(G.max_ref_lat)));
export const tileWidth = (z: number, y: number) => G.tile_px * dlonOf(z, y);
export const lonLeft = (z: number, y: number, x: number) => x * tileWidth(z, y);

/** The tile of level z that holds the point (east longitude 0..360). */
export const tileAt = (z: number, lon: number, lat: number) => {
  const y = Math.floor((90 - lat) / bandHeight(z));
  return { z, y, x: Math.floor(lon / tileWidth(z, y)) };
};

export type Rows = Record<string, [number, number][]>;

/** Existing tiles: the (2r+1) x (2r+1) block around the tile of each point. */
export function rowsAround(z: number, points: [number, number][], r = 1): Rows {
  const rows: Rows = {};
  for (const [lon, lat] of points) {
    const c = tileAt(z, lon, lat);
    for (let y = c.y - r; y <= c.y + r; y++) {
      const x = Math.floor(lon / tileWidth(z, y));
      (rows[String(y)] ??= []).push([x - r, x + r]);
    }
  }
  return rows;
}

/** Sites of the test routes (east longitude, latitude): where the fixtures of the rover layers live. */
export const SITES: Record<"curiosity" | "perseverance", [number, number]> = {
  curiosity: [137.294, -4.544],
  perseverance: [77.234, 18.597],
};
export const BOTH_SITES: [number, number][] = [SITES.curiosity, SITES.perseverance];

export const CTX_CREDIT = "CTX mosaic (24 m): NASA/JPL-Caltech/MSSS; USGS Astrogeology Science Center";
export const THEMIS_CREDIT = "THEMIS Day IR (100 m): NASA/JPL-Caltech/Arizona State University";

export interface GlobalLevel {
  z: number;
  m_per_px: number;
  rows: Rows;
}

export interface GlobalManifestJson {
  format: number;
  layer: string;
  base: string;
  built: string;
  tile_px: number;
  ext: string;
  grid: {
    m_per_deg: number;
    origin: { lon: number; lat: number };
    band_rows: number;
    max_ref_lat: number;
  };
  levels: GlobalLevel[];
  credit: { text: string; lat?: [number, number]; min_m_per_px?: number; max_m_per_px?: number }[];
}

export const globalLevel = (z: number, rows: Rows): GlobalLevel => ({
  z,
  m_per_px: mpp(z),
  rows,
});

/** The small test set: two levels (z6 = 96 m, z7 = 48 m), a 3 x 3 block of tiles around each rover site. */
export function makeGlobalManifest(over: Partial<GlobalManifestJson> = {}): GlobalManifestJson {
  return {
    format: 2,
    layer: "mars",
    base: "v1/mars",
    built: "2027-01-10",
    tile_px: 512,
    ext: "webp",
    grid: {
      m_per_deg: G.m_per_deg,
      origin: { lon: 0, lat: 90 },
      band_rows: G.band_rows,
      max_ref_lat: G.max_ref_lat,
    },
    levels: [
      globalLevel(6, rowsAround(6, BOTH_SITES)),
      globalLevel(7, rowsAround(7, BOTH_SITES)),
    ],
    credit: [
      { text: CTX_CREDIT, lat: [-30, 30] },
      { text: THEMIS_CREDIT, lat: [-90, 90] },
    ],
    ...over,
  };
}

/** Every URL of the test set: `/tiles/v1/mars/{z}/{x}/{y}.webp` (the image is a single committed WebP). */
export function globalTileUrls(m: GlobalManifestJson = makeGlobalManifest()): string[] {
  const out: string[] = [];
  for (const l of m.levels) {
    for (const [y, ranges] of Object.entries(l.rows)) {
      for (const [a, b] of ranges) {
        for (let x = a; x <= b; x++) out.push(`/tiles/${m.base}/${l.z}/${x}/${y}.webp`);
      }
    }
  }
  return [...new Set(out)];
}

/** Whether a tile of the test set exists (what a server would answer 200 for). */
export function globalTileExists(pathname: string, m: GlobalManifestJson = makeGlobalManifest()) {
  return globalTileUrls(m).includes(pathname);
}

/** One 512 x 512 single-colour WebP serves every tile of the set. */
export const globalTileFile = (): Buffer => readFileSync(here("tile-z5-0-0.webp"));

export interface GridVectors {
  grid: { m_per_deg: number; tile_px: number; band_rows: number; max_ref_lat: number };
  levels: { z: number; m_per_px: number; n_rows: number }[];
  tiles: {
    z: number;
    y: number;
    x: number;
    m_per_px: number;
    lat_top: number;
    lat_ref: number;
    dlon: number;
    lon_left: number;
    lon_right: number;
  }[];
}

/** The reference vectors shared with the Python script (AC-1). Tests run in frontend/. */
export const gridVectors = (): GridVectors =>
  JSON.parse(
    readFileSync(resolve(process.cwd(), "..", "tests/fixtures/basemap/global_grid_vectors.json"), "utf8"),
  );

/**
 * A valid description whose tiles lie far from both rovers' routes: the maps of the rover stages (which know nothing
 * of the global layer) get a normal 200 for /tiles/mars.json and still draw and request no mars tile.
 */
export const farAwayManifest = (): GlobalManifestJson =>
  makeGlobalManifest({
    levels: [globalLevel(6, rowsAround(6, [[300, 60]])), globalLevel(7, rowsAround(7, [[300, 60]]))],
  });

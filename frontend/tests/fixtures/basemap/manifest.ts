// Builders of /tiles/{rover}.json (docs/proposals/route-map-basemap.md, section 6.2). Written from the
// specification: the numbers are computed here, not read from the implementation.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

// npm test and playwright both run in frontend/.
const here = (name: string) => resolve(process.cwd(), "tests/fixtures/basemap", name);

/** Metres per degree of latitude of the source mosaics (R = 3396190 m). */
export const SRC_M_PER_DEG = 59277.4;

export type Rows = Record<string, [number, number][]>;

export interface Level {
  z: number;
  m_per_px: number;
  dlat: number;
  dlon: number;
  rows: Rows;
}

export interface ManifestJson {
  format: number;
  rover: string;
  base: string;
  built: string;
  tile_px: number;
  ext: string;
  lat_ref: number;
  origin: { lon: number; lat: number };
  coverage: { min_lon: number; max_lon: number; min_lat: number; max_lat: number };
  levels: Level[];
  credit: string;
}

export const CREDIT =
  "Basemap: HiRISE orthomosaic, NASA/JPL-Caltech/University of Arizona; mosaic by T. Parker and F. J. Calef III (JPL), USGS Astrogeology Science Center.";

/** The rover credit as the client shows it: the leading "Basemap: " is stripped (AC-29). */
export const CREDIT_BODY = CREDIT.replace(/^Basemap: /, "");

/** Level `z` of the scheme: 0.5 * 2^(7 - z) metres per pixel, pixels almost square at `latRef`. */
export function level(z: number, latRef: number, rows: Rows): Level {
  const m = 0.5 * 2 ** (7 - z);
  const dlat = m / SRC_M_PER_DEG;
  return { z, m_per_px: m, dlat, dlon: dlat / Math.cos((latRef * Math.PI) / 180), rows };
}

/** Where the two rovers' routes live in the tests (lat_ref ~ the middle latitude of the route). */
export const SITES = {
  curiosity: { latRef: -4.71, origin: { lon: 137.29, lat: -4.54 } },
  perseverance: { latRef: 18.45, origin: { lon: 77.23, lat: 18.6 } },
} as const;

export type RoverId = keyof typeof SITES;

/** Tiles of the small reference manifest: z=5 (0,0) and z=7 (0,0), (1,0), (0,1). */
export const REF_ROWS = { z5: { "0": [[0, 0]] } as Rows, z7: { "0": [[0, 1]], "1": [[0, 0]] } as Rows };

export function makeManifest(rover: RoverId, over: Partial<ManifestJson> = {}): ManifestJson {
  const { latRef, origin } = SITES[rover];
  return {
    format: 1,
    rover,
    base: `v1/${rover}`,
    built: "2026-12-20",
    tile_px: 512,
    ext: "webp",
    lat_ref: latRef,
    origin: { ...origin },
    coverage: {
      min_lon: origin.lon,
      max_lon: origin.lon + 0.0087,
      min_lat: origin.lat - 0.0087,
      max_lat: origin.lat,
    },
    levels: [level(5, latRef, REF_ROWS.z5), level(7, latRef, REF_ROWS.z7)],
    credit: CREDIT,
    ...over,
  };
}

/** The same scheme with all eight levels, `rows` for every level (used by chooseLevel tables). */
export function fullManifest(rover: RoverId = "curiosity", rows: Rows = { "0": [[0, 0]] }) {
  const { latRef } = SITES[rover];
  return makeManifest(rover, {
    levels: [0, 1, 2, 3, 4, 5, 6, 7].map((z) => level(z, latRef, rows)),
  });
}

/** A corridor-like manifest with about `n` tiles on level 7 (for the speed and tile-count checks). */
export function bigManifest(n = 3000, rover: RoverId = "curiosity"): ManifestJson {
  const { latRef } = SITES[rover];
  const cols = 60;
  const rows: Rows = {};
  for (let y = 0; y * cols < n; y++) rows[String(y)] = [[0, Math.min(cols, n - y * cols) - 1]];
  return makeManifest(rover, { levels: [level(7, latRef, rows)] });
}

/** The reference manifest committed as JSON (`curiosity.json`). */
export function referenceManifest(): ManifestJson {
  return JSON.parse(readFileSync(here("curiosity.json"), "utf8"));
}

/** Tile files: the committed 512x512 WebP, one colour each. */
export const tileFile = (name: "z5-0-0" | "z7-0-0" | "z7-1-0" | "z7-0-1"): Buffer =>
  readFileSync(here(`tile-${name}.webp`));

/** Which committed file answers a tile URL of the reference manifest; null if there is none. */
export function tileFileFor(pathname: string, rover = "curiosity"): Buffer | null {
  const m = pathname.match(new RegExp(`^/tiles/v1/${rover}/(\\d+)/(\\d+)/(\\d+)\\.webp$`));
  if (!m) return null;
  const key = `z${m[1]}-${m[2]}-${m[3]}`;
  return ["z5-0-0", "z7-0-0", "z7-1-0", "z7-0-1"].includes(key)
    ? tileFile(key as Parameters<typeof tileFile>[0])
    : null;
}

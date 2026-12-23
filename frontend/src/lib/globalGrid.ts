// Global Mars tile grid (stage 24, docs/proposals/global-basemap-a.md, section 6.2).
// The same formulas, in the same order, as scripts/global_basemap_grid.py; both are checked
// against tests/fixtures/basemap/global_grid_vectors.json. Pure functions, no DOM.

export const TILE_PX = 512;
export const BASE_M_PER_PX = 24;
export const Z_MAX = 8; // z = 8 -> 24 m per pixel, z = 0 -> 6144 m
const EPS = 1e-9;
// CPython's math.radians multiplies by (pi / 180); doing the same keeps the results bit-close.
const RAD = Math.PI / 180;

export interface GridParams {
  /** Metres per degree of latitude (sphere R = 3 396 190 m). */
  mPerDeg: number;
  /** Pixel rows of a band: one band of tiles has this many rows of pixels (= tile height). */
  bandRows: number;
  /** Bands are not stretched in longitude past this latitude (degrees). */
  maxRefLat: number;
}

export const DEFAULT_GRID: GridParams = { mPerDeg: 59274.7, bandRows: 512, maxRefLat: 80 };

/** Metres per pixel at level `z` (24 * 2^(8 - z)). */
export const mPerPx = (z: number): number => BASE_M_PER_PX * 2 ** (Z_MAX - z);

/** Degrees of latitude per pixel. */
export const dlat = (z: number, g: GridParams = DEFAULT_GRID): number => mPerPx(z) / g.mPerDeg;

/** Height of a band of tiles in degrees. */
export const bandHeight = (z: number, g: GridParams = DEFAULT_GRID): number =>
  g.bandRows * dlat(z, g);

/** Number of band rows at the level: ceil(180 / H). */
export const nRows = (z: number, g: GridParams = DEFAULT_GRID): number =>
  Math.ceil(180 / bandHeight(z, g) - EPS);

export const latTop = (z: number, y: number, g: GridParams = DEFAULT_GRID): number =>
  90 - y * bandHeight(z, g);

export const latRef = (z: number, y: number, g: GridParams = DEFAULT_GRID): number =>
  latTop(z, y, g) - bandHeight(z, g) / 2;

/** Degrees of longitude per pixel in band `y`. */
export function dlon(z: number, y: number, g: GridParams = DEFAULT_GRID): number {
  const c = Math.max(Math.cos(latRef(z, y, g) * RAD), Math.cos(g.maxRefLat * RAD));
  return dlat(z, g) / c;
}

export const tileWidthDeg = (z: number, y: number, g: GridParams = DEFAULT_GRID): number =>
  TILE_PX * dlon(z, y, g);

/** Number of columns in band `y`: ceil(360 / tile width). */
export const nCols = (z: number, y: number, g: GridParams = DEFAULT_GRID): number =>
  Math.ceil(360 / tileWidthDeg(z, y, g) - EPS);

/** West edge of a tile, east longitude 0..360. */
export const lonLeft = (z: number, y: number, x: number, g: GridParams = DEFAULT_GRID): number =>
  x * TILE_PX * dlon(z, y, g);

/** East edge of a tile; the last column is clipped at 360. */
export const lonRight = (z: number, y: number, x: number, g: GridParams = DEFAULT_GRID): number =>
  Math.min(lonLeft(z, y, x, g) + tileWidthDeg(z, y, g), 360);

/**
 * Where to draw the picture of a tile. A file always holds a full tile width: past 360 the last column goes
 * on with what lies east of 0, so it is drawn past 360 too. Fitting it into the clipped width of
 * `globalTileBounds` would squeeze the picture.
 */
export function globalTileImageBounds(
  z: number,
  y: number,
  x: number,
  g: GridParams = DEFAULT_GRID,
) {
  const b = globalTileBounds(z, y, x, g);
  return { ...b, east: b.west + tileWidthDeg(z, y, g) };
}

/** Corners of a tile in degrees (north/south are those of the full band). */
export function globalTileBounds(z: number, y: number, x: number, g: GridParams = DEFAULT_GRID) {
  const north = latTop(z, y, g);
  return {
    west: lonLeft(z, y, x, g),
    east: lonRight(z, y, x, g),
    north,
    south: north - bandHeight(z, g),
  };
}

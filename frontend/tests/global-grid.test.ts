import { describe, expect, it } from "vitest";
import {
  dlon as gDlon,
  latRef as gLatRef,
  latTop as gLatTop,
  lonLeft as gLonLeft,
} from "../src/lib/globalGrid";
import { parseGlobalManifest, visibleGlobalTiles } from "../src/lib/basemap";
import {
  G,
  bandHeight,
  dlatOf,
  dlonOf,
  latRef,
  latTop,
  lonLeft,
  globalLevel,
  gridVectors,
  makeGlobalManifest,
  mpp,
  rowsAround,
  tileWidth,
  SITES,
  type GlobalManifestJson,
  type Rows,
} from "./fixtures/basemap/global";

// docs/proposals/global-basemap-a.md: AC-1 (grid vectors shared with the Python script), AC-19 (parseGlobalManifest),
// AC-23 (level fallback) and AC-24 (tile count) at the level of the pure functions. Written from the specification
// (sections 6.2, 6.5, 7); the grid constants are re-implemented in fixtures/basemap/global.ts, not imported.

const grid = { latTop: gLatTop, latRef: gLatRef, dlon: gDlon, lonLeft: gLonLeft };

const findApi = async () => ({
  parse: parseGlobalManifest as (j: unknown) => unknown,
  visible: visibleGlobalTiles as unknown as (
    m: unknown,
    z: number,
    v: unknown,
    kx: number,
  ) => Tile[],
});
interface Tile {
  z: number;
  x: number;
  y: number;
}

const near = (got: number, want: number) => {
  // relative 1e-12, absolute 1e-9 near zero (the note of the vectors file)
  const tol = Math.max(1e-9, Math.abs(want) * 1e-12);
  return Math.abs(got - want) <= tol;
};

describe("AC-1 grid functions match the shared vectors", () => {
  const v = gridVectors();

  it("AC-1 the vectors file has at least 40 triples with the equator, the belt edges, the high latitudes and the 360 degree column", () => {
    expect(v.tiles.length).toBeGreaterThanOrEqual(40);
    const lats = v.tiles.map((t) => t.lat_ref);
    expect(lats.some((l) => Math.abs(l) < 1)).toBe(true);
    expect(lats.some((l) => l > 29 && l < 31)).toBe(true);
    expect(lats.some((l) => l < -29 && l > -31)).toBe(true);
    expect(lats.some((l) => l > 79 && l < 81)).toBe(true);
    expect(lats.some((l) => l > 84 || l < -84)).toBe(true);
    expect(v.tiles.some((t) => t.lon_right === 360)).toBe(true);
  });

  it("AC-1 the spec formulas (re-implemented in the fixture) agree with the vectors", () => {
    // the fixture builders are independent of the implementation; this guards the guard
    expect(G.m_per_deg).toBe(v.grid.m_per_deg);
    for (const t of v.tiles) {
      expect(mpp(t.z)).toBe(t.m_per_px);
      expect(near(latTop(t.z, t.y), t.lat_top)).toBe(true);
      expect(near(latRef(t.z, t.y), t.lat_ref)).toBe(true);
      expect(near(dlonOf(t.z, t.y), t.dlon)).toBe(true);
      expect(near(lonLeft(t.z, t.y, t.x), t.lon_left)).toBe(true);
    }
  });

  it("AC-1 lat_top, lat_ref, dlon, lon_left of every triple equal the Python values", async () => {
    const mod = grid;
    const fLatTop = mod.latTop;
    const fLatRef = mod.latRef;
    const dlon = mod.dlon;
    const fLonLeft = mod.lonLeft;
    const bad: string[] = [];
    for (const t of v.tiles) {
      const id = `z${t.z} y${t.y} x${t.x}`;
      if (!near(fLatTop(t.z, t.y), t.lat_top)) bad.push(`${id} lat_top`);
      if (!near(fLatRef(t.z, t.y), t.lat_ref)) bad.push(`${id} lat_ref`);
      if (!near(dlon(t.z, t.y), t.dlon)) bad.push(`${id} dlon`);
      if (!near(fLonLeft(t.z, t.y, t.x), t.lon_left)) bad.push(`${id} lon_left`);
    }
    expect(bad).toEqual([]);
  });

  it("AC-2 beyond +-80 degrees dlon stays at dlat / cos(80 deg): rows at the poles get no extra columns", async () => {
    const mod = grid;
    const dlon = mod.dlon;
    for (const z of [3, 5, 7]) {
      const cap = dlatOf(z) / Math.cos((G.max_ref_lat * Math.PI) / 180);
      expect(near(dlon(z, 0), cap)).toBe(true);
      expect(tileWidth(z, 0)).toBeCloseTo(G.tile_px * cap, 9);
    }
  });
});

// A deep copy that a case may damage.
const ok = (): GlobalManifestJson => structuredClone(makeGlobalManifest());
const damaged = (f: (m: Record<string, unknown>) => void) => {
  const m = ok() as unknown as Record<string, unknown>;
  f(m);
  return m;
};
type Level0 = { z: unknown; m_per_px: unknown; rows: unknown };
const level0 = (m: Record<string, unknown>) => (m.levels as Level0[])[0]!;

describe("AC-19 parseGlobalManifest", () => {
  it("AC-19 a correct description gives an object, also with unknown extra fields", async () => {
    const { parse } = await findApi();
    expect(parse(ok())).not.toBeNull();
    const extra = damaged((m) => {
      m.future = { a: 1 };
      (level0(m) as Record<string, unknown>).note = "x";
    });
    expect(parse(extra)).not.toBeNull();
  });

  const bad: [string, (m: Record<string, unknown>) => void][] = [
    ["format 1", (m) => (m.format = 1)],
    ["format 3", (m) => (m.format = 3)],
    ["format as a string", (m) => (m.format = "2")],
    ["no format", (m) => delete m.format],
    ["layer is a rover", (m) => (m.layer = "curiosity")],
    ["no layer", (m) => delete m.layer],
    ["the v1 field rover instead of layer", (m) => ((m.rover = "mars"), delete m.layer)],
    ["tile_px 256", (m) => (m.tile_px = 256)],
    ["ext png", (m) => (m.ext = "png")],
    ["no grid", (m) => delete m.grid],
    ["grid is a number", (m) => (m.grid = 5)],
    [
      "grid.m_per_deg is a string",
      (m) => ((m.grid as Record<string, unknown>).m_per_deg = "59274.7"),
    ],
    ["grid.m_per_deg is zero", (m) => ((m.grid as Record<string, unknown>).m_per_deg = 0)],
    ["grid.m_per_deg is negative", (m) => ((m.grid as Record<string, unknown>).m_per_deg = -5)],
    ["grid.m_per_deg is NaN", (m) => ((m.grid as Record<string, unknown>).m_per_deg = Number.NaN)],
    ["grid.band_rows is zero", (m) => ((m.grid as Record<string, unknown>).band_rows = 0)],
    ["grid.band_rows is negative", (m) => ((m.grid as Record<string, unknown>).band_rows = -512)],
    [
      "grid.max_ref_lat is a string",
      (m) => ((m.grid as Record<string, unknown>).max_ref_lat = "80"),
    ],
    [
      "grid.max_ref_lat is 90 (cos = 0)",
      (m) => ((m.grid as Record<string, unknown>).max_ref_lat = 90),
    ],
    [
      "grid.origin is not numeric",
      (m) => ((m.grid as { origin: unknown }).origin = { lon: "0", lat: 90 }),
    ],
    ["no grid.origin", (m) => delete (m.grid as Record<string, unknown>).origin],
    ["base is an absolute URL", (m) => (m.base = "https://evil.example/v1/mars")],
    ["base is protocol-relative", (m) => (m.base = "//evil.example/v1/mars")],
    ["base climbs up", (m) => (m.base = "v1/../secret")],
    ["no base", (m) => delete m.base],
    ["levels is not an array", (m) => (m.levels = {})],
    ["levels is empty", (m) => (m.levels = [])],
    ["a level is a string", (m) => (m.levels = ["z7"])],
    ["a level z is negative", (m) => (level0(m).z = -1)],
    ["a level z is a string", (m) => (level0(m).z = "7")],
    ["a level z is fractional", (m) => (level0(m).z = 6.5)],
    ["a level z is huge", (m) => (level0(m).z = 99)],
    ["a level m_per_px is a string", (m) => (level0(m).m_per_px = "96")],
    ["a level m_per_px is zero", (m) => (level0(m).m_per_px = 0)],
    ["a level m_per_px is negative", (m) => (level0(m).m_per_px = -96)],
    ["a level has no rows", (m) => delete (level0(m) as Partial<Level0>).rows],
    ["rows is an array", (m) => (level0(m).rows = [[0, 1]])],
    ["a row is not an array", (m) => (level0(m).rows = { "5": 7 })],
    ["a row key is not a number", (m) => (level0(m).rows = { abc: [[0, 1]] })],
    ["a row key is negative", (m) => (level0(m).rows = { "-1": [[0, 1]] })],
    ["a row key is fractional", (m) => (level0(m).rows = { "1.5": [[0, 1]] })],
    ["a range has three numbers", (m) => (level0(m).rows = { "5": [[0, 1, 2]] })],
    ["a range has one number", (m) => (level0(m).rows = { "5": [[0]] })],
    ["a range is reversed", (m) => (level0(m).rows = { "5": [[7, 3]] })],
    ["a range starts below zero", (m) => (level0(m).rows = { "5": [[-1, 3]] })],
    ["a range holds strings", (m) => (level0(m).rows = { "5": [["0", "3"]] })],
    ["a range holds fractions", (m) => (level0(m).rows = { "5": [[0.5, 3]] })],
    ["a range holds null", (m) => (level0(m).rows = { "5": [[null, 3]] })],
    ["a range is Infinity", (m) => (level0(m).rows = { "5": [[0, Number.POSITIVE_INFINITY]] })],
    ["no credit", (m) => delete m.credit],
    ["credit is a string", (m) => (m.credit = "CTX")],
    ["credit is empty", (m) => (m.credit = [])],
    ["a credit entry is a string", (m) => (m.credit = ["CTX"])],
    ["a credit entry has no text", (m) => (m.credit = [{ lat: [-30, 30] }])],
    ["a credit text is a number", (m) => (m.credit = [{ text: 5 }])],
    ["a credit text is blank", (m) => (m.credit = [{ text: "   " }])],
    ["a credit min_m_per_px is negative", (m) => (m.credit = [{ text: "x", min_m_per_px: -1 }])],
    ["a credit max_m_per_px is a string", (m) => (m.credit = [{ text: "x", max_m_per_px: "48" }])],
    ["a credit lat is not a pair of numbers", (m) => (m.credit = [{ text: "x", lat: ["a", "b"] }])],
  ];

  for (const [name, f] of bad) {
    it(`AC-19 ${name}: null, no exception`, async () => {
      const { parse } = await findApi();
      expect(parse(damaged(f))).toBeNull();
    });
  }

  for (const [name, input] of [
    ["null", null],
    ["undefined", undefined],
    ["an array", []],
    ["a string", "mars"],
    ["a number", 2],
    ["an empty object", {}],
  ] as const) {
    it(`AC-19 input ${name}: null, no exception`, async () => {
      const { parse } = await findApi();
      expect(parse(input)).toBeNull();
    });
  }

  /** `n` ranges at z=8 spread over rows 185..685 (400 per row), well inside the grid, one tile per range. */
  const withRanges = (n: number) => {
    const rows: Rows = {};
    let left = n;
    for (let y = 185; left > 0; y++) {
      const k = Math.min(400, left);
      rows[String(y)] = Array.from({ length: k }, (_, i) => [2 * i, 2 * i] as [number, number]);
      left -= k;
    }
    return makeGlobalManifest({ levels: [globalLevel(8, rows)] });
  };

  it("AC-19 exactly 200 000 ranges are accepted, 200 001 are not (the limit of 6.2)", async () => {
    const { parse } = await findApi();
    expect(parse(withRanges(200_000))).not.toBeNull();
    expect(parse(withRanges(200_001))).toBeNull();
    expect(parse(withRanges(1_000_000))).toBeNull();
  });
});

// ---- visibleGlobalTiles ----------------------------------------------------------------------------------

interface View {
  cx: number;
  cy: number;
  ppu: number;
  W: number;
  H: number;
}

/** View centred on a point; `mPerPx` is the size of one screen pixel in metres. */
function viewAt(lon: number, lat: number, mPerPx: number, W = 600, H = 440) {
  const kx = Math.cos((lat * Math.PI) / 180);
  const ppu = 1 / (mPerPx / G.m_per_deg);
  return { view: { cx: lon * kx, cy: -lat, ppu, W, H } as View, kx };
}

const has = (rows: Rows, t: Tile) =>
  (rows[String(t.y)] ?? []).some(([a, b]) => t.x >= a && t.x <= b);
const rowsOfZ = (m: GlobalManifestJson, z: number) => m.levels.find((l) => l.z === z)?.rows ?? {};

describe("AC-23 a level without tiles in the view falls back to a coarser one", () => {
  const [lonC, latC] = SITES.curiosity;
  const [lonP, latP] = SITES.perseverance;

  it("AC-23 the requested level has tiles here: only that level is returned, all of them exist", async () => {
    const { parse, visible } = await findApi();
    const json = makeGlobalManifest();
    const m = parse(json);
    const { view, kx } = viewAt(lonC, latC, 48);
    const tiles = visible(m, 7, view, kx);
    expect(tiles.length).toBeGreaterThan(0);
    for (const t of tiles) {
      expect(t.z).toBe(7);
      expect(has(rowsOfZ(json, 7), t)).toBe(true);
    }
  });

  it("AC-23 level 7 has no rows around this view: the tiles of level 6 are returned, never a missing one", async () => {
    const { parse, visible } = await findApi();
    const json = makeGlobalManifest({
      levels: [
        globalLevel(
          6,
          rowsAround(6, [
            [lonC, latC],
            [lonP, latP],
          ]),
        ),
        globalLevel(7, rowsAround(7, [[lonC, latC]])),
      ],
    });
    const m = parse(json);
    const { view, kx } = viewAt(lonP, latP, 48);
    const tiles = visible(m, 7, view, kx);
    expect(tiles.length).toBeGreaterThan(0);
    for (const t of tiles) {
      expect(t.z).toBe(6);
      expect(has(rowsOfZ(json, 6), t)).toBe(true);
    }
  });

  it("AC-23 a level with empty rows (the belt-only 24 m level above 30 degrees) falls back too", async () => {
    const { parse, visible } = await findApi();
    const json = makeGlobalManifest({
      levels: [
        globalLevel(6, rowsAround(6, [[lonC, latC]])),
        globalLevel(7, rowsAround(7, [[lonC, latC]])),
        globalLevel(8, {}),
      ],
    });
    const m = parse(json);
    const { view, kx } = viewAt(lonC, latC, 24);
    const tiles = visible(m, 8, view, kx);
    expect(tiles.length).toBeGreaterThan(0);
    for (const t of tiles) {
      expect(t.z).toBeLessThan(8);
      expect(has(rowsOfZ(json, t.z), t)).toBe(true);
    }
    // the nearest coarser level that has tiles is used, not an arbitrary one
    expect(Math.max(...tiles.map((t) => t.z))).toBe(7);
  });

  it("AC-23 no level has tiles in the view: an empty list, no exception", async () => {
    const { parse, visible } = await findApi();
    const m = parse(makeGlobalManifest());
    const { view, kx } = viewAt(300, 60, 48);
    expect(visible(m, 7, view, kx)).toEqual([]);
  });
});

describe("AC-24 a view never asks for more than 48 tiles of a layer", () => {
  /** Every tile of levels 3..8 over the whole planet: ranges only, as the real description. */
  const fullRows = (z: number): Rows => {
    const rows: Rows = {};
    const n = Math.ceil(180 / bandHeight(z) - 1e-9);
    for (let y = 0; y < n; y++) {
      const cols = Math.ceil(360 / tileWidth(z, y) - 1e-9);
      rows[String(y)] = [[0, cols - 1]];
    }
    return rows;
  };

  it("AC-24 whatever the level, the zoom and the centre, at most 48 tiles, all of them existing, none twice", async () => {
    const { parse, visible } = await findApi();
    const levels = [3, 4, 5, 6, 7, 8].map((z) => globalLevel(z, fullRows(z)));
    const json = makeGlobalManifest({ levels });
    const m = parse(json);
    expect(m, "a full-planet description of 6 levels is valid").not.toBeNull();
    const centres: [number, number][] = [
      [137.3, -4.5],
      [77.2, 18.6],
      [0.5, 0],
      [359.5, 10],
      [180, 60],
      [90, -75],
      [200, 85],
    ];
    const sizes: [number, number][] = [
      [360, 640],
      [600, 440],
      [1280, 800],
      [2560, 1440],
    ];
    const scales = [24, 96, 400, 1500, 6144, 50_000, 500_000];
    let worst = 0;
    const problems: string[] = [];
    const rowsByZ = new Map(json.levels.map((l) => [l.z, l.rows]));
    for (const [lon, lat] of centres) {
      for (const [W, H] of sizes) {
        for (const s of scales) {
          for (const z of [3, 4, 5, 6, 7, 8]) {
            const { view, kx } = viewAt(lon, lat, s, W, H);
            const tiles = visible(m, z, view, kx);
            worst = Math.max(worst, tiles.length);
            const id = `lon ${lon} lat ${lat} ${W}x${H} ${s} m/px z${z}`;
            if (tiles.length > 48) problems.push(`${id}: ${tiles.length} tiles`);
            if (new Set(tiles.map((t) => `${t.z}/${t.x}/${t.y}`)).size !== tiles.length) {
              problems.push(`${id}: duplicates`);
            }
            for (const t of tiles) {
              if (!has(rowsByZ.get(t.z) ?? {}, t))
                problems.push(`${id}: ${t.z}/${t.x}/${t.y} is missing`);
            }
          }
        }
      }
    }
    expect(problems).toEqual([]);
    expect(worst).toBeGreaterThan(0);
  });

  it("AC-24 a nominal view of a route needs only a handful of tiles", async () => {
    const { parse, visible } = await findApi();
    const m = parse(makeGlobalManifest());
    const [lon, lat] = SITES.curiosity;
    const { view, kx } = viewAt(lon, lat, 48, 1280, 800);
    const n = visible(m, 7, view, kx).length;
    expect(n).toBeGreaterThan(0);
    expect(n).toBeLessThanOrEqual(12);
  });
});

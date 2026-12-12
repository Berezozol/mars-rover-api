import { describe, expect, it, vi } from "vitest";
import {
  type Basemap,
  chooseLevel,
  loadBasemap,
  parseManifest,
  tileHref,
  visibleTiles,
} from "../src/lib/basemap";
import { MAX_PPU, project, type View } from "../src/lib/mapgeo";
import {
  SRC_M_PER_DEG,
  bigManifest,
  fullManifest,
  makeManifest,
  referenceManifest,
  type ManifestJson,
  type RoverId,
} from "./fixtures/basemap/manifest";

// docs/proposals/route-map-basemap.md, AC-6..AC-9 (pure functions of src/lib/basemap.ts), written from the spec.

const zOf = (r: unknown): number => (typeof r === "number" ? r : (r as { z: number }).z);
const ids = (tiles: unknown): string[] =>
  (tiles as { x: number; y: number }[]).map((t) => `${t.x}/${t.y}`).sort();

/** ppu (pixels per degree of latitude) at which one pixel is `s` metres. */
const ppuFor = (s: number) => SRC_M_PER_DEG / s;

// Mid-route latitude of each rover decides kx (mapgeo.prepare): Gale ~4.7 S, Jezero ~18.5 N.
const KX: Record<RoverId, number> = {
  curiosity: Math.cos((4.7 * Math.PI) / 180),
  perseverance: Math.cos((18.5 * Math.PI) / 180),
};
const ROVERS: RoverId[] = ["curiosity", "perseverance"];

describe("AC-6 chooseLevel", () => {
  const m = parseManifest(fullManifest(), "curiosity")!;
  // Rule (spec 6.5): the coarsest level whose pixel is at most 1.5 x the screen step, step = 1 / (ppu * min(dpr, 2)).
  const table: [string, number, number, number][] = [
    // [case, metres per CSS px, dpr, expected z]
    ["whole route in 600 px, dpr 1", 29.06, 1, 1],
    ["whole route in 600 px, dpr 2", 29.06, 2, 2],
    ["64 m/px, dpr 1", 64, 1, 0],
    ["3 m/px, dpr 1", 3, 1, 4],
    ["1 m/px, dpr 1", 1, 1, 6],
    ["1 m/px, dpr 2", 1, 2, 7],
    ["0.5 m/px, dpr 1", 0.5, 1, 7],
    ["0.5 m/px, dpr 2 (finer than the finest level is not asked for)", 0.5, 2, 7],
    ["deeper than 0.5 m/px, dpr 1", 0.1, 1, 7],
    ["MAX_PPU (about 3 cm/px), dpr 1", SRC_M_PER_DEG / MAX_PPU, 1, 7],
    ["MAX_PPU, dpr 3", SRC_M_PER_DEG / MAX_PPU, 3, 7],
    ["coarser than 64 m/px", 5000, 1, 0],
  ];
  it.each(table)("%s", (_name, s, dpr, z) => {
    expect(zOf(chooseLevel(m, ppuFor(s), dpr))).toBe(z);
  });

  it("never picks a level finer than z=7 or coarser than z=0", () => {
    for (const dpr of [1, 2, 3]) {
      for (let e = -3; e <= 4; e += 0.25) {
        const z = zOf(chooseLevel(m, ppuFor(10 ** e), dpr));
        expect(z).toBeGreaterThanOrEqual(0);
        expect(z).toBeLessThanOrEqual(7);
      }
    }
  });

  it("dpr 3 behaves like dpr 2 (the screen step uses min(dpr, 2))", () => {
    for (let e = -2; e <= 3; e += 0.1) {
      const ppu = ppuFor(10 ** e);
      expect(zOf(chooseLevel(m, ppu, 3))).toBe(zOf(chooseLevel(m, ppu, 2)));
    }
  });

  it("zooming in never moves to a coarser level", () => {
    for (const dpr of [1, 2, 3]) {
      let prev = -1;
      for (let e = 3.5; e >= -2; e -= 0.05) {
        const z = zOf(chooseLevel(m, ppuFor(10 ** e), dpr));
        expect(z).toBeGreaterThanOrEqual(prev);
        prev = z;
      }
    }
  });

  it("chooses among the levels the description has (z=5 and z=7 only)", () => {
    const two = parseManifest(makeManifest("curiosity"), "curiosity")!;
    expect(zOf(chooseLevel(two, ppuFor(29), 1))).toBe(5);
    expect(zOf(chooseLevel(two, ppuFor(1000), 1))).toBe(5);
    expect(zOf(chooseLevel(two, ppuFor(1), 1))).toBe(7);
    expect(zOf(chooseLevel(two, ppuFor(0.05), 3))).toBe(7);
  });
});

describe("AC-7 visibleTiles", () => {
  /** Reference: every existing tile whose screen rectangle meets the view widened by `margin`. */
  function reference(m: ManifestJson, z: number, v: View, kx: number, margin: number): string[] {
    const lv = m.levels.find((l) => l.z === z)!;
    const out: string[] = [];
    for (const [ys, ranges] of Object.entries(lv.rows)) {
      const y = Number(ys);
      for (const [x0, x1] of ranges) {
        for (let x = x0; x <= x1; x++) {
          const lon0 = m.origin.lon + 512 * x * lv.dlon;
          const lat0 = m.origin.lat - 512 * y * lv.dlat;
          const [left, top] = project(v, kx, lon0, lat0);
          const [right, bottom] = project(v, kx, lon0 + 512 * lv.dlon, lat0 - 512 * lv.dlat);
          if (right > -margin && left < v.W + margin && bottom > -margin && top < v.H + margin) {
            out.push(`${x}/${y}`);
          }
        }
      }
    }
    return out.sort();
  }

  // A small deterministic generator: no Math.random in tests.
  const rng = (seed: number) => () =>
    (seed = (seed * 1664525 + 1013904223) % 4294967296) / 4294967296;

  it.each(ROVERS)("%s: the same tiles as a brute-force check, on 200 random views", (rover) => {
    const raw = bigManifest(3000, rover);
    const m = parseManifest(raw, rover)!;
    const lv = raw.levels[0]!;
    const kx = KX[rover];
    const rnd = rng(7);
    for (let i = 0; i < 200; i++) {
      const W = 300 + Math.floor(rnd() * 1000);
      const H = 300 + Math.floor(rnd() * 600);
      // pixels per degree of latitude from 1 m/px to 0.25 m/px: tiles are 512 px wide on the screen or more
      const ppu = (1 / lv.dlat) * (0.5 + rnd() * 3);
      const v: View = {
        W,
        H,
        ppu,
        cx: (raw.origin.lon + rnd() * 60 * 512 * lv.dlon) * kx,
        cy: -(raw.origin.lat - rnd() * 50 * 512 * lv.dlat),
      };
      expect(ids(visibleTiles(m, 7, v, kx)), `view ${i}`).toEqual(reference(raw, 7, v, kx, 64));
    }
  });

  it("returns only tiles listed in rows: holes and gaps stay empty", () => {
    const raw = makeManifest("curiosity", {
      levels: [
        {
          ...fullManifest().levels[7]!,
          rows: {
            "2": [
              [0, 1],
              [5, 6],
            ],
            "4": [[3, 3]],
          },
        },
      ],
    });
    const m = parseManifest(raw, "curiosity")!;
    const lv = raw.levels[0]!;
    const v: View = {
      W: 3000,
      H: 1400,
      ppu: 1 / lv.dlat,
      cx: (raw.origin.lon + 3.5 * 512 * lv.dlon) * KX.curiosity,
      cy: -(raw.origin.lat - 3 * 512 * lv.dlat),
    };
    expect(ids(visibleTiles(m, 7, v, KX.curiosity))).toEqual(
      ["0/2", "1/2", "5/2", "6/2", "3/4"].sort(),
    );
  });

  it("view at the coverage edge: only the existing tiles; fully outside: nothing", () => {
    const raw = makeManifest("curiosity");
    const m = parseManifest(raw, "curiosity")!;
    const lv = raw.levels[1]!;
    const kx = KX.curiosity;
    // centred on the north-west corner of the coverage: three quarters of the screen has no tiles
    const edge: View = {
      W: 600,
      H: 440,
      ppu: 0.4 / lv.dlat,
      cx: raw.origin.lon * kx,
      cy: -raw.origin.lat,
    };
    expect(ids(visibleTiles(m, 7, edge, kx))).toEqual(["0/0", "0/1", "1/0"].sort());
    // far to the west and north of every tile
    const away: View = { ...edge, cx: (raw.origin.lon - 0.5) * kx, cy: -(raw.origin.lat + 0.5) };
    expect(visibleTiles(m, 7, away, kx)).toHaveLength(0);
  });

  it("the margin widens the area: 64 px by default, 0 gives a subset", () => {
    const raw = bigManifest(3000, "curiosity");
    const m = parseManifest(raw, "curiosity")!;
    const lv = raw.levels[0]!;
    const kx = KX.curiosity;
    const v: View = {
      W: 700,
      H: 500,
      ppu: 1 / lv.dlat,
      cx: (raw.origin.lon + 10.3 * 512 * lv.dlon) * kx,
      cy: -(raw.origin.lat - 10.4 * 512 * lv.dlat),
    };
    const dflt = ids(visibleTiles(m, 7, v, kx));
    expect(dflt).toEqual(ids(visibleTiles(m, 7, v, kx, 64)));
    const none = ids(visibleTiles(m, 7, v, kx, 0));
    expect(none.length).toBeLessThanOrEqual(dflt.length);
    for (const t of none) expect(dflt).toContain(t);
    expect(dflt).toEqual(reference(raw, 7, v, kx, 64));
    expect(none).toEqual(reference(raw, 7, v, kx, 0));
  });

  it("deeper than 0.5 m/px (MAX_PPU) at z=7: a handful of tiles, not the corridor", () => {
    const raw = bigManifest(3000, "curiosity");
    const m = parseManifest(raw, "curiosity")!;
    const lv = raw.levels[0]!;
    const kx = KX.curiosity;
    const v: View = {
      W: 1280,
      H: 800,
      ppu: MAX_PPU,
      cx: (raw.origin.lon + 20.5 * 512 * lv.dlon) * kx,
      cy: -(raw.origin.lat - 20.5 * 512 * lv.dlat),
    };
    const got = visibleTiles(m, 7, v, kx);
    expect(got.length).toBeGreaterThan(0);
    expect(got.length).toBeLessThanOrEqual(4);
  });

  // a corridor of 60 x 60 tiles on z=7 that halves in every direction on each coarser level
  const corridor = () => {
    const raw = fullManifest("curiosity");
    raw.levels.forEach((l) => {
      const n = Math.ceil(60 / 2 ** (7 - l.z));
      const rows: Record<string, [number, number][]> = {};
      for (let y = 0; y < n; y++) rows[String(y)] = [[0, n - 1]];
      l.rows = rows;
    });
    return raw;
  };

  it.each([1, 2, 3])(
    "realistic views of the chosen level: identical to the full enumeration, and that is at most 48 tiles (dpr %i)",
    (dpr) => {
      const raw = corridor();
      const m = parseManifest(raw, "curiosity")!;
      const kx = KX.curiosity;
      const rnd = rng(11 + dpr);
      for (const [W, H] of [
        [1280, 800],
        [360, 640],
      ] as const) {
        // from the whole route (about 30-60 m/px) down to the deepest zoom
        for (let e = 1.8; e >= -1.5; e -= 0.1) {
          const ppu = ppuFor(10 ** e);
          const z = zOf(chooseLevel(m, ppu, dpr));
          const lv = raw.levels.find((l) => l.z === z)!;
          const v: View = {
            W,
            H,
            ppu,
            cx: (raw.origin.lon + rnd() * 4 * 512 * lv.dlon) * kx,
            cy: -(raw.origin.lat - rnd() * 4 * 512 * lv.dlat),
          };
          const full = reference(raw, z, v, kx, 64);
          const label = `${W}x${H}, ${10 ** e} m/px, z=${z}`;
          expect(full.length, `${label}: full enumeration`).toBeLessThanOrEqual(48);
          expect(ids(visibleTiles(m, z, v, kx)), label).toEqual(full);
        }
      }
    },
  );

  it("more than 48 tiles in view: exactly 48 are returned, the ones nearest the view centre", () => {
    const raw = corridor();
    const m = parseManifest(raw, "curiosity")!;
    const lv = raw.levels.find((l) => l.z === 7)!;
    const kx = KX.curiosity;
    // 20 px tiles on a 1280 x 800 view: 70 x 46 tiles meet the widened view, clipped to the 60 x 60 corridor
    const v: View = {
      W: 1280,
      H: 800,
      ppu: 20 / (512 * lv.dlat),
      // the middle of tile (30, 30): the cut is symmetric around it
      cx: (raw.origin.lon + 30.5 * 512 * lv.dlon) * kx,
      cy: -(raw.origin.lat - 30.5 * 512 * lv.dlat),
    };
    const full = reference(raw, 7, v, kx, 64);
    expect(full.length).toBeGreaterThan(48);
    const got = visibleTiles(m, 7, v, kx);
    expect(got).toHaveLength(48);
    expect(new Set(ids(got)).size, "no duplicates").toBe(48);
    for (const t of ids(got)) expect(full).toContain(t);
    const dist = (id: string) => {
      const [x, y] = id.split("/").map(Number) as [number, number];
      return (x - 30) ** 2 + (y - 30) ** 2;
    };
    const kept = new Set(ids(got));
    const maxKept = Math.max(...[...kept].map(dist));
    const minDropped = Math.min(...full.filter((t) => !kept.has(t)).map(dist));
    expect(maxKept).toBeLessThanOrEqual(minDropped);
  });

  it("3000 tiles in the description: a call takes at most 2 ms (median of batches)", () => {
    const raw = bigManifest(3000, "curiosity");
    const m = parseManifest(raw, "curiosity")!;
    const lv = raw.levels[0]!;
    const kx = KX.curiosity;
    const v: View = {
      W: 1280,
      H: 800,
      ppu: 1 / lv.dlat,
      cx: (raw.origin.lon + 30 * 512 * lv.dlon) * kx,
      cy: -(raw.origin.lat - 25 * 512 * lv.dlat),
    };
    visibleTiles(m, 7, v, kx); // warm-up
    // A call costs microseconds, so 2 ms is a generous bound for the AC-7 intent (no scan of all tiles per
    // frame). The median of per-batch means ignores a batch hit by a GC pause or a busy CI core.
    const perCall: number[] = [];
    for (let b = 0; b < 9; b++) {
      const n = 50;
      const t0 = performance.now();
      for (let i = 0; i < n; i++) visibleTiles(m, 7, v, kx);
      perCall.push((performance.now() - t0) / n);
    }
    perCall.sort((a, b) => a - b);
    expect(perCall[4]!).toBeLessThanOrEqual(2);
  });
});

describe("AC-8 tile corners agree with project() (kx of Gale and Jezero)", () => {
  // The unit part: the tile grid of the description (spec ADR-2) is linear in degrees, so the tile that
  // contains a lon/lat point is found by the same arithmetic project() uses. The pixels of the <image>
  // elements are compared with project() in basemap-layer.test.tsx.
  it.each(ROVERS)(
    "%s: a tile grid step on the screen is 512 * dlat * ppu tall and 512 * dlon * ppu * kx wide",
    (rover) => {
      const raw = bigManifest(3000, rover);
      const lv = raw.levels[0]!;
      const kx = KX[rover];
      const v: View = { W: 800, H: 600, ppu: 90000, cx: raw.origin.lon * kx, cy: -raw.origin.lat };
      const [x0, y0] = project(v, kx, raw.origin.lon, raw.origin.lat);
      const [x1, y1] = project(
        v,
        kx,
        raw.origin.lon + 512 * lv.dlon,
        raw.origin.lat - 512 * lv.dlat,
      );
      expect(x1 - x0).toBeCloseTo(512 * lv.dlon * kx * v.ppu, 6);
      expect(y1 - y0).toBeCloseTo(512 * lv.dlat * v.ppu, 6);
      // a Gale/Jezero pixel is near-square on the screen because kx ~ cos(lat_ref)
      const ratio = (512 * lv.dlon * kx * v.ppu) / (512 * lv.dlat * v.ppu);
      expect(ratio).toBeGreaterThan(0.99);
      expect(ratio).toBeLessThan(1.01);
    },
  );
});

describe("AC-9 parseManifest and tileHref", () => {
  const good = () => referenceManifest();

  it("the reference description is accepted and every tile href is /tiles/v1/curiosity/z/x/y.webp", () => {
    const m = parseManifest(good(), "curiosity");
    expect(m).not.toBeNull();
    for (const [z, x, y] of [
      [7, 0, 0],
      [7, 1, 0],
      [7, 0, 1],
      [5, 0, 0],
    ] as const) {
      expect(tileHref(m!, z, x, y)).toBe(`/tiles/v1/curiosity/${z}/${x}/${y}.webp`);
    }
  });

  it("accepts a description for the other rover under its own name", () => {
    const m = parseManifest(makeManifest("perseverance"), "perseverance");
    expect(m).not.toBeNull();
    expect(tileHref(m!, 7, 1, 0)).toMatch(/^\/tiles\/v1\/perseverance\/7\/1\/0\.webp$/);
  });

  it("ignores unknown extra fields", () => {
    const raw = { ...good(), future_field: { a: 1 } } as unknown;
    expect(parseManifest(raw, "curiosity")).not.toBeNull();
  });

  const bad: [string, (m: Record<string, unknown>) => void][] = [
    ["format 2", (m) => (m.format = 2)],
    ["format 0", (m) => (m.format = 0)],
    ["format is a string", (m) => (m.format = "1")],
    ["rover of another rover", (m) => (m.rover = "perseverance")],
    ["tile_px 256", (m) => (m.tile_px = 256)],
    ["ext png", (m) => (m.ext = "png")],
    ["ext jpg", (m) => (m.ext = "jpg")],
    ["base without version", (m) => (m.base = "curiosity")],
    ["base with a capital v", (m) => (m.base = "V1/curiosity")],
    ["base of another rover shape", (m) => (m.base = "v1/curiosity2")],
    ["base with a parent directory", (m) => (m.base = "v1/curiosity/../x")],
    ["base is an absolute URL", (m) => (m.base = "https://tiles.example/v1/curiosity")],
    ["base is protocol-relative", (m) => (m.base = "//tiles.example/v1/curiosity")],
    ["base is an absolute path", (m) => (m.base = "/v1/curiosity")],
    ["ext is a URL", (m) => (m.ext = "https://tiles.example/x.webp")],
    ["z below 0", (m) => ((m.levels as { z: number }[])[0]!.z = -1)],
    ["z above 12", (m) => ((m.levels as { z: number }[])[0]!.z = 13)],
    ["z is not an integer", (m) => ((m.levels as { z: number }[])[0]!.z = 5.5)],
    ["levels is not a list", (m) => (m.levels = {})],
    ["rows is not an object", (m) => ((m.levels as { rows: unknown }[])[0]!.rows = [])],
    ["credit is not a string", (m) => (m.credit = 42)],
    ...["format", "rover", "base", "tile_px", "ext", "lat_ref", "origin", "levels", "credit"].map(
      (k): [string, (m: Record<string, unknown>) => void] => [`no ${k}`, (m) => delete m[k]],
    ),
  ];
  it.each(bad)("%s: null", (_name, mutate) => {
    const m = good() as unknown as Record<string, unknown>;
    mutate(m);
    expect(parseManifest(m, "curiosity")).toBeNull();
  });

  it.each([null, undefined, 42, "text", [], {}, true])("not an object (%j): null", (v) => {
    expect(parseManifest(v, "curiosity")).toBeNull();
  });

  it("z=0 and z=12 are the allowed edges", () => {
    const raw = good();
    raw.levels[0]!.z = 0;
    raw.levels[1]!.z = 12;
    expect(parseManifest(raw, "curiosity")).not.toBeNull();
  });

  describe("numeric validation of levels and rows", () => {
    type Lv = { dlat: number; dlon: number; m_per_px: number; rows: Record<string, unknown> };
    const lvOf = (m: ManifestJson) => m.levels[1]! as unknown as Lv;
    const cases: [string, (m: ManifestJson) => void][] = [
      ["row key is not an integer (1.5)", (m) => (lvOf(m).rows = { "1.5": [[0, 0]] })],
      ["row key is negative", (m) => (lvOf(m).rows = { "-1": [[0, 0]] })],
      ["row key is exponent notation", (m) => (lvOf(m).rows = { "1e3": [[0, 0]] })],
      ["x_from is not an integer", (m) => (lvOf(m).rows = { "0": [[0.5, 1]] })],
      ["x_to is not an integer", (m) => (lvOf(m).rows = { "0": [[0, 1.5]] })],
      ["x_from is negative", (m) => (lvOf(m).rows = { "0": [[-1, 1]] })],
      ["x_to is negative", (m) => (lvOf(m).rows = { "0": [[-3, -1]] })],
      ["x_from > x_to", (m) => (lvOf(m).rows = { "0": [[3, 1]] })],
      [
        "dlat is below 1e-7 (m_per_px kept consistent)",
        (m) => {
          lvOf(m).dlat = 1e-8;
          lvOf(m).m_per_px = 1e-8 * SRC_M_PER_DEG;
        },
      ],
      ["dlon is below 1e-7", (m) => (lvOf(m).dlon = 1e-8)],
      ["dlat is inconsistent with m_per_px (three times too large)", (m) => (lvOf(m).dlat *= 3)],
      ["dlat is inconsistent with m_per_px (ten times too small)", (m) => (lvOf(m).dlat /= 10)],
      ["absurd total tile count in one row", (m) => (lvOf(m).rows = { "0": [[0, 50_000_000]] })],
      [
        "absurd total tile count over many ranges",
        (m) => {
          const ranges: [number, number][] = [];
          for (let i = 0; i < 200; i++) ranges.push([i * 1_000_000, i * 1_000_000 + 999_999]);
          lvOf(m).rows = { "0": ranges };
        },
      ],
      [
        "absurd row range (a row far away)",
        (m) => (lvOf(m).rows = { "0": [[0, 0]], "99999999": [[0, 0]] }),
      ],
    ];
    it.each(cases)("%s: null", (_name, mutate) => {
      const raw = referenceManifest();
      mutate(raw);
      expect(parseManifest(raw, "curiosity")).toBeNull();
    });

    it("visibleTiles on such a description (parse bypassed) does not hang", () => {
      // dlat/dlon of 1e-12 would make a naive scan of the view walk billions of rows and columns
      const m: Basemap = {
        rover: "curiosity",
        base: "v1/curiosity",
        tilePx: 512,
        origin: { lon: 137.29, lat: -4.54 },
        levels: [
          {
            z: 7,
            m_per_px: 1e-12 * SRC_M_PER_DEG,
            dlat: 1e-12,
            dlon: 1e-12,
            rows: { "0": [[0, 2_000_000_000]], "1": [[0, 2_000_000_000]], "99999999": [[0, 5]] },
          },
        ],
        credit: "x",
      };
      const kx = KX.curiosity;
      const v: View = { W: 1280, H: 800, ppu: 5000, cx: 137.29 * kx, cy: 4.54 };
      const t0 = performance.now();
      const got = visibleTiles(m, 7, v, kx);
      expect(performance.now() - t0).toBeLessThan(1000);
      expect(got.length).toBeLessThanOrEqual(48);
    });
  });
});

describe("loadBasemap", () => {
  const stubFetch = (impl: (url: string, init?: RequestInit) => Promise<Response>) => {
    const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
      impl(String(input), init),
    );
    vi.stubGlobal("fetch", fn);
    return fn;
  };
  const ok = (body: unknown) =>
    new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });

  it("reads /tiles/{rover}.json from the same origin and parses it", async () => {
    const fn = stubFetch(async () => ok(referenceManifest()));
    const ctl = new AbortController();
    const m = await loadBasemap("curiosity", ctl.signal);
    expect(m).not.toBeNull();
    const [url, init] = fn.mock.calls[0]!;
    expect(String(url)).toBe("/tiles/curiosity.json");
    expect(init?.signal).toBe(ctl.signal);
  });

  it("404 (a rover without a description, or no Caddy): null, no throw", async () => {
    stubFetch(async () => new Response("<html>not found</html>", { status: 404 }));
    expect(await loadBasemap("spirit", new AbortController().signal)).toBeNull();
  });

  it("network error: null", async () => {
    stubFetch(async () => {
      throw new TypeError("Failed to fetch");
    });
    expect(await loadBasemap("curiosity", new AbortController().signal)).toBeNull();
  });

  it("an HTML page with status 200 (the app's fallback page): null", async () => {
    stubFetch(async () => new Response("<!doctype html><title>Sol Index</title>", { status: 200 }));
    expect(await loadBasemap("curiosity", new AbortController().signal)).toBeNull();
  });

  it("a valid JSON of the wrong shape or another rover: null", async () => {
    stubFetch(async () => ok({ ...referenceManifest(), format: 9 }));
    expect(await loadBasemap("curiosity", new AbortController().signal)).toBeNull();
    stubFetch(async () => ok(referenceManifest()));
    expect(await loadBasemap("perseverance", new AbortController().signal)).toBeNull();
  });
});

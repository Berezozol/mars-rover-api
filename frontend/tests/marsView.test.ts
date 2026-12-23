// Stage 25 (docs/proposals/stage-25-whole-mars.md), AC-2 / AC-3 / AC-5 (units): the address of the /mars screen and
// the longitude helpers of `src/lib/marsView.ts`, and the reference table of landing sites. Written from the spec
// (sections 6.2 and 7), not from the implementation. Tests are named `mars AC-N`.
// Assumed signatures (the spec fixes only the names): `parseMarsQuery(search: string)` returns `{ lat, lon, z }` with
// `null` (or `undefined`) for a missing or invalid parameter; `marsQuery({ lat, lon, z })` returns a query string.
import { describe, expect, it } from "vitest";
import { wrapTiles } from "../src/lib/basemap";
import { LANDING_SITES } from "../src/lib/landingSites";
import { marsQuery, parseMarsQuery, toEast360, worldCopies, wrapLon } from "../src/lib/marsView";

const absent = (v: unknown) => v === null || v === undefined;
const params = (q: string) => new URLSearchParams(q.replace(/^\?/, ""));

describe("mars AC-2: parseMarsQuery", () => {
  it("reads valid lat, lon and z", () => {
    const r = parseMarsQuery("?lat=-4.59&lon=137.44&z=6");
    expect(r.lat).toBeCloseTo(-4.59, 6);
    expect(r.lon).toBeCloseTo(137.44, 6);
    expect(r.z).toBeCloseTo(6, 6);
  });

  it("works without the leading question mark and with a fractional z", () => {
    const r = parseMarsQuery("lat=10&lon=-20.5&z=3.5");
    expect(r.lat).toBe(10);
    expect(r.lon).toBe(-20.5);
    expect(r.z).toBe(3.5);
  });

  it("accepts the edges of the ranges", () => {
    expect(parseMarsQuery("?lat=90&lon=180&z=10")).toMatchObject({ lat: 90, lon: 180, z: 10 });
    expect(parseMarsQuery("?lat=-90&lon=-180&z=-5")).toMatchObject({ lat: -90, lon: -180, z: -5 });
  });

  it.each([
    ["?z=-3.33", -3.33],
    ["?z=-5", -5],
    ["?z=-0.1", -0.1],
    ["?z=0", 0],
  ])("review P2-8: reads a negative z (%s)", (q, z) => {
    expect(parseMarsQuery(q).z).toBeCloseTo(z, 6);
  });

  it.each([
    ["lat", "?lat=90.01"],
    ["lat", "?lat=-91"],
    ["lat", "?lat=abc"],
    ["lat", "?lat="],
    ["lat", "?lat=NaN"],
    ["lat", "?lat=Infinity"],
    ["lon", "?lon=180.5"],
    ["lon", "?lon=-181"],
    ["lon", "?lon=east"],
    ["lon", "?lon="],
    ["z", "?z=-5.1"],
    ["z", "?z=-6"],
    ["z", "?z=10.5"],
    ["z", "?z=11"],
    ["z", "?z=--1"],
    ["z", "?z=big"],
    ["z", "?z="],
  ] as const)("ignores an invalid %s (%s)", (key, q) => {
    expect(absent(parseMarsQuery(q)[key])).toBe(true);
  });

  it("ignores only the bad parameter and keeps the good ones", () => {
    const r = parseMarsQuery("?lat=999&lon=10&z=abc");
    expect(absent(r.lat)).toBe(true);
    expect(r.lon).toBe(10);
    expect(absent(r.z)).toBe(true);
  });

  it("gives nothing for an empty or unrelated query", () => {
    for (const q of ["", "?", "?foo=bar&lat"]) {
      const r = parseMarsQuery(q);
      expect([r.lat, r.lon, r.z].every(absent)).toBe(true);
    }
  });
});

describe("mars AC-2: marsQuery", () => {
  it("writes lat, lon and z", () => {
    const p = params(marsQuery({ lat: -4.59, lon: 137.44, z: 6 }));
    expect(Number(p.get("lat"))).toBeCloseTo(-4.59, 2);
    expect(Number(p.get("lon"))).toBeCloseTo(137.44, 2);
    expect(Number(p.get("z"))).toBe(6);
  });

  it.each([
    [6.04567, "6.05"],
    [6, "6"],
    [6.5, "6.5"],
    [6.001, "6"],
    [-3.3333, "-3.33"],
    [-4, "-4"],
    [-1.5, "-1.5"],
    [0, "0"],
    [-0.001, "0"],
  ])("review P2-8: writes z=%s as %s (two digits, negative too, no extra zeros)", (z, want) => {
    expect(params(marsQuery({ lat: 0, lon: 0, z })).get("z")).toBe(want);
  });

  it("review P2-8: marsQuery -> parseMarsQuery keeps the scale within 5 % for z from -4 to 9", () => {
    for (let i = 0; i <= 1300; i++) {
      const z = -4 + i * 0.01 + 0.0037;
      if (z > 9) break;
      const back = parseMarsQuery(marsQuery({ lat: 0, lon: 0, z })).z;
      expect(back, `z=${z}`).toBeDefined();
      expect(Math.abs(2 ** (back! - z) - 1), `z=${z} -> ${back}`).toBeLessThanOrEqual(0.05);
    }
  });

  it("round-trips through parseMarsQuery", () => {
    const back = parseMarsQuery(marsQuery({ lat: 18.4446, lon: 77.4509, z: 4.5 }));
    expect(back.lat).toBeCloseTo(18.4446, 2);
    expect(back.lon).toBeCloseTo(77.4509, 2);
    expect(back.z).toBeCloseTo(4.5, 1);
  });
});

describe("mars AC-3: longitude helpers", () => {
  it.each([
    [0, 0],
    [10, 10],
    [180, 180],
    [-180, -180],
    [190, -170],
    [-190, 170],
    [360, 0],
    [370, 10],
    [-0.05, -0.05],
    [719.95, -0.05],
    [720 + 30, 30],
    [-720 - 30, -30],
  ])("wrapLon(%s) = %s", (input, want) => {
    const got = wrapLon(input);
    // +180 and -180 are the same meridian
    expect(Math.abs(got - want) < 1e-9 || (Math.abs(got) === 180 && Math.abs(want) === 180)).toBe(
      true,
    );
    expect(got).toBeGreaterThanOrEqual(-180);
    expect(got).toBeLessThanOrEqual(180);
  });

  it("wrapLon is stable for a drag of 720 degrees east", () => {
    for (const start of [-179.9, -0.05, 0, 137.44, 179.9]) {
      expect(wrapLon(start + 720)).toBeCloseTo(wrapLon(start), 9);
    }
  });

  it.each([
    [-0.05, 359.95],
    [0, 0],
    [137.44, 137.44],
    [-180, 180],
    [-5.527, 354.473],
    [-90, 270],
  ])("toEast360(%s) = %s", (input, want) => {
    expect(toEast360(input)).toBeCloseTo(want, 9);
  });

  it("toEast360 stays in 0..360", () => {
    for (const lon of [-180, -179.99, -0.0001, 0, 0.0001, 179.99, 180]) {
      const v = toEast360(lon);
      expect(v).toBeGreaterThanOrEqual(0);
      expect(v).toBeLessThanOrEqual(360);
    }
  });

  it.each([
    [10, 20, [0]],
    [350, 370, [0, 1]],
    [-10, 10, [-1, 0]],
    [330, 390, [0, 1]],
  ])("worldCopies(%s, %s) lists the copies of the world the view touches (%j)", (a, b, want) => {
    expect(worldCopies(a, b)).toEqual(want);
  });

  it("worldCopies never lists many copies for an absurdly wide view", () => {
    expect(worldCopies(-1e9, 1e9).length).toBeLessThanOrEqual(8);
    expect(worldCopies(NaN, 10).length).toBeGreaterThan(0);
  });

  it("wrapTiles tags the tiles of one copy of the world with k, keeps their order and does not change the input", () => {
    const tiles = [
      { z: 6, x: 0, y: 3 },
      { z: 6, x: 41, y: 3 },
    ];
    const out = wrapTiles(tiles, 1);
    expect(out).toEqual([
      { z: 6, x: 0, y: 3, k: 1 },
      { z: 6, x: 41, y: 3, k: 1 },
    ]);
    expect(tiles[0]).toEqual({ z: 6, x: 0, y: 3 });
    expect(wrapTiles([], 0)).toEqual([]);
  });
});

describe("mars AC-5: landing sites table", () => {
  const WANT: Record<string, [number, number]> = {
    curiosity: [-4.5895, 137.4417],
    perseverance: [18.4446, 77.4509],
    spirit: [-14.572, 175.478],
    opportunity: [-1.946, -5.527],
  };

  it("has the four rovers, once each", () => {
    expect(LANDING_SITES.map((s) => s.rover).sort()).toEqual(Object.keys(WANT).sort());
  });

  it.each(Object.entries(WANT))(
    "%s: coordinates, east longitude -180..180, a name and a source",
    (id, [lat, lon]) => {
      const s = LANDING_SITES.find((x) => x.rover === id)!;
      expect(s.lat).toBeCloseTo(lat, 2);
      expect(s.lon).toBeCloseTo(lon, 2);
      expect(s.lon).toBeGreaterThanOrEqual(-180);
      expect(s.lon).toBeLessThanOrEqual(180);
      expect(s.site.trim()).not.toBe("");
      expect(s.source.trim()).not.toBe("");
    },
  );
});

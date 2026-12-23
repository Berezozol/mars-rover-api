// Stage 25, AC-3: the last column of `mars` holds a full tile width (its picture goes on past 360 degrees),
// so it must be drawn at full width, under column 0 of the next copy of the world.
import { describe, expect, it } from "vitest";
import {
  globalTileBounds,
  globalTileImageBounds,
  nCols,
  tileWidthDeg,
} from "../src/lib/globalGrid";
import { MIN_VIEW_KM, scaleBar, WHOLE_MARS_Z } from "../src/lib/mapgeo";

describe("mars AC-3 the last column before 360 degrees", () => {
  it.each([
    [0, 0],
    [0, 1],
    [2, 6],
    [5, 50],
    [8, 434],
  ])("z%i row %i: the picture is one full tile wide, the grid cell stays clipped", (z, y) => {
    const x = nCols(z, y) - 1;
    const cell = globalTileBounds(z, y, x);
    const picture = globalTileImageBounds(z, y, x);
    expect(cell.east).toBe(360);
    expect(picture.west).toBe(cell.west);
    expect(picture.east - picture.west).toBeCloseTo(tileWidthDeg(z, y), 9);
    expect(picture.east).toBeGreaterThanOrEqual(360);
  });

  it("other columns: picture and cell are the same", () => {
    const a = globalTileBounds(3, 10, 2);
    const b = globalTileImageBounds(3, 10, 2);
    expect(b.east).toBeCloseTo(a.east, 9);
    expect({ ...b, east: 0 }).toEqual({ ...a, east: 0 });
  });
});

describe("scale bar of the whole planet", () => {
  it("uses a round length that is readable at 1 280 px (360 degrees in 1 166 px)", () => {
    const bar = scaleBar(1166 / 360, 130);
    expect(bar.km).toBe(2000);
    expect(bar.px).toBeGreaterThan(65);
    expect(bar.px).toBeLessThanOrEqual(130);
  });
});

describe("the Whole Mars link of the rover maps", () => {
  it.each([
    [1166, 1000],
    [341, 500],
  ])("map %i px wide: opens a view of at least %i km, wider than the rover map", (w, km) => {
    const metersPerPx = 6144 / 2 ** WHOLE_MARS_Z;
    const width = (w * metersPerPx) / 1000;
    expect(width).toBeGreaterThanOrEqual(km);
    expect(width).toBeGreaterThan(MIN_VIEW_KM);
  });
});

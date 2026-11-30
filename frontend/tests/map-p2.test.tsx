// docs/proposals/frontend-map-p2-followup.md, AC-1..AC-3. Component part: what jsdom can tell (no layout: the map
// uses its default 600 x 440 area). Geometry at 375 / 1280 px is in e2e/map-p2.spec.ts. Tests are named `map-p2 AC-N`.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import type { Waypoint } from "../src/api/types";
import { curiosity, mockApi, perseverance, spirit, ingenuity } from "./helpers";

vi.mock("@google/model-viewer", () => ({}));

const wp = (sol: number, site: number, drive: number, lon: number, lat: number): Waypoint => ({
  sol,
  site,
  drive,
  lon,
  lat,
  elev_geoid: -2489.7,
  easting: null,
  northing: null,
  roll: null,
  pitch: null,
  yaw: null,
  tilt: null,
  dist_m: 112.4,
  dist_total_m: 33874.9,
});

function routeApp(path: string, rover: "perseverance" | "curiosity", stops: Waypoint[]) {
  const last = stops[stops.length - 1]!;
  mockApi({
    "/api/v2/rovers": { items: [perseverance, curiosity, spirit, ingenuity] },
    [`/api/v2/rovers/${rover}/traverse`]: {
      type: "FeatureCollection",
      rover,
      available: true,
      updated_at: "2026-10-28T15:05:03Z",
      source_max_sol: last.sol,
      features: stops.slice(1).map((s, i) => ({
        type: "Feature",
        geometry: {
          type: "LineString",
          coordinates: [
            [stops[i]!.lon, stops[i]!.lat],
            [s.lon, s.lat],
          ],
        },
        properties: { sol: s.sol, length_m: 20 },
      })),
    },
    [`/api/v2/rovers/${rover}/location`]: (url: URL) => ({
      rover,
      available: true,
      updated_at: "2026-10-28T15:05:06Z",
      source_max_sol: last.sol,
      items: url.searchParams.get("latest") === "true" ? [last] : stops,
    }),
    "/api/v2/rovers/perseverance/photos": { items: [], page: 1, per_page: 24, total: 0 },
    "/api/v2/rovers/perseverance/cameras": { items: [] },
    "/api/v2/rovers/curiosity/cameras": { items: [] },
    // the near-a-point mode asks for the photos around the point
    "/api/v2/photos": { items: [], page: 1, per_page: 24, total: 0, nearest_sols: null },
    "/api/v2/rovers/perseverance/samples": {
      rover: "perseverance",
      source_url: "https://science.nasa.gov/mission/mars-2020-perseverance/mars-rock-samples/",
      source_updated_at: null,
      updated_at: null,
      items: [],
    },
  });
  window.history.replaceState(null, "", path);
  return render(<App />);
}

const svgOf = () => screen.getByRole("img", { name: /route with \d+ stops/ });
const svgTexts = () => [...svgOf().querySelectorAll("text")].map((t) => t.textContent ?? "");

// ---------------------------------------------------------------------------------------------- AC-1

/** Stops of sols 10-40 close together, a stop of sol 1206 a bit away, the latest stop (sol 2022) far from all. */
const far = [
  wp(10, 1, 0, 77.0, 18.0),
  wp(20, 2, 4, 77.002, 18.001),
  wp(30, 3, 8, 77.003, 18.002),
  wp(40, 4, 12, 77.004, 18.004),
  wp(1206, 55, 340, 77.01, 18.01),
  wp(2022, 90, 600, 77.5, 18.3),
];

const labelState = () => {
  const svg = svgOf();
  const label = svg.querySelector("text.latest-label");
  const mark = svg.querySelector(".latest-mark");
  return { label, mark };
};

/** The label is either absent together with its marker, or next to a marker inside the 600 x 440 canvas. */
function expectConsistent() {
  const { label, mark } = labelState();
  if (!mark) {
    expect(label, "no label without a marker").toBeNull();
    return;
  }
  const t = /translate\(([-\d.]+) ([-\d.]+)\)/.exec(
    mark.parentElement!.getAttribute("transform") ?? "",
  )!;
  const mx = Number(t[1]);
  const my = Number(t[2]);
  if (mx < 0 || mx > 600 || my < 0 || my > 440) {
    expect(label, "the marker is outside the canvas: no label").toBeNull();
    return;
  }
  expect(label, "the marker is in the canvas: the label is there").toBeTruthy();
  expect(label!.textContent).toBe("Latest stop · sol 2022");
  expect(Math.abs(Number(label!.getAttribute("x")) - mx)).toBeLessThanOrEqual(150);
  expect(Math.abs(Number(label!.getAttribute("y")) - my)).toBeLessThanOrEqual(150);
}

describe("map-p2 AC-1 the 'Latest stop' label needs a visible marker", () => {
  it("map-p2 AC-1 whole route: the marker is in the canvas and the label is next to it", async () => {
    routeApp("/rovers/perseverance/map", "perseverance", far);
    await screen.findByRole("table");
    const { label, mark } = labelState();
    expect(mark).toBeTruthy();
    expect(label?.textContent).toBe("Latest stop · sol 2022");
    expectConsistent();
  });

  it("map-p2 AC-1 range 10-40: the latest stop is off the canvas, so is its label", async () => {
    routeApp("/rovers/perseverance/map?from_sol=10&to_sol=40", "perseverance", far);
    await screen.findByRole("table");
    await waitFor(() => expect(labelState().label).toBeNull());
    expect(svgTexts().some((t) => t.includes("Latest stop · sol"))).toBe(false);
    expectConsistent();
  });

  it("map-p2 AC-1 after two 'Zoom in' the far latest stop has no label", async () => {
    routeApp("/rovers/perseverance/map", "perseverance", far);
    await screen.findByRole("table");
    const zoom = screen.getByRole("button", { name: "Zoom in" });
    fireEvent.click(zoom);
    fireEvent.click(zoom);
    await waitFor(() => expect(labelState().label).toBeNull());
    expect(labelState().mark).toBeNull();
  });

  it("map-p2 AC-1 a far stop from the address: the label never hangs without its marker, also after two 'Zoom in'", async () => {
    routeApp("/rovers/perseverance/map?sol=1206&site=55&drive=340", "perseverance", far);
    await screen.findByRole("table");
    await waitFor(() => expect(screen.getByRole("region", { name: "Selected stop" })).toBeTruthy());
    expectConsistent();
    const zoom = screen.getByRole("button", { name: "Zoom in" });
    fireEvent.click(zoom);
    fireEvent.click(zoom);
    await waitFor(() => expect(labelState().label).toBeNull());
    expectConsistent();
  });
});

// ---------------------------------------------------------------------------------------------- AC-2

describe("map-p2 AC-2 grid labels have no minus sign", () => {
  const minus = /^[-−]/;

  it("map-p2 AC-2 southern latitude: 'N.N°S' with the absolute value", async () => {
    const south = [0, 1, 2, 3].map((i) =>
      wp(10 + i * 10, i + 1, i * 4, 137.4 + i * 0.002, -4.8 + i * 0.001),
    );
    routeApp("/rovers/curiosity/map", "curiosity", south);
    await screen.findByRole("table");
    const texts = svgTexts();
    for (const t of texts) expect(t.trim(), `label "${t}"`).not.toMatch(minus);
    const lats = texts.filter((t) => /°[NS]$/.test(t));
    expect(lats.length).toBeGreaterThan(0);
    for (const t of lats) expect(t).toMatch(/^\d+(\.\d+)?°S$/);
    expect(lats.some((t) => t.startsWith("4.8"))).toBe(true);
  });

  it("map-p2 AC-2 near a point, southern latitude: no minus, 'N.N°S'", async () => {
    const south = [0, 1, 2, 3].map((i) =>
      wp(10 + i * 10, i + 1, i * 4, 137.4 + i * 0.002, -4.8 + i * 0.001),
    );
    routeApp("/rovers/curiosity/map?near=-4.798,137.404&radius_km=1", "curiosity", south);
    await screen.findByTestId("near-mode");
    await waitFor(() =>
      expect(
        document.querySelectorAll("[data-testid=near-mode] svg text.g-label").length,
      ).toBeGreaterThan(0),
    );
    const texts = [...document.querySelectorAll("[data-testid=near-mode] svg text.g-label")].map(
      (t) => t.textContent ?? "",
    );
    for (const t of texts) expect(t.trim(), `label "${t}"`).not.toMatch(minus);
    const lats = texts.filter((t) => /°[NS]$/.test(t));
    expect(lats.length).toBeGreaterThan(0);
    for (const t of lats) expect(t).toMatch(/^\d+(\.\d+)?°S$/);
  });

  it("map-p2 AC-2 near a point, western longitude: 'N.N°W', no leading minus", async () => {
    const west = [0, 1, 2, 3].map((i) =>
      wp(10 + i * 10, i + 1, i * 4, -10.5 + i * 0.002, 20 + i * 0.001),
    );
    routeApp("/rovers/curiosity/map?near=20.001,-10.498&radius_km=1", "curiosity", west);
    await screen.findByTestId("near-mode");
    const grid = () =>
      [...document.querySelectorAll("[data-testid=near-mode] svg text.g-label")].map(
        (t) => t.textContent ?? "",
      );
    await waitFor(() => expect(grid().length).toBeGreaterThan(0));
    const texts = grid();
    for (const t of texts) expect(t.trim(), `label "${t}"`).not.toMatch(minus);
    const lons = texts.filter((t) => /°[EW]$/.test(t));
    expect(lons.length).toBeGreaterThan(0);
    for (const t of lons) expect(t).toMatch(/^\d+(\.\d+)?°W$/);
    expect(lons.some((t) => t.startsWith("10.5"))).toBe(true);
  });

  it("map-p2 AC-2 western longitude:'N.N°W' with the absolute value", async () => {
    const west = [0, 1, 2, 3].map((i) =>
      wp(10 + i * 10, i + 1, i * 4, -10.5 + i * 0.002, 20 + i * 0.001),
    );
    routeApp("/rovers/curiosity/map", "curiosity", west);
    await screen.findByRole("table");
    const texts = svgTexts();
    for (const t of texts) expect(t.trim(), `label "${t}"`).not.toMatch(minus);
    const lons = texts.filter((t) => /°[EW]$/.test(t));
    expect(lons.length).toBeGreaterThan(0);
    for (const t of lons) expect(t).toMatch(/^\d+(\.\d+)?°W$/);
    expect(lons.some((t) => t.startsWith("10.5"))).toBe(true);
  });

  it("map-p2 AC-2 the equator and the prime meridian: zero is 'N' / 'E', never '-0' or 'S' / 'W'", async () => {
    const around = [-2, -1, 0, 1, 2].map((i) =>
      wp(10 + i * 10 + 20, i + 3, i + 2, i * 0.001, i * 0.001),
    );
    routeApp("/rovers/curiosity/map", "curiosity", around);
    await screen.findByRole("table");
    const texts = svgTexts();
    for (const t of texts) expect(t.trim()).not.toMatch(minus);
    const zeros = texts.filter((t) => /^0(\.0+)?°[NSEW]$/.test(t));
    for (const t of zeros) expect(t).toMatch(/°[NE]$/);
    expect(zeros.length, "the zero lines are labelled").toBeGreaterThan(0);
    // both sides of zero are present as absolute values with their hemisphere letters
    expect(texts.some((t) => /°S$/.test(t))).toBe(true);
    expect(texts.some((t) => /°W$/.test(t))).toBe(true);
  });
});

// ---------------------------------------------------------------------------------------------- AC-3

describe("map-p2 AC-3 the toolbar buttons have their full names", () => {
  it("map-p2 AC-3 with a range there are five buttons with the full accessible names", async () => {
    routeApp("/rovers/perseverance/map?from_sol=10&to_sol=40", "perseverance", far);
    await screen.findByRole("table");
    const bar = screen.getByRole("toolbar", { name: "Map controls" });
    const buttons = within(bar).getAllByRole("button");
    expect(buttons).toHaveLength(5);
    for (const name of ["Zoom out", "Zoom in", "Whole route", "Selected range", "Latest stop"]) {
      expect(within(bar).getByRole("button", { name }), name).toBeTruthy();
    }
  });

  it("map-p2 AC-3 the name of each text button contains the word that is visible on a phone", async () => {
    routeApp("/rovers/perseverance/map?from_sol=10&to_sol=40", "perseverance", far);
    await screen.findByRole("table");
    const bar = screen.getByRole("toolbar", { name: "Map controls" });
    const short: [string, string][] = [
      ["Whole route", "Route"],
      ["Selected range", "Range"],
      ["Latest stop", "Latest"],
    ];
    for (const [name, word] of short) {
      const b = within(bar).getByRole("button", { name });
      expect(name.toLowerCase()).toContain(word.toLowerCase());
      // the full label and the short one are both in the button's text, one of them is shown by CSS
      expect(b.textContent).toContain(name);
      expect(b.textContent).toContain(word);
    }
  });
});

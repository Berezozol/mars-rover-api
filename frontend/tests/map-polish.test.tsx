// Map and first-screen polish (docs/proposals/frontend-map-first-screen-polish.md). Component part: what jsdom can
// tell without layout (DOM, links, attributes, titles). The geometry is in e2e/map-polish.spec.ts.
// Written against the specification, not against the implementation. Tests are named `map-polish AC-N`.
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import type { Sample, Traverse, Waypoint } from "../src/api/types";
import {
  curiosity,
  detail,
  ingenuity,
  mockApi,
  page,
  perseverance,
  photo,
  spirit,
} from "./helpers";

vi.mock("@google/model-viewer", () => ({}));

function open(path: string) {
  window.history.replaceState(null, "", path);
  return render(<App />);
}

/** jsdom has no `matchMedia`; the pages treat that as a wide screen. This makes the width explicit. */
function narrowScreen() {
  vi.stubGlobal(
    "matchMedia",
    (query: string) =>
      ({
        matches: false,
        media: query,
        addEventListener: () => {},
        removeEventListener: () => {},
        addListener: () => {},
        removeListener: () => {},
        onchange: null,
        dispatchEvent: () => false,
      }) as unknown as MediaQueryList,
  );
  window.matchMedia = globalThis.matchMedia;
}

// ---------------------------------------------------------------------------------------------- map fixtures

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
const stops = [
  wp(10, 1, 0, 77.0, 18.0),
  wp(20, 2, 4, 77.002, 18.001),
  wp(30, 3, 8, 77.003, 18.002),
  wp(40, 4, 12, 77.004, 18.004),
];
const traverse: Traverse = {
  type: "FeatureCollection",
  rover: "perseverance",
  available: true,
  updated_at: "2026-10-28T15:05:03Z",
  source_max_sol: 40,
  features: [
    {
      type: "Feature",
      geometry: {
        type: "LineString",
        coordinates: [
          [77.0, 18.0],
          [77.004, 18.004],
        ],
      },
      properties: { sol: 40, length_m: 20 },
    },
  ],
};
// Two samples sealed at known stops: the legend then says "Sample sealed here", as on the live site.
const sampleAt = (n: number, w: Waypoint): Sample =>
  ({
    number: n,
    name: `Sample ${n}`,
    feature_name: null,
    sampling_location: "Jezero",
    status: "on_rover",
    current_location: "On the rover",
    sample_type: "rock_core",
    sample_type_label: "Rock core",
    rock_type: null,
    sealed_on: "2021-08-06",
    sol: w.sol,
    height_cm: null,
    height_note: null,
    dossier_url: null,
    total_photos: 5,
    location: {
      sol: w.sol,
      site: w.site,
      drive: w.drive,
      lat: w.lat,
      lon: w.lon,
      elev_geoid: w.elev_geoid,
      match: "exact",
    },
  }) as unknown as Sample;

/** Photos reach sol 52, positions end at sol 40: the note under the map is shown. */
function mapApp(path = "/rovers/perseverance/map") {
  const m = mockApi({
    "/api/v2/rovers": { items: [{ ...perseverance, max_sol: 52 }, curiosity, spirit, ingenuity] },
    "/api/v2/rovers/perseverance/traverse": traverse,
    "/api/v2/rovers/perseverance/location": (url: URL) => ({
      rover: "perseverance",
      available: true,
      updated_at: "2026-10-28T15:05:06Z",
      source_max_sol: 40,
      items: url.searchParams.get("latest") === "true" ? [stops[3]!] : stops,
    }),
    // the strip's link leads to Photos: its requests are answered too
    "/api/v2/rovers/perseverance/photos": page([], 0),
    "/api/v2/rovers/perseverance/cameras": { items: [] },
    "/api/v2/rovers/perseverance/samples": {
      rover: "perseverance",
      source_url: "https://science.nasa.gov/mission/mars-2020-perseverance/mars-rock-samples/",
      source_updated_at: null,
      updated_at: null,
      items: [sampleAt(1, stops[1]!), sampleAt(2, stops[2]!)],
    },
  });
  open(path);
  return m;
}

const legend = () => screen.getByRole("group", { name: "Legend" });
const selectStop = (sol: number, site: number, drive: number) =>
  fireEvent.click(
    screen.getByRole("button", {
      name: new RegExp(`^Select stop: sol ${sol}, site ${site}, drive ${drive}`),
    }),
  );

// ---------------------------------------------------------------------------------------------- AC-3

describe("map-polish AC-3 the toolbar and the Samples checkbox", () => {
  it("map-polish AC-3 without a range there is no 'Selected range' button; the other buttons stay", async () => {
    mapApp();
    await screen.findByRole("table");
    const bar = screen.getByRole("toolbar", { name: "Map controls" });
    expect(within(bar).queryByRole("button", { name: "Selected range" })).toBeNull();
    for (const name of ["Zoom out", "Zoom in", "Whole route", "Latest stop"]) {
      expect(within(bar).getByRole("button", { name })).toBeTruthy();
    }
  });

  it("map-polish AC-3 with a range 'Selected range' is there and enabled", async () => {
    mapApp("/rovers/perseverance/map?from_sol=20&to_sol=30");
    await screen.findByRole("table");
    const bar = screen.getByRole("toolbar", { name: "Map controls" });
    const btn = within(bar).getByRole("button", { name: "Selected range" }) as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
    // the fitting itself needs real layout: e2e/map-polish.spec.ts compares the drawing before and after
    fireEvent.click(btn);
    await act(async () => {});
    expect(screen.getByRole("img", { name: /route with 4 stops/ })).toBeTruthy();
    expect(btn.disabled).toBe(false);
  });

  it("map-polish AC-3 the Samples checkbox is in the legend, not in the toolbar, and hides and shows the markers", async () => {
    mapApp();
    await screen.findByRole("table");
    const bar = screen.getByRole("toolbar", { name: "Map controls" });
    expect(within(bar).queryByRole("checkbox")).toBeNull();
    const box = within(legend()).getByRole("checkbox", { name: "Samples" }) as HTMLInputElement;
    expect(box.checked).toBe(true);
    const svg = screen.getByRole("img", { name: /route with 4 stops/ });
    expect(svg.querySelectorAll("g.smp-g")).toHaveLength(2);
    expect(within(legend()).getByText("Sample sealed here")).toBeTruthy();
    fireEvent.click(box);
    expect(svg.querySelectorAll("g.smp-g")).toHaveLength(0);
    expect(within(legend()).queryByText("Sample sealed here")).toBeNull();
    // the checkbox itself stays in the legend, so that it can be switched back on
    fireEvent.click(within(legend()).getByRole("checkbox", { name: "Samples" }));
    expect(svg.querySelectorAll("g.smp-g")).toHaveLength(2);
  });

  it("map-polish AC-3 Tab order: the toolbar, then the canvas, then the Samples checkbox", async () => {
    mapApp();
    await screen.findByRole("table");
    const order = [
      ...document.querySelectorAll<HTMLElement>(
        '.mp-tools button, [data-testid="route-map-canvas"], .mp-legend input[type="checkbox"]',
      ),
    ];
    const canvas = screen.getByTestId("route-map-canvas");
    const box = within(legend()).getByRole("checkbox", { name: "Samples" });
    expect(order.indexOf(canvas)).toBeGreaterThan(0);
    expect(order.indexOf(box)).toBe(order.length - 1);
    expect(order.indexOf(canvas)).toBeLessThan(order.indexOf(box));
    for (const b of order.filter((n) => n.closest(".mp-tools"))) {
      expect(order.indexOf(b)).toBeLessThan(order.indexOf(canvas));
    }
  });
});

// ---------------------------------------------------------------------------------------------- AC-4

describe("map-polish AC-4 the strip of the selected stop under the canvas", () => {
  it("map-polish AC-4 no stop selected: no strip", async () => {
    mapApp();
    await screen.findByRole("table");
    expect(screen.queryByTestId("map-sel-strip")).toBeNull();
  });

  it("map-polish AC-4 a stop chosen in the list: the strip has the text and the same link as the panel", async () => {
    mapApp();
    await screen.findByRole("table");
    selectStop(20, 2, 4);
    const strip = await screen.findByTestId("map-sel-strip");
    expect(strip.textContent).toContain("Sol 20 · site 2 · drive 4");
    const link = within(strip).getByRole("link", { name: "Photos of sol 20" });
    expect(link.getAttribute("href")).toBe("/rovers/perseverance?sol=20");
    const panel = screen.getByRole("region", { name: "Selected stop" });
    // (a sample sealed at this stop adds a second "Photos of sol 20" link to the panel: take the main one)
    const panelLink = panel.querySelector<HTMLAnchorElement>("#open-photos")!;
    expect(panelLink.getAttribute("href")).toBe(link.getAttribute("href"));
    // the strip sits under the canvas and before the legend
    const canvas = screen.getByTestId("route-map-canvas");
    expect(canvas.compareDocumentPosition(strip) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(strip.compareDocumentPosition(legend()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // a click on the strip's link opens the photos of the sol
    fireEvent.click(link);
    await waitFor(() => expect(window.location.pathname).toBe("/rovers/perseverance"));
    expect(window.location.search).toBe("?sol=20");
  });

  it("map-polish AC-4 'Show on map' and the keyboard selection fill the strip; Escape (no selection) removes it", async () => {
    mapApp();
    await screen.findByRole("table");
    fireEvent.click(await screen.findByRole("button", { name: "Show on map" }));
    const strip = await screen.findByTestId("map-sel-strip");
    expect(strip.textContent).toContain("Sol 40 · site 4 · drive 12");
    expect(within(strip).getByRole("link", { name: "Photos of sol 40" })).toBeTruthy();
    const canvas = screen.getByTestId("route-map-canvas");
    fireEvent.keyDown(canvas, { key: "ArrowLeft" });
    await waitFor(() =>
      expect(screen.getByTestId("map-sel-strip").textContent).toContain(
        "Sol 30 · site 3 · drive 8",
      ),
    );
    fireEvent.keyDown(canvas, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("map-sel-strip")).toBeNull());
  });

  it("map-polish AC-4 a stop from the address is shown in the strip at once", async () => {
    mapApp("/rovers/perseverance/map?sol=30&site=3&drive=8");
    const strip = await screen.findByTestId("map-sel-strip");
    expect(strip.textContent).toContain("Sol 30 · site 3 · drive 8");
  });
});

// ---------------------------------------------------------------------------------------------- AC-5

describe("map-polish AC-5 the latest position card says nothing twice", () => {
  it("map-polish AC-5 section.latest-pos has no 'photos reach sol' line; the banner keeps the note", async () => {
    mapApp();
    const card = await screen.findByRole("region", { name: "Latest position" });
    expect(card.tagName).toBe("SECTION");
    expect(card.classList.contains("latest-pos")).toBe(true);
    expect(within(card).getByRole("button", { name: "Show on map" })).toBeTruthy();
    expect(card.textContent).not.toMatch(/photos reach sol/i);
    await screen.findByRole("table");
    const banner = document.querySelector(".banner")!;
    expect(banner.textContent).toMatch(/Photos reach sol 52/);
    expect(document.querySelectorAll(".latest-pos")).toHaveLength(1);
    expect(screen.getAllByText(/photos reach sol/i)).toHaveLength(1);
  });
});

// ---------------------------------------------------------------------------------------------- AC-6

describe("map-polish AC-6 the 'N active' badge is neutral and readable", () => {
  const toggleOf = () => document.querySelector<HTMLButtonElement>("button.filters-toggle")!;
  const check = () => {
    const toggle = toggleOf();
    const badge = toggle.querySelector(".badge")!;
    expect(badge, "the badge").toBeTruthy();
    expect(badge.classList.contains("badge-warn")).toBe(false);
    expect(badge.textContent).toMatch(/\d+ active/);
    // the accessible name is the visible text (axe label-content-name-mismatch): no aria-label override
    expect(toggle.hasAttribute("aria-label")).toBe(false);
  };

  it("map-polish AC-6 Photos: neutral badge, accessible name 'Filters 2 active'", async () => {
    narrowScreen();
    mockApi({
      "/api/v2/rovers": { items: [perseverance, curiosity] },
      "/api/v2/rovers/curiosity/cameras": { items: [] },
      "/api/v2/rovers/curiosity/photos": page([photo(1, { rover: "curiosity", sol: 344 })], 1),
    });
    open("/rovers/curiosity?sol=344&camera=NAVCAM_LEFT&sample_type=full");
    await screen.findAllByRole("img");
    check();
    expect(screen.getByRole("button", { name: "Filters 2 active" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Filters\d/ })).toBeNull();
  });

  it("map-polish AC-6 Search: neutral badge, accessible name 'Filters 1 active'", async () => {
    narrowScreen();
    mockApi({
      "/api/v2/rovers": { items: [perseverance, curiosity] },
      "/api/v2/rovers/perseverance/cameras": { items: [] },
      "/api/v2/rovers/curiosity/cameras": { items: [] },
      "/api/v2/photos": page([photo(1)], 1),
    });
    open("/search?sample_type=full");
    await screen.findByTestId("search-form");
    check();
    expect(screen.getByRole("button", { name: "Filters 1 active" })).toBeTruthy();
  });

  it("map-polish AC-6 Stats: neutral badge, accessible name 'Filters 1 active'", async () => {
    narrowScreen();
    mockApi({
      "/api/v2/rovers": { items: [perseverance, curiosity] },
      "/api/v2/rovers/perseverance/cameras": { items: [] },
      "/api/v2/rovers/curiosity/cameras": { items: [] },
      "/api/v2/photos/stats": {
        group_by: "rover",
        total_photos: 10,
        sols_with_photos: 1,
        first_date: "2021-02-19",
        last_date: "2026-11-06",
        groups: [],
      },
    });
    open("/stats?sample_type=full");
    await screen.findByTestId("stats-form");
    check();
    expect(screen.getByRole("button", { name: "Filters 1 active" })).toBeTruthy();
  });
});

// ---------------------------------------------------------------------------------------------- AC-7, AC-8, AC-9

function photosApp(path: string, items = 24, total = 60) {
  narrowScreen();
  const m = mockApi({
    "/api/v2/rovers": { items: [perseverance, curiosity] },
    "/api/v2/rovers/curiosity/cameras": { items: [] },
    "/api/v2/rovers/curiosity/photos": (url: URL) => {
      const per = Number(url.searchParams.get("per_page") ?? 24);
      return page(
        Array.from({ length: Math.min(per, items) }, (_, i) =>
          photo(100 + i, { rover: "curiosity", sol: 344, width: null, height: null }),
        ),
        total,
        1,
        per,
      );
    },
  });
  open(path);
  return m;
}

describe("map-polish AC-7 the empty Photos state names a stop filter only when there is one", () => {
  const empty = (path: string) => {
    narrowScreen();
    mockApi({
      "/api/v2/rovers": { items: [perseverance, curiosity] },
      "/api/v2/rovers/curiosity/cameras": { items: [] },
      "/api/v2/rovers/curiosity/photos": page([], 0),
    });
    open(path);
  };

  it("map-polish AC-7 a camera filter, no stop: no word about the stop filter", async () => {
    empty("/rovers/curiosity?sol=344&camera=MAHLI");
    await screen.findByText("No photos match these filters");
    expect(document.body.textContent).not.toMatch(/stop filter/i);
    expect(screen.getByRole("button", { name: "Reset filters" })).toBeTruthy();
  });

  it("map-polish AC-7 with `site` in the address the stop filter is named, as before", async () => {
    empty("/rovers/curiosity?sol=344&site=5&drive_from=0&drive_to=3");
    await screen.findByText("No photos match these filters");
    expect(document.body.textContent).toMatch(/stop filter/i);
  });
});

describe("map-polish AC-8 the previous-sol arrow above max_sol", () => {
  it("map-polish AC-8 sol 99999 (above max_sol 5066): ‹ leads to max_sol and keeps the camera and per_page", async () => {
    photosApp("/rovers/curiosity?sol=99999&camera=NAVCAM_LEFT&per_page=48", 0, 0);
    await screen.findByText(/No photos/);
    const prev = screen.getByRole("link", { name: "Previous sol" });
    const href = prev.getAttribute("href")!;
    expect(href).toContain("sol=5066");
    expect(href).not.toContain("sol=99998");
    expect(href).toContain("camera=NAVCAM_LEFT");
    expect(href).toContain("per_page=48");
    expect(screen.getByRole("link", { name: "Next sol" }).getAttribute("aria-disabled")).toBe(
      "true",
    );
    fireEvent.click(prev);
    await waitFor(() => expect(window.location.search).toContain("sol=5066"));
    expect(window.location.search).toContain("camera=NAVCAM_LEFT");
    expect(window.location.search).toContain("per_page=48");
  });

  it("map-polish AC-8 within max_sol both arrows step by one, as before", async () => {
    photosApp("/rovers/curiosity?sol=344&camera=NAVCAM_LEFT");
    await screen.findAllByRole("img");
    expect(screen.getByRole("link", { name: "Previous sol" }).getAttribute("href")).toContain(
      "sol=343",
    );
    expect(screen.getByRole("link", { name: "Next sol" }).getAttribute("href")).toContain(
      "sol=345",
    );
  });

  it("map-polish AC-8 on max_sol itself › is off and ‹ goes to max_sol - 1", async () => {
    photosApp("/rovers/curiosity?sol=5066");
    await screen.findAllByRole("img");
    expect(screen.getByRole("link", { name: "Previous sol" }).getAttribute("href")).toContain(
      "sol=5065",
    );
    expect(screen.getByRole("link", { name: "Next sol" }).getAttribute("aria-disabled")).toBe(
      "true",
    );
  });
});

describe("map-polish AC-9 the first tiles of Photos load eagerly", () => {
  it("map-polish AC-9 Photos: 6 eager, 18 lazy", async () => {
    photosApp("/rovers/curiosity?sol=344");
    await screen.findAllByRole("img");
    const imgs = [...document.querySelectorAll<HTMLImageElement>(".photo-grid img")];
    expect(imgs).toHaveLength(24);
    expect(imgs.slice(0, 6).map((i) => i.getAttribute("loading"))).toEqual(Array(6).fill("eager"));
    expect(imgs.slice(6).map((i) => i.getAttribute("loading"))).toEqual(Array(18).fill("lazy"));
    // alt and reserved size stay
    for (const i of imgs) {
      expect(i.getAttribute("alt")).toBeTruthy();
      expect(i.getAttribute("width")).toBeTruthy();
    }
  });

  it("map-polish AC-9 Photos with fewer than 6 photos: all eager", async () => {
    photosApp("/rovers/curiosity?sol=344", 3, 3);
    await screen.findAllByRole("img");
    const imgs = [...document.querySelectorAll<HTMLImageElement>(".photo-grid img")];
    expect(imgs.map((i) => i.getAttribute("loading"))).toEqual(["eager", "eager", "eager"]);
  });

  it("map-polish AC-9 Search keeps every tile lazy", async () => {
    mockApi({
      "/api/v2/rovers": { items: [perseverance, curiosity] },
      "/api/v2/rovers/perseverance/cameras": { items: [] },
      "/api/v2/rovers/curiosity/cameras": { items: [] },
      "/api/v2/photos": page(
        Array.from({ length: 12 }, (_, i) => photo(300 + i)),
        12,
      ),
    });
    open("/search?sol=2031");
    await screen.findAllByRole("img");
    const imgs = [...document.querySelectorAll<HTMLImageElement>(".photo-grid img")];
    expect(imgs.length).toBeGreaterThan(6);
    for (const i of imgs) expect(i.getAttribute("loading")).toBe("lazy");
  });
});

// ---------------------------------------------------------------------------------------------- AC-10

describe("map-polish AC-10 the keys are announced on the Newer and Older links", () => {
  const photoApp = (inSol: { newer_id: number | null; older_id: number | null }) => {
    mockApi({
      "/api/v2/rovers": { items: [perseverance] },
      "/api/v2/photos/50": detail(50, { in_sol: { position: 2, total: 5, ...inSol } }),
    });
    open("/photos/50");
  };

  it("map-polish AC-10 both neighbours: Newer has ArrowLeft, Older has ArrowRight, titles name the key", async () => {
    photoApp({ newer_id: 49, older_id: 51 });
    const seq = await screen.findByRole("navigation", { name: /Photos on sol/ });
    const newer = within(seq).getByRole("link", { name: /Newer/ });
    const older = within(seq).getByRole("link", { name: /Older/ });
    expect(newer.getAttribute("aria-keyshortcuts")).toBe("ArrowLeft");
    expect(older.getAttribute("aria-keyshortcuts")).toBe("ArrowRight");
    expect(newer.getAttribute("title")).toMatch(/←|Left/i);
    expect(older.getAttribute("title")).toMatch(/→|Right/i);
  });

  it("map-polish AC-10 at the edge of the sol the missing link has neither attribute", async () => {
    photoApp({ newer_id: null, older_id: 51 });
    const seq = await screen.findByRole("navigation", { name: /Photos on sol/ });
    expect(within(seq).queryByRole("link", { name: /Newer/ })).toBeNull();
    const edge = [...seq.querySelectorAll(".btn")].find((n) => /Newer/.test(n.textContent ?? ""))!;
    expect(edge.hasAttribute("aria-keyshortcuts")).toBe(false);
    expect(edge.hasAttribute("title")).toBe(false);
    // the other side keeps its attributes
    expect(within(seq).getByRole("link", { name: /Older/ }).getAttribute("aria-keyshortcuts")).toBe(
      "ArrowRight",
    );
  });
});

// ---------------------------------------------------------------------------------------------- AC-11

describe("map-polish AC-11 the tab title of a rover page", () => {
  const rovers = {
    "/api/v2/rovers": { items: [perseverance, curiosity, spirit, ingenuity] },
  };
  const photosApi = {
    "/api/v2/rovers/perseverance/photos": page([photo(1)], 1),
    "/api/v2/rovers/perseverance/cameras": { items: [] },
  };

  it.each(["/rovers/nosuch", "/rovers/nosuch/map", "/rovers/nosuch/timeline"])(
    "map-polish AC-11 %s: 'Page not found — Sol Index'",
    async (path) => {
      mockApi(rovers);
      open(path);
      await screen.findByRole("heading", { level: 1, name: "Rover not found" });
      await waitFor(() => expect(document.title).toBe("Page not found — Sol Index"));
    },
  );

  it("map-polish AC-11 Photos shows the display name, not the id", async () => {
    mockApi({ ...rovers, ...photosApi });
    open("/rovers/perseverance");
    await screen.findAllByRole("img");
    await waitFor(() => expect(document.title).toBe("Perseverance photos from Mars — Sol Index"));
  });

  it("map-polish AC-11 Route map shows the display name, not the id", async () => {
    mockApi({
      ...rovers,
      "/api/v2/rovers/curiosity/traverse": { ...traverse, rover: "curiosity" },
      "/api/v2/rovers/curiosity/location": (url: URL) => ({
        rover: "curiosity",
        available: true,
        updated_at: "2026-10-28T15:05:06Z",
        source_max_sol: 40,
        items: url.searchParams.get("latest") === "true" ? [stops[3]!] : stops,
      }),
    });
    open("/rovers/curiosity/map");
    await screen.findByRole("table");
    await waitFor(() => expect(document.title).toBe("Curiosity route map on Mars — Sol Index"));
  });

  it("map-polish AC-11 Timeline shows the display name", async () => {
    mockApi({
      ...rovers,
      "/api/v2/rovers/perseverance/manifest": { rover: perseverance, sols: [] },
    });
    open("/rovers/perseverance/timeline");
    await waitFor(() => expect(document.title).toBe("Perseverance mission timeline — Sol Index"));
  });

  it("map-polish AC-11 Samples shows the display name", async () => {
    mockApi(rovers);
    open("/rovers/perseverance/samples");
    await waitFor(() =>
      expect(document.title).toBe("Perseverance rock samples from Mars — Sol Index"),
    );
  });
});

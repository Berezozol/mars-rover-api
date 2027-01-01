// Stage 25 (docs/proposals/stage-25-whole-mars.md), screen `/mars`, component layer: AC-1..AC-11, AC-14 and the P2
// findings of docs/reviews/2026-12-17-mars-mockup.md (P2-1, P2-2, P2-4, P2-7). Written from the specification and the
// mockup design/mockups/mars.html, not from the implementation. Tests are named `mars AC-N` / `mars P2-N`.
// jsdom has no layout: the map gets 1280 x 560 from a stubbed `getBoundingClientRect` (mars-helpers.tsx).
// The findings of the review of the finished screen (docs/reviews/2026-12-23-mars-screen.md) are `mars review P2-N`.
// Browser-only checks (touch, pinch, 375 px, card geometry, axe) live in e2e/mars.spec.ts.
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { describe, expect, it } from "vitest";
import { clearApiCache } from "../src/api/client";
import { chooseGlobalLevel, parseGlobalManifest } from "../src/lib/basemap";
import { nCols } from "../src/lib/globalGrid";
import { LANDING_SITES } from "../src/lib/landingSites";
import { ppdOfZ, zOfPpd } from "../src/lib/marsView";
import {
  CTX_CREDIT,
  KEY,
  PHONE,
  THEMIS_CREDIT,
  boxOf,
  drag,
  keyOn,
  loaded,
  mapEl,
  markers,
  marsManifest,
  networkDown,
  notFound,
  openMars,
  serverError,
  settle,
  sublayers,
  tileExists,
  tileHrefs,
  tileImages,
  view,
  zOf,
} from "./mars-helpers";

const W = 1280;
const H = 560;
/** `z` of the address at which the whole planet is exactly as wide as a map of `w` px. */
const wholeZ = (w: number) => zOfPpd(w / 360);

/** Whether the images cover the horizontal line `y` from `x0` to `x1` without a gap. */
function covers(images: Element[], y: number, x0: number, x1: number): boolean {
  const spans = images
    .map(boxOf)
    .filter((b) => b.y <= y && y <= b.y + b.h)
    .map((b) => [b.x, b.x + b.w] as const)
    .sort((a, b) => a[0] - b[0]);
  let reach = x0;
  for (const [a, b] of spans) {
    if (a > reach + 1) break;
    reach = Math.max(reach, b);
  }
  return reach >= x1 - 1;
}

const zoomIn = () => screen.getByRole("button", { name: "Zoom in" });
const zoomOut = () => screen.getByRole("button", { name: "Zoom out" });
const onlyShown = async () => {
  await waitFor(() => expect(tileImages().length).toBeGreaterThan(0));
  await settle();
};

describe("mars AC-1: the default view", () => {
  it("shows the whole planet by width, the level by chooseGlobalLevel and stays within the tile limits", async () => {
    const { err } = openMars("/mars");
    await onlyShown();
    const want = chooseGlobalLevel(parseGlobalManifest(marsManifest())!, W / 360, 1);
    const layers = sublayers().filter((l) => l.length > 0);
    const top = layers.at(-1)!;
    expect(new Set(top.map((i) => zOf(i.getAttribute("href") ?? "")))).toEqual(new Set([want]));
    for (const l of layers) expect(l.length).toBeLessThanOrEqual(48);
    expect(new Set(tileHrefs()).size).toBeLessThanOrEqual(150);
    // 360 degrees across the width of the map: the tiles cover the line through its middle edge to edge.
    expect(covers(top, H / 2, 0, W)).toBe(true);
    expect(zoomOut().hasAttribute("disabled")).toBe(true);
    expect(err).not.toHaveBeenCalled();
  });
});

describe("mars AC-2: the address", () => {
  it("opens at ?lat&lon&z with level 6 under the view", async () => {
    const { err } = openMars("/mars?lat=-4.59&lon=137.44&z=6");
    await onlyShown();
    const top = sublayers()
      .filter((l) => l.length > 0)
      .at(-1)!;
    expect(new Set(top.map((i) => zOf(i.getAttribute("href") ?? "")))).toEqual(new Set([6]));
    expect(err).not.toHaveBeenCalled();
  });

  it("ignores lat, lon and z out of range or not numbers: the default view, no console errors", async () => {
    openMars("/mars");
    await onlyShown();
    const normal = [...tileHrefs()].sort();
    cleanup();
    clearApiCache();
    const { err } = openMars("/mars?lat=123&lon=abc&z=99");
    await onlyShown();
    expect([...tileHrefs()].sort()).toEqual(normal);
    expect(err).not.toHaveBeenCalled();
  });

  it.each(["-5.1", "11"])("ignores z=%s: the default view, no console errors", async (z) => {
    openMars("/mars");
    await onlyShown();
    const normal = tileImages().map(boxOf);
    cleanup();
    clearApiCache();
    const { err } = openMars(`/mars?z=${z}`);
    await onlyShown();
    expect(tileImages().map(boxOf)).toEqual(normal);
    expect(err).not.toHaveBeenCalled();
  });

  it("panning and zooming update the address with replaceState, without new history entries", async () => {
    openMars("/mars?lat=0&lon=100&z=6");
    await onlyShown();
    const before = window.history.length;
    const push = (await import("vitest")).vi.spyOn(window.history, "pushState");
    const start = view();
    keyOn(mapEl(), "ArrowRight", 3);
    keyOn(mapEl(), "+");
    await waitFor(() => {
      const v = view();
      expect(v.lon).toBeGreaterThan(start.lon);
      expect(v.z).toBeGreaterThan(start.z);
    });
    expect(push).not.toHaveBeenCalled();
    expect(window.history.length).toBe(before);
  });
});

describe("mars AC-3: across 0 degrees", () => {
  it("at -0.05 deg both sides of the meridian are covered, with the first and the last column", async () => {
    openMars("/mars?lat=0&lon=-0.05&z=6");
    await onlyShown();
    const top = sublayers()
      .filter((l) => l.length > 0)
      .at(-1)!;
    expect(covers(top, H / 2, W / 2 - 40, W / 2 + 40)).toBe(true);
    const cells = top.map((i) => {
      const m = /\/mars\/(\d+)\/(\d+)\/(\d+)\.webp$/.exec(i.getAttribute("href") ?? "")!;
      return { z: Number(m[1]), x: Number(m[2]), y: Number(m[3]) };
    });
    expect(cells.some((c) => c.x === 0)).toBe(true);
    expect(cells.some((c) => c.x === nCols(c.z, c.y) - 1)).toBe(true);
  });

  it("dragging far to the east keeps the centre in -180..180 and the tiles coming", async () => {
    const { err } = openMars("/mars?lat=0&lon=-0.05&z=6");
    await onlyShown();
    drag(mapEl(), -10_000_000, 0);
    await waitFor(() => expect(Math.abs(view().lon + 0.05)).toBeGreaterThan(1e-6));
    expect(view().lon).toBeGreaterThanOrEqual(-180);
    expect(view().lon).toBeLessThanOrEqual(180);
    await settle();
    const m = marsManifest();
    expect(tileImages().length).toBeGreaterThan(0);
    for (const h of tileHrefs()) expect(tileExists(m, h)).toBe(true);
    expect(err).not.toHaveBeenCalled();
  });
});

describe("mars AC-4: the poles", () => {
  it("dragging to the pole keeps the edge of the map inside +-90 degrees", async () => {
    openMars("/mars?lat=80&lon=60&z=6");
    await onlyShown();
    drag(mapEl(), 0, 10_000_000);
    await waitFor(() => expect(view().lat).not.toBe(80));
    expect(view().lat).toBeLessThan(90);
    expect(view().lat).toBeLessThanOrEqual(89.9);
    drag(mapEl(), 0, -10_000_000);
    await waitFor(() => expect(view().lat).toBeLessThan(0));
    expect(view().lat).toBeGreaterThan(-89.9);
  });

  it.each([2, 4, 6, 8, 10])(
    "at the pole with z=%s no tile is requested that does not exist",
    async (z) => {
      const { err } = openMars(`/mars?lat=89&lon=60&z=${z}`);
      await settle();
      await settle();
      const m = marsManifest();
      for (const h of tileHrefs()) expect(tileExists(m, h), h).toBe(true);
      expect(err).not.toHaveBeenCalled();
    },
  );
});

describe("mars AC-5: data and markers", () => {
  it("asks the API exactly three times and for no rover layer", async () => {
    const m = openMars("/mars");
    await loaded(m.calls);
    await onlyShown();
    const api = m.calls
      .filter((c) => c.pathname.startsWith("/api/"))
      .map((c) => c.pathname + c.search);
    expect(api.sort()).toEqual(
      [
        "/api/v2/rovers",
        "/api/v2/rovers/curiosity/location?latest=true",
        "/api/v2/rovers/perseverance/location?latest=true",
      ].sort(),
    );
    const tiles = m.calls.filter(
      (c) => c.pathname.startsWith("/tiles/") && c.pathname.endsWith(".json"),
    );
    expect(tiles.map((c) => c.pathname)).toEqual(["/tiles/mars.json"]);
  });

  it("shows current positions of Curiosity and Perseverance and the four landing sites, each with a visible label", async () => {
    const m = openMars("/mars");
    await loaded(m.calls);
    for (const r of ["Curiosity", "Perseverance"]) {
      expect(markers(r, "current position").length, `${r} current`).toBeGreaterThan(0);
    }
    for (const s of LANDING_SITES) {
      const name = s.rover[0]!.toUpperCase() + s.rover.slice(1);
      expect(markers(name, "landing site").length, `${name} landing`).toBeGreaterThan(0);
      // the label is text in the map itself (the list below repeats the names, so it is not counted)
      expect(within(mapEl()).getAllByText(new RegExp(name)).length, name).toBeGreaterThan(0);
    }
    expect(markers("Spirit", "current position")).toHaveLength(0);
    expect(markers("Opportunity", "current position")).toHaveLength(0);
  });
});

describe("mars AC-6: failures of the rover data", () => {
  const FAILS = { "404": notFound, "500": serverError, network: networkDown };
  const cases = (["curiosity", "perseverance"] as const).flatMap((r) =>
    (Object.keys(FAILS) as (keyof typeof FAILS)[]).map((f) => [r, f] as const),
  );

  it.each(cases)(
    "%s location fails (%s): its current marker is gone, the rest works, no console errors",
    async (rover, how) => {
      const m = openMars("/mars", { [rover]: FAILS[how] });
      await loaded(m.calls);
      const other = rover === "curiosity" ? "Perseverance" : "Curiosity";
      const mine = rover === "curiosity" ? "Curiosity" : "Perseverance";
      expect(markers(mine, "current position")).toHaveLength(0);
      expect(markers(other, "current position").length).toBeGreaterThan(0);
      for (const n of ["Curiosity", "Perseverance", "Spirit", "Opportunity"]) {
        expect(markers(n, "landing site").length, n).toBeGreaterThan(0);
      }
      expect(screen.getAllByText("Show on map")).toHaveLength(4);
      expect(m.err).not.toHaveBeenCalled();
    },
  );

  it.each(Object.entries(FAILS))(
    "/rovers fails (%s): landing markers without dates, the notice 'Rover details unavailable'",
    async (_n, handler) => {
      const m = openMars("/mars", { rovers: handler });
      await loaded(m.calls);
      expect(await screen.findByText("Rover details unavailable")).toBeTruthy();
      for (const n of ["Curiosity", "Perseverance", "Spirit", "Opportunity"]) {
        expect(markers(n, "landing site").length, n).toBeGreaterThan(0);
      }
      fireEvent.click(markers("Curiosity", "landing site")[0]!);
      const card = await screen.findByRole("dialog");
      expect(card.textContent).toMatch(/Bradbury/);
      expect(card.textContent).not.toMatch(/2012/);
      expect(card.textContent).not.toMatch(/5,?066/);
      expect(m.err).not.toHaveBeenCalled();
    },
  );
});

describe("mars AC-7: the marker card", () => {
  const open = async (
    rover: string,
    kind: "current position" | "landing site" = "landing site",
  ) => {
    const m = openMars("/mars");
    await loaded(m.calls);
    await screen.findByText(/5,?066|5066/, { selector: "li *, li" }).catch(() => null);
    fireEvent.click(markers(rover, kind)[0]!);
    return screen.findByRole("dialog");
  };
  const hrefOf = (card: HTMLElement, name: string) =>
    within(card).getByRole("link", { name }).getAttribute("href") ?? "";

  it("Curiosity: name, status, landing date, site, latest sol and the links", async () => {
    const card = await open("Curiosity", "current position");
    expect(within(card).getByRole("heading", { name: "Curiosity" })).toBeTruthy();
    expect(card.textContent).toMatch(/active/i);
    expect(card.textContent).toMatch(/2012/);
    expect(card.textContent).toMatch(/Bradbury/);
    expect(card.textContent).toMatch(/5,?066/);
    expect(hrefOf(card, "Route map")).toBe("/rovers/curiosity/map");
    expect(hrefOf(card, "Photos")).toMatch(/^\/rovers\/curiosity(\?|$)/);
    expect(hrefOf(card, "Timeline")).toMatch(/^\/rovers\/curiosity\/timeline/);
    expect(within(card).queryByRole("link", { name: "Ingenuity flights" })).toBeNull();
    expect(within(card).queryByText("Landing site only")).toBeNull();
  });

  it("Perseverance also links the Ingenuity flights", async () => {
    const card = await open("Perseverance");
    expect(card.textContent).toMatch(/Octavia/);
    expect(hrefOf(card, "Route map")).toBe("/rovers/perseverance/map");
    expect(hrefOf(card, "Ingenuity flights")).toBe("/rovers/ingenuity/flights");
    expect(hrefOf(card, "Photos")).toMatch(/^\/rovers\/perseverance/);
    expect(hrefOf(card, "Timeline")).toMatch(/^\/rovers\/perseverance\/timeline/);
  });

  it.each([
    ["Spirit", /Columbia/, /2004/, /2,?208/],
    ["Opportunity", /Challenger/, /2004/, /5,?111/],
  ])(
    "%s: photos and timeline, 'Landing site only', no route map",
    async (name, site, date, sol) => {
      const card = await open(name);
      expect(within(card).getByRole("heading", { name })).toBeTruthy();
      expect(card.textContent).toMatch(site);
      expect(card.textContent).toMatch(date);
      expect(card.textContent).toMatch(sol);
      expect(card.textContent).toMatch(/complete/i);
      expect(within(card).getByText("Landing site only")).toBeTruthy();
      expect(within(card).getByRole("link", { name: "Photos" })).toBeTruthy();
      expect(within(card).getByRole("link", { name: "Timeline" })).toBeTruthy();
      expect(within(card).queryByRole("link", { name: "Route map" })).toBeNull();
      expect(within(card).queryByRole("link", { name: "Ingenuity flights" })).toBeNull();
      expect(within(card).queryByRole("link", { name: /map/i })).toBeNull();
    },
  );
});

describe("mars AC-8: keyboard and the list under the map", () => {
  it("the map is a Tab stop; arrow keys move it, + and - zoom", async () => {
    openMars("/mars?lat=0&lon=100&z=6");
    await onlyShown();
    expect(mapEl().getAttribute("tabindex")).toBe("0");
    const start = view();
    keyOn(mapEl(), "ArrowRight", 2);
    await waitFor(() => expect(view().lon).toBeGreaterThan(start.lon));
    keyOn(mapEl(), "ArrowUp", 2);
    await waitFor(() => expect(view().lat).toBeGreaterThan(start.lat));
    keyOn(mapEl(), "ArrowLeft", 6);
    await waitFor(() => expect(view().lon).toBeLessThan(start.lon));
    keyOn(mapEl(), "ArrowDown", 6);
    await waitFor(() => expect(view().lat).toBeLessThan(start.lat));
    const z0 = view().z;
    keyOn(mapEl(), "+");
    await waitFor(() => expect(view().z).toBeGreaterThan(z0));
    const z1 = view().z;
    keyOn(mapEl(), "-", 2);
    await waitFor(() => expect(view().z).toBeLessThan(z1));
  });

  it("Escape closes the card and gives the focus back to its marker", async () => {
    const m = openMars("/mars");
    await loaded(m.calls);
    const marker = markers("Spirit", "landing site")[0]!;
    marker.focus();
    fireEvent.click(marker);
    await screen.findByRole("dialog");
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(document.activeElement?.getAttribute("aria-label") ?? "").toMatch(
      /spirit,? landing site/i,
    );
  });

  it("under the map: a 'Show on map' for each rover, after the map in the page order", async () => {
    const m = openMars("/mars");
    await loaded(m.calls);
    const buttons = screen.getAllByText("Show on map");
    expect(buttons).toHaveLength(4);
    expect(
      mapEl().compareDocumentPosition(buttons[0]!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    const rows = buttons.map((b) => b.closest("li")?.textContent ?? "");
    for (const n of ["Curiosity", "Perseverance", "Spirit", "Opportunity"]) {
      expect(
        rows.some((t) => t.includes(n)),
        n,
      ).toBe(true);
    }
  });

  it.each([
    ["Curiosity", -4.702, 137.364],
    ["Spirit", -14.572, 175.478],
  ])("'Show on map' of %s centres the view on it", async (name, lat, lon) => {
    const m = openMars("/mars");
    await loaded(m.calls);
    const b = screen
      .getAllByText("Show on map")
      .find((x) => x.closest("li")?.textContent?.includes(name))!;
    fireEvent.click(b);
    await waitFor(() => {
      expect(view().lat).toBeCloseTo(lat, 1);
      expect(view().lon).toBeCloseTo(lon, 1);
    });
  });
});

describe("mars AC-9: the imagery credit", () => {
  it("one label 'Imagery:' and the credit lines of mars.json unchanged", async () => {
    openMars("/mars");
    await onlyShown();
    expect(screen.getAllByText("Imagery:")).toHaveLength(1);
    expect(screen.getByText(CTX_CREDIT)).toBeTruthy();
    expect(screen.getByText(THEMIS_CREDIT)).toBeTruthy();
  });

  it("the 'Basemap' choice is the one of the rover maps (solindex.map.basemap)", async () => {
    openMars("/mars");
    await onlyShown();
    const box = screen.getByRole("checkbox", { name: /basemap/i }) as HTMLInputElement;
    expect(box.checked).toBe(true);
    fireEvent.click(box);
    await waitFor(() => expect(tileImages()).toHaveLength(0));
    expect(window.localStorage.getItem(KEY)).toBe("off");
    expect(screen.queryByText("Imagery:")).toBeNull();
    fireEvent.click(box);
    await waitFor(() => expect(tileImages().length).toBeGreaterThan(0));
    expect(window.localStorage.getItem(KEY)).toBeNull();
    expect(screen.getByText("Imagery:")).toBeTruthy();
  });

  it("a choice made on another map (key = off) is respected", async () => {
    const m = openMars("/mars", { basemap: "off" });
    await loaded(m.calls);
    expect((screen.getByRole("checkbox", { name: /basemap/i }) as HTMLInputElement).checked).toBe(
      false,
    );
    expect(tileImages()).toHaveLength(0);
    expect(screen.queryByText("Imagery:")).toBeNull();
  });
});

describe("mars AC-10: no imagery description", () => {
  const BROKEN = () =>
    new Response("{not json", { status: 200, headers: { "Content-Type": "application/json" } });
  it.each([
    ["404", notFound],
    ["broken JSON", BROKEN],
    ["network", networkDown],
  ])(
    "mars.json: %s -> 'Imagery unavailable', markers and list work, no console errors",
    async (_n, handler) => {
      const m = openMars("/mars", { mars: handler });
      await loaded(m.calls);
      expect((await screen.findAllByText("Imagery unavailable")).length).toBeGreaterThan(0);
      expect(tileImages()).toHaveLength(0);
      expect(screen.queryByText("Imagery:")).toBeNull();
      for (const n of ["Curiosity", "Perseverance", "Spirit", "Opportunity"]) {
        expect(markers(n, "landing site").length, n).toBeGreaterThan(0);
      }
      expect(markers("Curiosity", "current position").length).toBeGreaterThan(0);
      expect(screen.getAllByText("Show on map")).toHaveLength(4);
      expect(m.err).not.toHaveBeenCalled();
    },
  );
});

describe("mars AC-11: the limits of the zoom", () => {
  it("the whole planet is the minimum: 'Zoom out' is disabled there and stays disabled after more presses", async () => {
    openMars("/mars?lat=0&lon=100&z=6");
    await onlyShown();
    keyOn(mapEl(), "-", 60);
    await waitFor(() => expect(zoomOut().hasAttribute("disabled")).toBe(true));
    expect(zoomIn().hasAttribute("disabled")).toBe(false);
    const hrefs = [...tileHrefs()].sort();
    keyOn(mapEl(), "-", 5);
    fireEvent.click(zoomOut());
    await settle();
    expect([...tileHrefs()].sort()).toEqual(hrefs);
    await waitFor(() => expect(view().z).toBeCloseTo(wholeZ(W), 1));
  });

  it("the maximum is z8 stretched x2: 'Zoom in' is disabled there, tiles are about 1024 px wide", async () => {
    openMars("/mars?lat=0&lon=100&z=6");
    await onlyShown();
    keyOn(mapEl(), "+", 80);
    await waitFor(() => expect(zoomIn().hasAttribute("disabled")).toBe(true));
    expect(zoomOut().hasAttribute("disabled")).toBe(false);
    await settle();
    const top = sublayers()
      .filter((l) => l.length > 0)
      .at(-1)!;
    expect(new Set(top.map((i) => zOf(i.getAttribute("href") ?? "")))).toEqual(new Set([8]));
    expect(top.some((i) => Math.abs(boxOf(i).w - 1024.5) < 12)).toBe(true);
    await waitFor(() => expect(view().z).toBeLessThanOrEqual(10));
    const hrefs = [...tileHrefs()].sort();
    keyOn(mapEl(), "+", 5);
    fireEvent.click(zoomIn());
    await settle();
    expect([...tileHrefs()].sort()).toEqual(hrefs);
  });

  it("the buttons zoom too; the wheel cannot leave the limits", async () => {
    openMars("/mars?lat=0&lon=100&z=6");
    await onlyShown();
    for (let i = 0; i < 40; i++) fireEvent.click(zoomIn());
    await waitFor(() => expect(zoomIn().hasAttribute("disabled")).toBe(true));
    await waitFor(() => expect(view().z).toBeCloseTo(9, 1));
    const top = view();
    // Off the centre: at the limit the map must not creep towards the pointer.
    for (let i = 0; i < 100; i++)
      fireEvent.wheel(mapEl(), { deltaY: -120, ctrlKey: true, clientX: 1200, clientY: 500 });
    await settle();
    await new Promise((r) => setTimeout(r, 400)); // the address is written with a delay
    expect(view()).toEqual(top);
    expect(zoomIn().hasAttribute("disabled")).toBe(true);
    for (let i = 0; i < 200; i++) fireEvent.wheel(mapEl(), { deltaY: 120, ctrlKey: true });
    await settle();
    await waitFor(() => {
      expect(view().z).toBeCloseTo(wholeZ(W), 1);
    });
    expect(zoomOut().hasAttribute("disabled")).toBe(true);
  });
});

describe("mars AC-14: the header", () => {
  it.each(["/mars", "/mars?lat=1&lon=2&z=4"])(
    "opened as %s and moved: the 'Mars' item returns to the default view",
    async (start) => {
      const m = openMars(start);
      await loaded(m.calls);
      await onlyShown();
      keyOn(mapEl(), "+", 6);
      keyOn(mapEl(), "ArrowRight", 3);
      await waitFor(() => expect(view().z).toBeGreaterThan(1));
      expect(zoomOut().hasAttribute("disabled")).toBe(false);
      const nav = screen.getByRole("navigation", { name: "Main" });
      fireEvent.click(within(nav).getByRole("link", { name: "Mars" }));
      await waitFor(() => expect(zoomOut().hasAttribute("disabled")).toBe(true));
      expect(window.location.search).toBe("");
    },
  );

  it("has a 'Mars' item, current on /mars", async () => {
    const m = openMars("/mars");
    await loaded(m.calls);
    const nav = screen.getByRole("navigation", { name: "Main" });
    const link = within(nav).getByRole("link", { name: "Mars" });
    expect(link.getAttribute("href")).toBe("/mars");
    expect(link.getAttribute("aria-current")).toBe("page");
    expect(within(nav).getByRole("link", { name: "Rovers" }).getAttribute("aria-current")).not.toBe(
      "page",
    );
  });
});

describe("mars P2-1: markers outside the view are not Tab stops", () => {
  it("in a view with no marker, none of them takes the focus", async () => {
    const m = openMars("/mars?lat=60&lon=-100&z=8");
    await loaded(m.calls);
    const all = screen.queryAllByRole("button", {
      name: /(current position|landing site)$/i,
      hidden: true,
    });
    for (const b of all) {
      const off = b.getAttribute("tabindex") === "-1" || b.closest("[aria-hidden='true']") !== null;
      expect(off, b.getAttribute("aria-label") ?? "").toBe(true);
    }
  });

  it("in the default view the markers are Tab stops", async () => {
    const m = openMars("/mars");
    await loaded(m.calls);
    for (const [r, k] of [
      ["Curiosity", "landing site"],
      ["Perseverance", "current position"],
      ["Spirit", "landing site"],
    ] as const) {
      expect(
        markers(r, k).some(
          (b) => b.getAttribute("tabindex") !== "-1" && !b.closest("[aria-hidden='true']"),
        ),
        `${r} ${k}`,
      ).toBe(true);
    }
  });
});

describe("mars P2-2: focus goes into the card", () => {
  it("after opening, the focus is on the card's heading; Tab is then inside the card", async () => {
    const m = openMars("/mars");
    await loaded(m.calls);
    const marker = markers("Curiosity", "current position")[0]!;
    marker.focus();
    fireEvent.click(marker);
    const card = await screen.findByRole("dialog");
    await waitFor(() => expect(card.contains(document.activeElement)).toBe(true));
    const active = document.activeElement as HTMLElement;
    expect(/^H[1-6]$/.test(active.tagName)).toBe(true);
    expect(active.textContent).toMatch(/Curiosity/);
    expect(active.getAttribute("tabindex")).toBe("-1");
  });
});

describe("mars P2-4: the live region", () => {
  it("ten arrow presses give one announcement of the centre, after a pause", async () => {
    openMars("/mars?lat=0&lon=100&z=6");
    await onlyShown();
    const live = [...document.querySelectorAll("[aria-live]")].find(
      (e) => !e.matches("[role=alert]") && /View centre|\u00a0|^\s*$/.test(e.textContent ?? ""),
    )!;
    expect(live).toBeTruthy();
    const log: string[] = [];
    const obs = new MutationObserver(() => log.push((live.textContent ?? "").trim()));
    obs.observe(live, { childList: true, characterData: true, subtree: true });
    const before = (live.textContent ?? "").trim();
    keyOn(mapEl(), "ArrowRight", 10);
    await Promise.resolve();
    expect(log.filter((t) => /View centre/i.test(t) && t !== before)).toHaveLength(0);
    await waitFor(() => expect((live.textContent ?? "").trim()).toMatch(/View centre/i), {
      timeout: 3000,
    });
    obs.takeRecords();
    expect(new Set(log.filter((t) => /View centre/i.test(t))).size).toBeLessThanOrEqual(1);
    obs.disconnect();
  });
});

describe("mars P2-7: the legend names both marker shapes", () => {
  it("'Current position' and 'Landing site' are written out", async () => {
    const m = openMars("/mars");
    await loaded(m.calls);
    const legend = screen.getByLabelText(/legend/i);
    expect(within(legend).getByText(/current position/i)).toBeTruthy();
    expect(within(legend).getByText(/landing site/i)).toBeTruthy();
  });

  it("zoomed in (>= 25 px per degree) the ring of a pair carries the word 'landing'", async () => {
    const m = openMars("/mars?lat=-4.59&lon=137.44&z=6");
    await loaded(m.calls);
    expect(within(mapEl()).getAllByText(/landing/i).length).toBeGreaterThan(0);
  });
});

// ----- review of the finished screen, P2 -----

/** Tiles of the chosen level (the last sublayer that has any). */
const topTiles = () =>
  sublayers()
    .filter((l) => l.length > 0)
    .at(-1)!;
/** Level and height in px of the first tile of the chosen level: together they give the scale. */
const scaleNow = () => {
  const tile = topTiles()[0]!;
  return { z: zOf(tile.getAttribute("href") ?? ""), h: boxOf(tile).h };
};
const onPhone = (path = "/mars") => openMars(path, { phone: true, size: PHONE });
const clusters = () =>
  within(mapEl()).queryAllByRole("button", { name: /\d+ rovers: .*Zoom in/i, hidden: true });
const namesOf = (cluster: Element) =>
  /rovers: (.*)\. Zoom in/i.exec(cluster.getAttribute("aria-label") ?? "")![1]!;

describe("mars review P2-1: 'Whole planet' sets the minimum scale", () => {
  it.each(["/mars", "/mars?lat=-4.59&lon=137.44&z=4"])(
    "on a phone from %s: 360 degrees across the map and 'Zoom out' disabled",
    async (path) => {
      const m = onPhone(path);
      await loaded(m.calls);
      await onlyShown();
      // the landing-site framing of a phone is the default view only, not the minimum
      expect(zoomOut().hasAttribute("disabled")).toBe(false);
      fireEvent.click(screen.getByRole("button", { name: "Whole planet" }));
      await waitFor(() => expect(zoomOut().hasAttribute("disabled")).toBe(true));
      await settle();
      expect(covers(topTiles(), PHONE[1] / 2, 0, PHONE[0])).toBe(true);
      // the address is written a moment after the move
      await waitFor(() => {
        const z = new URLSearchParams(window.location.search).get("z");
        if (z !== null) expect(Number(z)).toBeCloseTo(wholeZ(PHONE[0]), 1);
      });
    },
  );
});

describe("mars review P2-4: the ring of a spread pair says 'landing'", () => {
  const both = () =>
    ["Curiosity", "Perseverance"].filter(
      (r) => markers(r, "current position").length > 0 && markers(r, "landing site").length > 0,
    );

  it.each([
    ["the default view, 1280 px", "/mars", false],
    ["the default view, phone", "/mars", true],
    ["z=2", "/mars?lat=-4.59&lon=137.44&z=2", false],
    ["z=4", "/mars?lat=-4.59&lon=137.44&z=4", false],
    ["z=6", "/mars?lat=-4.59&lon=137.44&z=6", false],
  ] as const)("%s", async (_n, path, phone) => {
    const m = phone ? onPhone(path) : openMars(path);
    await loaded(m.calls);
    const pairs = both();
    expect(within(mapEl()).queryAllByText(/^landing$/)).toHaveLength(pairs.length);
    // at least one pair is on screen, unless the phone folds them all into clusters
    if (!phone) expect(pairs.length).toBeGreaterThan(0);
  });
});

describe("mars review P2-5: the names under a cluster", () => {
  it("each cluster has a hidden-from-readers label with its rovers, comma separated", async () => {
    const m = onPhone();
    await loaded(m.calls);
    expect(clusters().length).toBeGreaterThan(0);
    for (const c of clusters()) {
      const names = namesOf(c);
      expect(names).toMatch(/^\w+(, \w+)+$/);
      const label = within(mapEl()).getByText(names);
      expect(label.closest("[aria-hidden='true']"), names).not.toBeNull();
    }
  });
});

describe("mars review P2-6: the focus after a cluster", () => {
  it("activating a cluster moves the focus to a marker of one of its rovers", async () => {
    const m = onPhone();
    await loaded(m.calls);
    const cluster = clusters()[0]!;
    const rovers = namesOf(cluster).split(", ");
    cluster.focus();
    // Enter on a native button is a click
    fireEvent.click(cluster);
    await waitFor(() => {
      const label = document.activeElement?.getAttribute("aria-label") ?? "";
      expect(mapEl().contains(document.activeElement)).toBe(true);
      expect(label).toMatch(/current position|landing site|rovers:/i);
      expect(
        rovers.some((r) => label.includes(r)),
        label,
      ).toBe(true);
    });
  });
});

describe("mars review P2-7: the hint under the map", () => {
  it.each([
    "Drag to pan; click the map, then scroll to zoom",
    "Tap the map, then drag; pinch to zoom",
  ])("'%s' is in .mars-hint, after the map and not inside it", async (text) => {
    const m = openMars("/mars");
    await loaded(m.calls);
    // both wordings are in the page; CSS `@media (pointer: coarse)` shows one of them (checked in e2e)
    const hint = [...document.querySelectorAll(".mars-hint")].find((e) =>
      e.textContent?.includes(text),
    );
    expect(hint).toBeTruthy();
    expect(mapEl().contains(hint!)).toBe(false);
    expect(mapEl().compareDocumentPosition(hint!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(hint!.closest("[aria-hidden='true']")).toBeNull();
  });
});

describe("mars review P2-8: a reload keeps the scale", () => {
  const reopen = async (open: (path: string) => unknown) => {
    const path = window.location.pathname + window.location.search;
    cleanup();
    clearApiCache();
    open(path);
    await onlyShown();
  };

  it.each([
    ["zoomed out from z=0 to a negative z", "/mars?lat=0&lon=100&z=0", "-"],
    ["one step in from the whole planet", "/mars", "+"],
    ["a fractional level", "/mars?lat=0&lon=100&z=4", "+"],
  ])("%s", async (_n, path, key) => {
    openMars(path);
    await onlyShown();
    const start = window.location.search;
    keyOn(mapEl(), key);
    await waitFor(() => expect(window.location.search).not.toBe(start));
    await settle();
    const before = scaleNow();
    await reopen((p) => openMars(p));
    const after = scaleNow();
    expect(after.z).toBe(before.z);
    expect(Math.abs(after.h / before.h - 1)).toBeLessThanOrEqual(0.05);
  });

  it("the negative z of the whole planet on a phone (-3.34) opens the whole planet", async () => {
    // rounded down: the address has two digits, the limit of this window is z = -3.3399...
    onPhone(`/mars?lat=0&lon=85&z=${Math.floor(wholeZ(PHONE[0]) * 100) / 100}`);
    await onlyShown();
    expect(zoomOut().hasAttribute("disabled")).toBe(true);
    expect(covers(topTiles(), PHONE[1] / 2, 0, PHONE[0])).toBe(true);
  });
});

// ----- docs/proposals/mars-p3-polish.md (`mars-p3 AC-N`) -----

const gridLabels = () => screen.queryAllByTestId("grid-label");
const attr = (el: Element, a: string) => Number(el.getAttribute(a));
/** Labels of the meridians: the row at the bottom edge of the map, right of the parallel labels. */
const lonLabels = () => gridLabels().filter((e) => attr(e, "y") >= H - 20 && attr(e, "x") > 100);

describe("mars-p3 AC-2: no imagery north of 87 degrees", () => {
  const NOTE = "No imagery north of 87\u00b0N";
  /** An address at z=6 whose top edge is at latitude `top`. */
  const withTop = (top: number) => `/mars?lat=${(top - H / 2 / ppdOfZ(6)).toFixed(3)}&lon=60&z=6`;

  it("AC-2 the default view and a view whose top is at 86 degrees have no note", async () => {
    openMars("/mars");
    await onlyShown();
    expect(screen.queryByTestId("no-imagery")).toBeNull();
    cleanup();
    clearApiCache();
    openMars(withTop(86));
    await onlyShown();
    expect(screen.queryByTestId("no-imagery")).toBeNull();
  });

  it("AC-2 a view reaching above 87.3 degrees says so; moved south, the note goes", async () => {
    openMars(withTop(88.5));
    await onlyShown();
    // the whole frame is above 87.3 degrees here: the edge is below it, the note must still be on screen
    const note = screen.getByTestId("no-imagery");
    expect(note.textContent).toBe(NOTE);
    expect(attr(note, "y")).toBeGreaterThan(0);
    expect(attr(note, "y")).toBeLessThan(H);
    keyOn(mapEl(), "ArrowDown", 20);
    await waitFor(() => expect(screen.queryByTestId("no-imagery")).toBeNull());
  });

  it("AC-2 with the 87.3 degree edge in the frame (z=4) the note stands just above it", async () => {
    const top = 88.5;
    openMars(`/mars?lat=${(top - H / 2 / ppdOfZ(4)).toFixed(3)}&lon=60&z=4`);
    await onlyShown();
    const edge = (top - 87.3) * ppdOfZ(4);
    expect(edge).toBeGreaterThan(20);
    expect(edge).toBeLessThan(H);
    const y = attr(screen.getByTestId("no-imagery"), "y");
    expect(y).toBeGreaterThan(0);
    expect(y).toBeLessThan(edge);
    expect(edge - y).toBeLessThan(30);
  });
});

describe("mars-p3 AC-3: a grid label gives way to markers and 'Map edge'", () => {
  it("AC-3 the meridian label under the Spirit marker is not drawn, the others are", async () => {
    // 29 px per degree of longitude: the meridian 175 E runs 14 px left of Spirit; Spirit is 12 px above the bottom
    const ppd = 29.4;
    const m = openMars(
      `/mars?lat=${(-14.572 + (H / 2 - 12) / ppd).toFixed(3)}&lon=170&z=${zOfPpd(ppd).toFixed(2)}`,
    );
    await loaded(m.calls);
    await onlyShown();
    const marker = markers("Spirit", "landing site")[0]!;
    const mx = parseFloat(marker.style.left);
    expect(parseFloat(marker.style.top)).toBeGreaterThan(H - 20);
    await waitFor(() => expect(lonLabels().length).toBeGreaterThan(0));
    // a label starts 4 px right of its meridian; these would lie across the marker
    expect(lonLabels().filter((l) => attr(l, "x") > mx - 30 && attr(l, "x") < mx + 5)).toEqual([]);
  });

  it.each([
    ["the default view", "/mars", false],
    ["the default view, phone", "/mars", true],
    ["the north edge", "/mars?lat=80&lon=0&z=4", false],
    ["the south edge", "/mars?lat=-80&lon=0&z=4", false],
  ] as const)("AC-3 %s: no grid label on a marker glyph or on 'Map edge'", async (_n, p, phone) => {
    const m = phone ? onPhone(p) : openMars(p);
    await loaded(m.calls);
    await onlyShown();
    // estimated boxes, smaller than the real ones: 5 px per character, 8 px above the baseline
    const box = (e: Element) => ({
      x0: attr(e, "x"),
      x1: attr(e, "x") + 5 * (e.textContent ?? "").length,
      y0: attr(e, "y") - 8,
      y1: attr(e, "y"),
    });
    const hit = (a: ReturnType<typeof box>, b: ReturnType<typeof box>) =>
      a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
    const glyphs = [...mapEl().querySelectorAll<HTMLElement>(".mars-mk")].map((b) => {
      const x = parseFloat(b.style.left);
      const y = parseFloat(b.style.top);
      return { x0: x - 6, x1: x + 6, y0: y - 6, y1: y + 6 };
    });
    const edges = within(mapEl()).queryAllByText("Map edge", { ignore: false }).map(box);
    const grid = gridLabels().filter((e) => e.textContent !== "Map edge");
    // on a phone every grid label of this view may give way
    if (!phone) expect(grid.length).toBeGreaterThan(0);
    for (const l of grid) {
      for (const g of [...glyphs, ...edges])
        expect(hit(box(l), g), l.textContent ?? "").toBe(false);
    }
  });
});

describe("mars-p3 AC-4: meridian labels stop at the real edge of the coordinate readout", () => {
  // the meridian 100 E is at x = 1040 of a 1280 px map
  const path = () => `/mars?lat=0&lon=${(100 - 400 / ppdOfZ(6)).toFixed(4)}&z=6`;
  const near1040 = () => lonLabels().filter((l) => Math.abs(attr(l, "x") - 1044) < 8);

  it("AC-4 a narrow readout (150 px): the label at x = 1044 is drawn, none reaches under it", async () => {
    openMars(path(), { readout: 150 });
    await onlyShown();
    await waitFor(() => expect(near1040()).toHaveLength(1));
    for (const l of lonLabels()) expect(attr(l, "x") + 30).toBeLessThanOrEqual(W - 150);
  });

  it("AC-4 a wide readout (420 px): no label reaches under it", async () => {
    openMars(path(), { readout: 420 });
    await onlyShown();
    await waitFor(() => expect(near1040()).toHaveLength(0));
    expect(lonLabels().length).toBeGreaterThan(0);
    for (const l of lonLabels()) expect(attr(l, "x") + 30).toBeLessThanOrEqual(W - 420);
  });
});

describe("mars-p3 AC-6: the centre is written on the screen once", () => {
  it("AC-6 after a drag the announcement is for readers only; the readout shows the coordinates", async () => {
    openMars("/mars?lat=0&lon=100&z=6");
    await onlyShown();
    drag(mapEl(), -100, 0);
    const live = await screen.findByText(/View centre/i, {}, { timeout: 3000 });
    expect(live.closest("[aria-live='polite']")).not.toBeNull();
    expect(live.closest("[aria-hidden='true']")).toBeNull();
    expect(live.closest(".visually-hidden, .sr-only"), "hidden from the screen").not.toBeNull();
    const readout = screen.getByTestId("coord-readout");
    expect(readout.closest(".visually-hidden, .sr-only")).toBeNull();
    expect(readout.textContent).toMatch(/\u00b0/);
  });
});

describe("mars-p3 AC-7: a swipe does not switch the map on, a tap does", () => {
  /** An active map takes a plain wheel (the event is cancelled), an inactive one leaves it to the page. */
  const takesWheel = () => !fireEvent.wheel(mapEl(), { deltaY: -120 });
  const finger = (x: number, y: number, id = 7, isPrimary = true) => ({
    pointerId: id,
    pointerType: "touch",
    isPrimary,
    button: 0,
    clientX: x,
    clientY: y,
  });
  /** The listeners attach after the first paint: switch on by mouse and off again, so that "inactive" means something. */
  const ready = async () => {
    const mouse = { pointerId: 1, pointerType: "mouse", button: 0, clientX: 10, clientY: 10 };
    await waitFor(() => {
      fireEvent.pointerDown(mapEl(), mouse);
      fireEvent.pointerUp(mapEl(), mouse);
      expect(takesWheel()).toBe(true);
    });
    fireEvent.pointerDown(document.body, mouse);
    await waitFor(() => expect(takesWheel()).toBe(false));
  };

  it.each(["pointercancel", "pointerup"] as const)(
    "AC-7 a swipe that ends with %s leaves the map inactive",
    async (end) => {
      onPhone();
      await onlyShown();
      await ready();
      fireEvent.pointerDown(mapEl(), finger(170, 250));
      fireEvent.pointerMove(mapEl(), finger(170, 190));
      fireEvent.pointerMove(mapEl(), finger(170, 130));
      if (end === "pointerup") fireEvent.pointerUp(mapEl(), finger(170, 130));
      else fireEvent.pointerCancel(mapEl(), finger(170, 130));
      await settle();
      expect(takesWheel()).toBe(false);
    },
  );

  it("AC-7 a tap without movement switches it on", async () => {
    onPhone();
    await onlyShown();
    await ready();
    fireEvent.pointerDown(mapEl(), finger(170, 150));
    fireEvent.pointerUp(mapEl(), finger(170, 150));
    await settle();
    expect(takesWheel()).toBe(true);
  });

  /** A phone screen with an inactive map. */
  const inactive = async (path?: string) => {
    const m = onPhone(path);
    await onlyShown();
    await ready();
    return m;
  };

  it.each([
    [9, true],
    [11, false],
  ] as const)("AC-7 a finger that moved %i px: map active = %s", async (dist, on) => {
    await inactive();
    fireEvent.pointerDown(mapEl(), finger(170, 150));
    fireEvent.pointerMove(mapEl(), finger(170, 150 - dist));
    fireEvent.pointerUp(mapEl(), finger(170, 150 - dist));
    await settle();
    expect(takesWheel()).toBe(on);
  });

  it("AC-7 a second finger switches the map on at once, before any finger is lifted", async () => {
    await inactive();
    fireEvent.pointerDown(mapEl(), finger(120, 150));
    fireEvent.pointerDown(mapEl(), finger(220, 150, 8, false));
    await settle();
    expect(takesWheel()).toBe(true);
  });

  it("AC-7 a finger that already moved, then a second finger: a pinch, the map is on", async () => {
    await inactive();
    fireEvent.pointerDown(mapEl(), finger(120, 200));
    fireEvent.pointerMove(mapEl(), finger(120, 140));
    fireEvent.pointerDown(mapEl(), finger(220, 150, 8, false));
    await settle();
    expect(takesWheel()).toBe(true);
  });

  it("AC-7 a tap on a marker opens its card", async () => {
    const m = await inactive("/mars?lat=-4.7&lon=137.36&z=4");
    await loaded(m.calls);
    const marker = markers("Curiosity", "current position")[0]!;
    fireEvent.pointerDown(marker, finger(170, 150));
    fireEvent.pointerUp(marker, finger(170, 150));
    fireEvent.click(marker);
    expect(await screen.findByRole("dialog", { name: "Curiosity" })).toBeTruthy();
  });

  it("AC-7 a touched node removed mid-touch: the next swipe does not switch the map on", async () => {
    await inactive();
    // its `pointerup` goes to the detached node and never reaches the map
    const node = mapEl().appendChild(document.createElement("span"));
    fireEvent.pointerDown(node, finger(170, 150));
    node.remove();
    fireEvent.pointerUp(node, finger(170, 150));
    fireEvent.pointerDown(mapEl(), finger(170, 250, 9));
    fireEvent.pointerMove(mapEl(), finger(170, 190, 9));
    fireEvent.pointerCancel(mapEl(), finger(170, 130, 9));
    await settle();
    expect(takesWheel()).toBe(false);
  });
});

describe("mars-p3 AC-8: which rovers have a route map", () => {
  it("AC-8 the intro does not promise a map to every rover", async () => {
    openMars("/mars");
    await onlyShown();
    const intro = screen.getByRole("heading", { level: 1, name: "Whole Mars" }).parentElement!;
    expect(intro.textContent).not.toMatch(/any rover|every rover|each rover/i);
  });

  it("AC-8 the list links the route maps of Curiosity and Perseverance only", async () => {
    const m = openMars("/mars");
    await loaded(m.calls);
    const row = (name: string) =>
      screen
        .getAllByText("Show on map")
        .map((b) => b.closest("li")!)
        .find((li) => li.textContent?.includes(name))!;
    const mapLinks = (li: HTMLElement) =>
      within(li)
        .queryAllByRole("link")
        .map((a) => a.getAttribute("href"))
        .filter((h) => /\/map(\?|$)/.test(h ?? ""));
    expect(mapLinks(row("Curiosity"))).toEqual(["/rovers/curiosity/map"]);
    expect(mapLinks(row("Perseverance"))).toEqual(["/rovers/perseverance/map"]);
    expect(mapLinks(row("Spirit"))).toEqual([]);
    expect(mapLinks(row("Opportunity"))).toEqual([]);
  });
});

describe("mars-p3 AC-10: the zoom step on /mars is 2", () => {
  it.each([
    ["the 'Zoom in' button", () => fireEvent.click(zoomIn()), 1],
    ["the 'Zoom out' button", () => fireEvent.click(zoomOut()), -1],
    ["the '+' key", () => keyOn(mapEl(), "+"), 1],
  ] as const)("AC-10 %s changes z by one level", async (_n, press, by) => {
    openMars("/mars?lat=0&lon=100&z=5");
    await onlyShown();
    press();
    await waitFor(() => expect(view().z).toBeCloseTo(5 + by, 1));
  });
});

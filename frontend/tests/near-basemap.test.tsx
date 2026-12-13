import { readFileSync } from "node:fs";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import type { Traverse, Waypoint } from "../src/api/types";
import { curiosity, mockApi, page, perseverance, photo, spirit } from "./helpers";
import { CREDIT, makeManifest } from "./fixtures/basemap/manifest";

// docs/proposals/near-map-basemap.md: AC-1..AC-7 (component layer) for the mode "Photos near a point". Written from
// the specification. jsdom has no layout: the map is 600 x 440 (the fallback of NearView). map.css is not loaded by the
// test setup; the one stylesheet check reads the file.

const KEY = "solindex.map.basemap";
type RoverId = "curiosity" | "perseverance";

const wp = (sol: number, lon: number, lat: number): Waypoint => ({
  sol,
  site: sol / 10,
  drive: sol / 10 + 4,
  lon,
  lat,
  elev_geoid: -2489.7,
  easting: null,
  northing: null,
  roll: null,
  pitch: null,
  yaw: null,
  tilt: null,
  dist_m: 100,
  dist_total_m: 1000,
});

/** Routes that lie on the tiles of the reference descriptions (tests/fixtures/basemap). */
const ROUTES: Record<RoverId, Waypoint[]> = {
  curiosity: [
    wp(10, 137.291, -4.541),
    wp(20, 137.293, -4.543),
    wp(30, 137.295, -4.545),
    wp(40, 137.297, -4.547),
  ],
  perseverance: [
    wp(10, 77.231, 18.5985),
    wp(20, 77.233, 18.5965),
    wp(30, 77.235, 18.5955),
    wp(40, 77.237, 18.5945),
  ],
};

const traverseOf = (rover: RoverId): Traverse => {
  const s = ROUTES[rover];
  return {
    type: "FeatureCollection",
    rover,
    available: true,
    updated_at: "2026-10-28T15:05:03Z",
    source_max_sol: 40,
    features: s.slice(1).map((b, i) => ({
      type: "Feature" as const,
      geometry: {
        type: "LineString" as const,
        coordinates: [
          [s[i]!.lon, s[i]!.lat],
          [b.lon, b.lat],
        ],
      },
      properties: { sol: b.sol, length_m: 20 },
    })),
  };
};

const locationOf = (rover: RoverId) => ({
  rover,
  available: true,
  updated_at: "2026-10-28T15:05:06Z",
  source_max_sol: 40,
  items: ROUTES[rover],
});

/** A point on the first stop with a small radius: one or two stops inside, the rest outside. */
const nearQ = (rover: RoverId, radius = 0.2) => {
  const p = ROUTES[rover][0]!;
  return `?near=${p.lat},${p.lon}&radius_km=${radius}`;
};

function openNear(
  rover: RoverId = "curiosity",
  query: string = nearQ(rover),
  manifest: unknown | null = makeManifest(rover),
) {
  const m = mockApi({
    "/api/v2/rovers": { items: [perseverance, curiosity, spirit] },
    [`/api/v2/rovers/${rover}/traverse`]: traverseOf(rover),
    [`/api/v2/rovers/${rover}/location`]: locationOf(rover),
    "/api/v2/photos": page([photo(7)], 1),
    ...(manifest
      ? { [`/tiles/${rover}.json`]: manifest as never }
      : { [`/tiles/${rover}.json`]: () => new Response("Not found", { status: 404 }) }),
  });
  window.history.replaceState(null, "", `/rovers/${rover}/map${query}`);
  render(<App />);
  return m;
}

const mapSvg = () =>
  document.querySelector("[data-testid=near-mode] svg.near-svg") as SVGSVGElement;
const canvas = () => document.querySelector("[data-testid=near-mode] .mp-wrap") as HTMLElement;
const toggle = () => screen.getByTestId("basemap-toggle") as HTMLInputElement;
const tiles = () => mapSvg().querySelectorAll("g.basemap image");
const waitForTiles = () => waitFor(() => expect(tiles().length).toBeGreaterThan(0));
const ready = async (rover: RoverId = "curiosity", query?: string) => {
  openNear(rover, query);
  await screen.findByTestId("near-mode");
  await waitFor(() => expect(mapSvg()).toBeTruthy());
  await waitForTiles();
};
const settle = async () => {
  await act(async () => {});
  await act(async () => {});
};
const routeD = () => mapSvg().querySelector("path.route-base")!.getAttribute("d");
const before = (a: Element, b: Element) =>
  !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);

beforeEach(() => localStorage.clear());

describe("near-basemap AC-1 the layer under the map of the mode", () => {
  for (const rover of ["curiosity", "perseverance"] as const) {
    it(`near-basemap AC-1 ${rover}: tiles are drawn, under the grid, the route and the stops`, async () => {
      await ready(rover);
      const layer = mapSvg().querySelector("g.basemap")!;
      expect(layer.querySelectorAll("image").length).toBeGreaterThan(0);
      for (const sel of ["line.g-line", "path.route-base", "path.stops-base", "circle.ring"]) {
        const own = mapSvg().querySelector(sel);
        expect(own, sel).not.toBeNull();
        expect(before(layer, own!), `the layer is under ${sel}`).toBe(true);
      }
      // the layer is decoration: hidden from assistive technology
      expect(layer.getAttribute("aria-hidden")).toBe("true");
    });
  }

  for (const [name, answer] of [
    ["404", () => new Response("Not found", { status: 404 })],
    ["a broken body", () => new Response("<html>", { status: 200 })],
  ] as const) {
    it(`near-basemap AC-1 no description (${name}): a plain map, no switch, no credit, no error on screen`, async () => {
      mockApi({
        "/api/v2/rovers": { items: [perseverance, curiosity, spirit] },
        "/api/v2/rovers/curiosity/traverse": traverseOf("curiosity"),
        "/api/v2/rovers/curiosity/location": locationOf("curiosity"),
        "/api/v2/photos": page([photo(7)], 1),
        "/tiles/curiosity.json": answer,
      });
      window.history.replaceState(null, "", `/rovers/curiosity/map${nearQ("curiosity")}`);
      render(<App />);
      await screen.findByTestId("near-mode");
      await waitFor(() => expect(mapSvg()?.querySelector("path.route-base")).toBeTruthy());
      await settle();
      expect(tiles()).toHaveLength(0);
      expect(screen.queryByTestId("basemap-toggle")).toBeNull();
      expect(screen.queryByTestId("basemap-credit")).toBeNull();
      expect(mapSvg().querySelector("[class*='halo-']")).toBeNull();
      // the map area shows no alert (the photo search is a different section)
      expect(canvas().querySelector("[role=alert]")).toBeNull();
    });
  }
});

describe("near-basemap AC-2 the switch, shared with the route map", () => {
  it("near-basemap AC-2 a labelled checkbox in the legend, checked by default; off removes the layer and the credit, on brings them back", async () => {
    await ready();
    const box = toggle();
    expect(box.type).toBe("checkbox");
    expect(box.checked).toBe(true);
    expect(screen.getByRole("checkbox", { name: /basemap/i })).toBe(box);
    expect(box.closest(".mp-legend, .mp-tools")).not.toBeNull();
    expect(box.closest("svg")).toBeNull();
    expect(screen.getByTestId("basemap-credit")).toBeTruthy();

    fireEvent.click(box);
    await waitFor(() => expect(tiles()).toHaveLength(0));
    expect(screen.queryByTestId("basemap-credit")).toBeNull();
    expect(localStorage.getItem(KEY)).toBe("off");
    // the point, the radius and the address are untouched by the switch
    expect(mapSvg().querySelector("circle.ring")).not.toBeNull();
    expect(window.location.search).toContain("near=");

    fireEvent.click(toggle());
    await waitForTiles();
    expect((await screen.findByTestId("basemap-credit")).textContent).toContain(CREDIT);
    expect(localStorage.getItem(KEY)).not.toBe("off");
  });

  it("near-basemap AC-2 the switch is operated by the keyboard (Space on the focused checkbox) and has a visible label", async () => {
    await ready();
    const box = toggle();
    box.focus();
    expect(document.activeElement).toBe(box);
    expect(box.labels?.[0]?.textContent).toMatch(/basemap/i);

    // jsdom (and @testing-library fireEvent) does not turn Space into a click the way a browser does, and
    // user-event is not a dependency. So: dispatch the real Space keydown/keyup (the app must not swallow them
    // with preventDefault, which would block the browser's activation), then the click that a browser fires
    // on keyup of Space for a focused checkbox.
    const pressSpace = () => {
      const target = toggle();
      const down = fireEvent.keyDown(target, { key: " ", code: "Space" });
      const up = fireEvent.keyUp(target, { key: " ", code: "Space" });
      expect(down && up, "Space is not prevented").toBe(true);
      fireEvent.click(target);
    };

    pressSpace();
    await waitFor(() => expect(tiles()).toHaveLength(0));
    expect(screen.queryByTestId("basemap-credit")).toBeNull();
    expect(localStorage.getItem(KEY)).toBe("off");
    expect(toggle().checked).toBe(false);

    pressSpace();
    await waitForTiles();
    expect(await screen.findByTestId("basemap-credit")).toBeTruthy();
    expect(localStorage.getItem(KEY)).not.toBe("off");
    expect(toggle().checked).toBe(true);
  });

  it("near-basemap AC-2 stored 'off': the mode opens without a layer, with the switch unchecked", async () => {
    localStorage.setItem(KEY, "off");
    openNear();
    await screen.findByTestId("near-mode");
    await screen.findByTestId("basemap-toggle");
    await settle();
    expect(toggle().checked).toBe(false);
    expect(tiles()).toHaveLength(0);
    expect(screen.queryByTestId("basemap-credit")).toBeNull();
  });

  it("near-basemap AC-2 turned off here, the route map of the same rover opens without the basemap", async () => {
    await ready();
    fireEvent.click(toggle());
    await waitFor(() => expect(tiles()).toHaveLength(0));
    cleanup();

    openNear("curiosity", "");
    await screen.findByRole("table");
    await screen.findByTestId("basemap-toggle");
    await settle();
    expect(toggle().checked).toBe(false);
    expect(document.querySelectorAll("g.basemap image")).toHaveLength(0);
    expect(screen.queryByTestId("basemap-credit")).toBeNull();
  });

  it("near-basemap AC-2 turned off on the route map, this mode opens without the basemap; turned on here, the route map has it", async () => {
    openNear("curiosity", "");
    await screen.findByRole("table");
    await waitFor(() =>
      expect(document.querySelectorAll("g.basemap image").length).toBeGreaterThan(0),
    );
    fireEvent.click(screen.getByTestId("basemap-toggle"));
    await waitFor(() => expect(document.querySelectorAll("g.basemap image")).toHaveLength(0));
    cleanup();

    openNear();
    await screen.findByTestId("near-mode");
    await screen.findByTestId("basemap-toggle");
    await settle();
    expect(toggle().checked).toBe(false);
    expect(tiles()).toHaveLength(0);
    fireEvent.click(toggle());
    await waitForTiles();
    cleanup();

    openNear("curiosity", "");
    await screen.findByRole("table");
    await waitFor(() =>
      expect(document.querySelectorAll("g.basemap image").length).toBeGreaterThan(0),
    );
    expect(toggle().checked).toBe(true);
  });

  it("near-basemap AC-2 the state is shared between the rovers too (one key for all)", async () => {
    await ready("curiosity");
    fireEvent.click(toggle());
    await waitFor(() => expect(tiles()).toHaveLength(0));
    cleanup();
    openNear("perseverance");
    await screen.findByTestId("near-mode");
    await screen.findByTestId("basemap-toggle");
    await settle();
    expect(toggle().checked).toBe(false);
    expect(tiles()).toHaveLength(0);
  });
});

describe("near-basemap AC-3 the credit is plain text under the map", () => {
  it("near-basemap AC-3 a <p data-testid=basemap-credit> outside the svg and the map area; no button, no aria-expanded, not in the Tab order", async () => {
    await ready();
    const credit = screen.getByTestId("basemap-credit");
    expect(credit.tagName).toBe("P");
    expect(credit.textContent).toContain(CREDIT);
    expect(credit.closest("svg")).toBeNull();
    expect(credit.closest(".mp-wrap")).toBeNull();
    expect(canvas().contains(credit)).toBe(false);
    expect(credit.hasAttribute("aria-expanded")).toBe(false);
    expect(credit.hasAttribute("tabindex")).toBe(false);
    expect(credit.closest("button")).toBeNull();
    expect(credit.querySelectorAll("button, a, input, [tabindex]")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: new RegExp(CREDIT.slice(0, 20)) })).toBeNull();
    // under the map area, in the map card
    expect(before(canvas(), credit)).toBe(true);
    expect(credit.closest(".mp-card")).toBe(canvas().closest(".mp-card"));
    // a click on it does nothing
    const html = credit.outerHTML;
    fireEvent.click(credit);
    await settle();
    expect(screen.getByTestId("basemap-credit").outerHTML).toBe(html);
    // and does not place a point or activate the map
    expect(canvas().getAttribute("data-active")).toBe("false");
  });

  it("near-basemap AC-3 the credit shows with the layer: no description or the switch off means no credit", async () => {
    localStorage.setItem(KEY, "off");
    openNear();
    await screen.findByTestId("near-mode");
    await settle();
    expect(screen.queryByTestId("basemap-credit")).toBeNull();
  });
});

describe("near-basemap AC-4 edges over the imagery", () => {
  /** The view is fitted to the circle around the first stop, so that stop is at the centre of the 600 x 440 map. */
  const hoverFirstStop = async () => {
    await waitFor(() => {
      fireEvent.pointerMove(mapSvg(), { clientX: 301, clientY: 221, pointerType: "mouse" });
      expect(mapSvg().querySelector("circle.hover-ring")).not.toBeNull();
    });
  };

  it("near-basemap AC-4 with the basemap: a light and a dark halo lie under the route, the stops outside and inside the circle, the ring, the pin and the hover ring", async () => {
    await ready();
    await hoverFirstStop();
    const svg = mapSvg();
    const pairs: [string, string][] = [
      ["route-halo", "path.route-base"],
      ["route-halo-dots", "path.stops-base"],
      ["stops-in-halo", "path.stops-in"],
      ["ring-halo", "circle.ring"],
      ["pin-halo", ".pin-dot"],
      ["hover-ring-halo", "circle.hover-ring"],
    ];
    for (const [halo, line] of pairs) {
      const own = svg.querySelector(line);
      expect(own, line).not.toBeNull();
      for (const pol of ["halo-light", "halo-dark"]) {
        expect(svg.querySelector(`.${halo}.${pol}`), `${halo}.${pol}`).not.toBeNull();
      }
      for (const h of svg.querySelectorAll(`.${halo}`)) {
        expect(before(h, own!), `${halo} is under ${line}`).toBe(true);
      }
    }
    // the halos of the ring and of the hover ring have the shape of the ring
    for (const [halo, line] of [
      ["ring-halo", "circle.ring"],
      ["hover-ring-halo", "circle.hover-ring"],
    ] as const) {
      const ring = svg.querySelector(line)!;
      for (const h of svg.querySelectorAll(`circle.${halo}`)) {
        expect(h.getAttribute("cx")).toBe(ring.getAttribute("cx"));
        expect(h.getAttribute("cy")).toBe(ring.getAttribute("cy"));
        expect(h.getAttribute("r")).toBe(ring.getAttribute("r"));
      }
    }
  });

  it("near-basemap AC-4 the halos of the point follow the point: none without a point (route and stops keep theirs)", async () => {
    await ready("curiosity", "?near=");
    const svg = mapSvg();
    expect(svg.querySelector(".ring-halo, .pin-halo, .stops-in-halo")).toBeNull();
    for (const halo of ["route-halo", "route-halo-dots"]) {
      expect(svg.querySelector(`.${halo}.halo-light`), halo).not.toBeNull();
      expect(svg.querySelector(`.${halo}.halo-dark`), halo).not.toBeNull();
    }
  });

  it("near-basemap AC-4 without the basemap there are no halos at all (the look as before)", async () => {
    localStorage.setItem(KEY, "off");
    openNear();
    await screen.findByTestId("near-mode");
    await settle();
    await hoverFirstStop();
    const bad = [...mapSvg().querySelectorAll("*")].filter((e) =>
      [...e.classList].some((c) => /(^|-)halo-(light|dark)$|^[a-z-]+-halo$/.test(c)),
    );
    expect(bad.map((e) => e.getAttribute("class"))).toEqual([]);
    // the plain look keeps its old hover mark
    expect(mapSvg().querySelector("circle.halo")).not.toBeNull();
    expect(mapSvg().querySelector("circle.ring")).not.toBeNull();
  });

  it("near-basemap AC-4 the north arrow and the N are outlined only over the imagery: the svg is marked as having a basemap, and the stylesheet outlines the N in --map-bg", async () => {
    const css = readFileSync("src/map.css", "utf8");
    const rule = [...css.matchAll(/([^{}]+)\{([^}]*)\}/g)]
      .filter((m) => m[1]!.split(",").some((sel) => sel.includes(".has-basemap .north")))
      .map((m) => m[2]!)
      .join(";");
    expect(rule.replace(/\s/g, "")).toContain("stroke:var(--map-bg)");
    await ready();
    expect(mapSvg().classList.contains("has-basemap")).toBe(true);
    expect(mapSvg().querySelector("text.north")).not.toBeNull();
    fireEvent.click(toggle());
    await waitFor(() => expect(tiles()).toHaveLength(0));
    expect(mapSvg().classList.contains("has-basemap")).toBe(false);
  });
});

describe("near-basemap AC-6 wheel zoom needs an active map", () => {
  const wheel = (el: Element, init: WheelEventInit = {}) =>
    fireEvent.wheel(el, { deltaY: -100, clientX: 300, clientY: 200, ...init });
  const active = () => canvas().getAttribute("data-active");
  const click = (x = 5, y = 400) => {
    fireEvent.pointerDown(mapSvg(), { clientX: x, clientY: y, pointerType: "mouse" });
    fireEvent.pointerUp(mapSvg(), { clientX: x, clientY: y, pointerType: "mouse" });
  };
  const widthNow = () => Number(tiles()[0]!.getAttribute("width"));

  it("near-basemap AC-6 inactive: a plain wheel is not cancelled (the page scrolls) and the scale stays", async () => {
    await ready();
    expect(active()).toBe("false");
    const d0 = routeD();
    expect(wheel(canvas()), "the wheel event is left alone").toBe(true);
    await settle();
    expect(routeD()).toBe(d0);
  });

  it("near-basemap AC-6 a click places the point AND activates the map; then the plain wheel zooms around the cursor and is cancelled; up is closer, down is farther", async () => {
    await ready("curiosity", "?near=");
    expect(active()).toBe("false");
    expect(window.location.search).not.toMatch(/near=-?\d/);
    click();
    await waitFor(() => expect(window.location.search).toMatch(/near=-?\d/));
    await waitFor(() => expect(active()).toBe("true"));
    const d0 = routeD();
    const w0 = widthNow();
    expect(wheel(canvas(), { deltaY: -100 }), "the page does not scroll").toBe(false);
    await waitFor(() => expect(routeD()).not.toBe(d0));
    await waitFor(() => expect(widthNow()).toBeGreaterThan(w0));
    const w1 = widthNow();
    wheel(canvas(), { deltaY: 100 });
    await waitFor(() => expect(widthNow()).toBeLessThan(w1));
  });

  it("near-basemap AC-6 a click outside the map deactivates it", async () => {
    await ready();
    click();
    await waitFor(() => expect(active()).toBe("true"));
    const outside = screen.getByRole("heading", { level: 1 });
    fireEvent.pointerDown(outside);
    fireEvent.mouseDown(outside);
    fireEvent.click(outside);
    await waitFor(() => expect(active()).toBe("false"));
    expect(wheel(canvas())).toBe(true);
  });

  it("near-basemap AC-6 focus from the keyboard activates the map, leaving it deactivates", async () => {
    await ready();
    expect(active()).toBe("false");
    // focus counts when it comes from the keyboard (Tab), not from a script or a mouse click elsewhere
    fireEvent.keyDown(document.body, { key: "Tab" });
    canvas().focus();
    await waitFor(() => expect(active()).toBe("true"));
    expect(wheel(canvas())).toBe(false);
    canvas().blur();
    await waitFor(() => expect(active()).toBe("false"));
  });

  it("near-basemap AC-6 Ctrl and Cmd + wheel zoom even when the map is inactive", async () => {
    await ready();
    expect(active()).toBe("false");
    for (const mod of [{ ctrlKey: true }, { metaKey: true }]) {
      const d0 = routeD();
      expect(wheel(canvas(), mod), JSON.stringify(mod)).toBe(false);
      await waitFor(() => expect(routeD()).not.toBe(d0));
    }
  });

  it("near-basemap AC-6 a wheel with deltaY 0 does nothing, even on an active map", async () => {
    await ready();
    click();
    await waitFor(() => expect(active()).toBe("true"));
    const w0 = widthNow();
    const d0 = routeD();
    expect(wheel(canvas(), { deltaY: 0 }), "not prevented").toBe(true);
    await settle();
    expect(widthNow()).toBe(w0);
    expect(routeD()).toBe(d0);
  });

  it("near-basemap AC-6 the zoom step follows the wheel: ten tiny events zoom moderately", async () => {
    await ready();
    click();
    await waitFor(() => expect(active()).toBe("true"));
    const w0 = widthNow();
    for (let i = 0; i < 10; i++) wheel(canvas(), { deltaY: -4 });
    await settle();
    const ratio = widthNow() / w0;
    expect(ratio).toBeGreaterThan(1);
    expect(ratio).toBeLessThan(1.3);
  });

  it("near-basemap AC-6 the point under the cursor stays under the cursor while zooming", async () => {
    await ready();
    click();
    await waitFor(() => expect(active()).toBe("true"));
    const cx = 150;
    const cy = 100;
    const frac = () => {
      const t = tiles()[0]!;
      const g = (a: string) => Number(t.getAttribute(a));
      return { fx: (cx - g("x")) / g("width"), fy: (cy - g("y")) / g("height"), w: g("width") };
    };
    const a = frac();
    wheel(canvas(), { deltaY: -100, clientX: cx, clientY: cy });
    await waitFor(() => expect(frac().w).toBeGreaterThan(a.w));
    const b = frac();
    expect(b.fx).toBeCloseTo(a.fx, 2);
    expect(b.fy).toBeCloseTo(a.fy, 2);
  });

  it("near-basemap AC-6 the arrow keys still move the point between stops on the focused map (no regression)", async () => {
    await ready();
    canvas().focus();
    const q0 = window.location.search;
    fireEvent.keyDown(canvas(), { key: "ArrowRight" });
    await waitFor(() => expect(window.location.search).not.toBe(q0));
    expect(window.location.search).toContain("near=");
  });

  it("near-basemap AC-6 a drag that starts on the map and ends outside keeps it active and does not move the point", async () => {
    await ready();
    const q0 = window.location.search;
    fireEvent.pointerDown(mapSvg(), { clientX: 5, clientY: 400, pointerType: "mouse" });
    await waitFor(() => expect(active()).toBe("true"));
    fireEvent.pointerMove(mapSvg(), { clientX: 60, clientY: 380, pointerType: "mouse" });
    fireEvent.pointerMove(mapSvg(), { clientX: 700, clientY: 380, pointerType: "mouse" });
    fireEvent.pointerUp(document.body, { clientX: 900, clientY: 380, pointerType: "mouse" });
    await settle();
    expect(active()).toBe("true");
    expect(window.location.search).toBe(q0);
  });
});

describe("near-basemap AC-7 the footer describes the background and the controls", () => {
  const foot = () => document.querySelector("[data-testid=near-mode] .mp-foot")!.textContent ?? "";

  it("near-basemap AC-7 with the basemap: 'Background: orbital imagery.' and the new controls text, no word of the old one", async () => {
    await ready();
    expect(foot()).toContain("Background: orbital imagery.");
    expect(foot()).not.toContain("Plain background");
    expect(foot()).toContain("Drag to pan; click the map, then scroll to zoom.");
    expect(foot()).not.toContain("Ctrl + wheel to zoom");
  });

  it("near-basemap AC-7 without the basemap (switch off): 'Plain background: no imagery.' and the same controls text", async () => {
    localStorage.setItem(KEY, "off");
    openNear();
    await screen.findByTestId("near-mode");
    await screen.findByTestId("basemap-toggle");
    await settle();
    expect(foot()).toContain("Plain background: no imagery.");
    expect(foot()).not.toContain("orbital imagery");
    expect(foot()).toContain("Drag to pan; click the map, then scroll to zoom.");
  });

  it("near-basemap AC-7 without a description (404): the plain text too", async () => {
    openNear("curiosity", nearQ("curiosity"), null);
    await screen.findByTestId("near-mode");
    await settle();
    expect(foot()).toContain("Plain background: no imagery.");
    expect(foot()).toContain("Drag to pan; click the map, then scroll to zoom.");
  });

  it("near-basemap AC-7 the footer text follows the switch", async () => {
    await ready();
    fireEvent.click(toggle());
    await waitFor(() => expect(foot()).toContain("Plain background: no imagery."));
    fireEvent.click(toggle());
    await waitFor(() => expect(foot()).toContain("Background: orbital imagery."));
  });
});

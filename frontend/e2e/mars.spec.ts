import { expect, test, type CDPSession, type Page, type Route } from "@playwright/test";
import {
  globalLevel,
  globalTileFile,
  makeGlobalManifest,
  rowsAround,
  BOTH_SITES,
  type GlobalManifestJson,
  type Rows,
} from "../tests/fixtures/basemap/global";
import { bandHeight, nCols, nRows } from "../src/lib/globalGrid";
import { horizontalOverflow, watchPage } from "./helpers";
import {
  isMobile,
  json,
  mockApi,
  mockRoute,
  rover,
  serious,
  settleFrames,
  stopAt,
} from "./first-screen-mock";

// Stage 25 (docs/proposals/stage-25-whole-mars.md), screen `/mars` in a real browser: AC-1, AC-2 (centre), AC-3, AC-12,
// AC-14 (375 px) and the P1/P2 findings of docs/reviews/2026-12-17-mars-mockup.md that need layout (P1-1, P1-2, P2-3,
// P2-6, P2-8). Written from the specification and design/mockups/mars.html. The API and /tiles/** are intercepted: the
// small test set of `mars` tiles of stage 24 (levels 6 and 7, a 3 x 3 block round each rover site) with one added
// block at 0/360 degrees for AC-3. Named `mars AC-N` / `mars P2-N`. Viewports come from the projects of
// playwright.config.ts (`mobile` 375 x 812 with touch, `desktop` 1280 x 800).
// The findings of the review of the finished screen (docs/reviews/2026-12-23-mars-screen.md) are `mars review P2-N`.

const MAP = { name: /map of mars/i };
const marker = (page: Page, who: string, kind: "current position" | "landing site") =>
  page.getByRole("button", { name: new RegExp(`${who},? ${kind}`, "i") });

const ROVERS = [
  rover("perseverance", "Perseverance", 2031),
  rover("curiosity", "Curiosity", 5066),
  rover("ingenuity", "Ingenuity", 1069, "complete"),
  { ...rover("spirit", "Spirit", 2208, "complete"), landing_date: "2004-01-04" },
  { ...rover("opportunity", "Opportunity", 5111, "complete"), landing_date: "2004-01-25" },
];
const NOW = {
  curiosity: stopAt(5066, 1, 0, 137.364, -4.702),
  perseverance: stopAt(2031, 1, 0, 77.402, 18.466),
};

/** Level 0 over the whole planet: what the coarsest level of a real pyramid looks like. */
const wholePlanet = (z: number): Rows =>
  Object.fromEntries(
    Array.from({ length: nRows(z) }, (_, y) => [String(y), [[0, nCols(z, y) - 1]]]),
  ) as Rows;

/**
 * The test set of stage 24 plus a block of tiles on both sides of 0/360 degrees (the last columns and the first) and
 * level 0 everywhere (the default view of the whole planet needs tiles from edge to edge).
 */
function manifest(): GlobalManifestJson {
  const levels = [6, 7].map((z) => {
    const rows: Rows = rowsAround(z, BOTH_SITES);
    const bh = bandHeight(z);
    for (let y = Math.floor((90 - 3) / bh); y <= Math.floor((90 + 3) / bh); y++) {
      const n = nCols(z, y);
      (rows[String(y)] ??= []).push([0, 1], [n - 2, n - 1]);
    }
    return globalLevel(z, rows);
  });
  return makeGlobalManifest({ levels: [globalLevel(0, wholePlanet(0)), ...levels] });
}

const exists = (m: GlobalManifestJson, path: string) => {
  const hit = /\/(\d+)\/(\d+)\/(\d+)\.webp$/.exec(path);
  if (!hit) return false;
  const [z, x, y] = [Number(hit[1]), Number(hit[2]), Number(hit[3])];
  return !!m.levels.find((l) => l.z === z)?.rows[String(y)]?.some(([a, b]) => x >= a && x <= b);
};

interface Net {
  tiles: string[];
  missing: string[];
}

async function setup(page: Page, opts: { mars?: "404" } = {}): Promise<Net> {
  await mockApi(page);
  const m = manifest();
  const net: Net = { tiles: [], missing: [] };
  await page.route(
    (url) => url.pathname === "/api/v2/rovers",
    (r) => json(r, { items: ROVERS }),
  );
  for (const id of ["curiosity", "perseverance"] as const) {
    await page.route(
      (url) => url.pathname === `/api/v2/rovers/${id}/location`,
      (r) =>
        json(r, {
          rover: id,
          available: true,
          updated_at: "2026-12-17T10:00:00Z",
          source_max_sol: NOW[id].sol,
          items: [NOW[id]],
        }),
    );
  }
  await page.route(
    (url) => url.pathname.startsWith("/tiles/"),
    async (route: Route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/tiles/mars.json") {
        if (opts.mars === "404") return route.fulfill({ status: 404, body: "Not found" });
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          headers: { "Cache-Control": "no-cache" },
          body: JSON.stringify(m),
        });
      }
      if (path.includes("/mars/") && exists(m, path)) {
        net.tiles.push(path);
        return route.fulfill({
          status: 200,
          contentType: "image/webp",
          headers: { "Cache-Control": "public, max-age=31536000, immutable" },
          body: globalTileFile(),
        });
      }
      net.missing.push(path);
      return route.fulfill({ status: 404, body: "Not found" });
    },
  );
  return net;
}

/**
 * Wait for the data, not for a marker: a marker out of view is not drawn, and on a phone rovers that are close are one
 * cluster. The list under the map says when both positions have arrived.
 */
async function open(page: Page, query = "") {
  await page.goto(`/mars${query}`);
  await expect(page.getByRole("group", MAP)).toBeVisible();
  await expect(page.getByText("Current position and landing site")).toHaveCount(2);
  await page.waitForLoadState("networkidle");
  await settleFrames(page);
}

const query = (page: Page) => {
  const p = new URL(page.url()).searchParams;
  return {
    lat: Number(p.get("lat") ?? NaN),
    lon: Number(p.get("lon") ?? NaN),
    z: Number(p.get("z") ?? NaN),
  };
};

/** Coverage of the line y = `at` from `x0` to `x1` by the tiles of the last sublayer of `mars`, measured in the page. */
const covered = (page: Page, at: number, x0: number, x1: number) =>
  page.evaluate(
    ([y, a, b]) => {
      const groups = [...document.querySelectorAll('[data-layer="mars"]')].filter((g) =>
        g.querySelector("image"),
      );
      const top = groups.at(-1);
      if (!top) return false;
      const spans = [...top.querySelectorAll("image")]
        .map((i) => i.getBoundingClientRect())
        .filter((r) => r.top <= y! && y! <= r.bottom)
        .map((r) => [r.left, r.right] as const)
        .sort((p, q) => p[0] - q[0]);
      let reach = a!;
      for (const [l, r] of spans) {
        if (l > reach + 1) break;
        reach = Math.max(reach, r);
      }
      return reach >= b! - 1;
    },
    [at, x0, x1] as const,
  );

const boxOf = async (loc: ReturnType<Page["locator"]>) => (await loc.boundingBox())!;

test.describe("mars: desktop", () => {
  test.beforeEach(() => test.skip(isMobile(), "desktop only"));

  test("mars AC-1: the whole planet, within the tile limits, no console errors", async ({
    page,
  }) => {
    const w = watchPage(page);
    const net = await setup(page);
    await open(page);
    const map = await boxOf(page.getByRole("group", MAP));
    // the default view is one planet wide: 360 degrees over the width of the map, tiles from edge to edge
    expect(await covered(page, map.y + map.height / 2, map.x, map.x + map.width)).toBe(true);
    // the coarsest level there is serves this view (chooseGlobalLevel)
    expect(net.tiles.length).toBeGreaterThan(0);
    expect(net.tiles.filter((t) => !t.includes("/mars/0/"))).toEqual([]);
    const perLayer = await page.evaluate(() =>
      [...document.querySelectorAll('[data-layer="mars"]')].map(
        (g) => g.querySelectorAll("image").length,
      ),
    );
    for (const n of perLayer) expect(n).toBeLessThanOrEqual(48);
    expect(new Set(net.tiles).size).toBeLessThanOrEqual(150);
    expect(net.missing).toEqual([]);
    expect(w.consoleErrors).toEqual([]);
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
  });

  test("mars AC-2: ?lat&lon&z puts the point in the centre of the map", async ({ page }) => {
    await setup(page);
    await open(page, "?lat=-4.5895&lon=137.4417&z=6");
    const map = await boxOf(page.getByRole("group", MAP));
    const m = await boxOf(marker(page, "Curiosity", "landing site").first());
    expect(Math.abs(m.x + m.width / 2 - (map.x + map.width / 2))).toBeLessThanOrEqual(1);
    expect(Math.abs(m.y + m.height / 2 - (map.y + map.height / 2))).toBeLessThanOrEqual(1);
  });

  test("mars AC-3: no gap at 0/360 degrees; a drag of 720 degrees east comes back to the same place", async ({
    page,
  }) => {
    const w = watchPage(page);
    const net = await setup(page);
    await open(page, "?lat=0&lon=-0.05&z=6");
    const map = await boxOf(page.getByRole("group", MAP));
    const cx = map.x + map.width / 2;
    const cy = map.y + map.height / 2;
    expect(await covered(page, cy, cx - 40, cx + 40)).toBe(true);
    expect(net.missing).toEqual([]);

    // whole planet by width: one drag of half the map width is 180 degrees
    await page.goto("/mars");
    await expect(marker(page, "Curiosity", "landing site").first()).toBeVisible();
    await page.waitForLoadState("networkidle");
    const m2 = await boxOf(page.getByRole("group", MAP));
    const start = { x: m2.x + m2.width - 20, y: m2.y + m2.height / 2 };
    const seen: number[] = [];
    for (let i = 0; i < 4; i++) {
      await page.mouse.move(start.x, start.y);
      await page.mouse.down();
      await page.mouse.move(start.x - m2.width / 2, start.y, { steps: 12 });
      await page.mouse.up();
      await settleFrames(page);
      await expect.poll(() => query(page).lon).not.toBe(seen.at(-1) ?? NaN);
      seen.push(query(page).lon);
    }
    for (const lon of seen) {
      expect(lon).toBeGreaterThanOrEqual(-180);
      expect(lon).toBeLessThanOrEqual(180);
    }
    // 4 x 180 degrees east: the centre is where it started (longitude 100 of the default view)
    expect(Math.abs(((seen.at(-1)! - 100 + 540) % 360) - 180)).toBeLessThan(2);
    await expect(marker(page, "Curiosity", "landing site").first()).toBeVisible();
    expect(w.consoleErrors).toEqual([]);
  });

  test("mars AC-10: without mars.json the page says so and still works", async ({ page }) => {
    const w = watchPage(page);
    await setup(page, { mars: "404" });
    await page.goto("/mars");
    await expect(page.getByText("Imagery unavailable").first()).toBeVisible();
    await expect(marker(page, "Spirit", "landing site").first()).toBeVisible();
    await expect(page.getByText("Show on map")).toHaveCount(4);
    // the only failed response is the description itself
    expect(w.badResponses.filter((b) => !b.includes("/tiles/mars.json"))).toEqual([]);
  });

  test("mars AC-14: 'Mars' in the header, current on /mars", async ({ page }) => {
    await setup(page);
    await open(page);
    const link = page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Mars" });
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute("aria-current", "page");
  });

  test("mars P2-8: a marker at the top right edge stays visible next to its card", async ({
    page,
  }) => {
    await setup(page);
    await open(page, "?lat=-4.5895&lon=137.4417&z=6");
    // scale of the view from the pair of markers of Curiosity: its position is 0.1125 degrees south of the landing
    const a = await boxOf(marker(page, "Curiosity", "landing site").first());
    const b = await boxOf(marker(page, "Curiosity", "current position").first());
    const ppd = Math.abs(b.y - a.y) / 0.1125;
    const map = await boxOf(page.getByRole("group", MAP));
    const kx = Math.cos((4.6 * Math.PI) / 180);
    // put the landing site 40 px from the top right corner of the map
    const lat = -4.5895 - (map.height / 2 - 40) / ppd;
    const lon = 137.4417 - (map.width / 2 - 40) / (ppd * kx);
    await page.goto(`/mars?lat=${lat.toFixed(4)}&lon=${lon.toFixed(4)}&z=6`);
    await page.waitForLoadState("networkidle");
    const mk = marker(page, "Curiosity", "landing site").first();
    await mk.click();
    const card = page.getByRole("dialog");
    await expect(card).toBeVisible();
    await settleFrames(page);
    const m = await boxOf(mk);
    const c = await boxOf(card);
    const mp = await boxOf(page.getByRole("group", MAP));
    const overlap =
      m.x < c.x + c.width && m.x + m.width > c.x && m.y < c.y + c.height && m.y + m.height > c.y;
    expect(overlap, "the marker is under its card").toBe(false);
    expect(m.x).toBeGreaterThanOrEqual(mp.x);
    expect(m.x + m.width).toBeLessThanOrEqual(mp.x + mp.width);
    expect(m.y).toBeGreaterThanOrEqual(mp.y);
  });

  for (const scheme of ["light", "dark"] as const) {
    test(`mars: no serious axe violations, no sideways scroll (${scheme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme });
      await setup(page);
      await open(page);
      expect(await serious(page)).toEqual([]);
      await marker(page, "Spirit", "landing site").first().click();
      await expect(page.getByRole("dialog")).toBeVisible();
      expect(await serious(page)).toEqual([]);
      const o = await horizontalOverflow(page);
      expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
    });
  }
});

const clusterOf = (page: Page, who: string) =>
  page.getByRole("button", { name: new RegExp(`rovers: .*\\b${who}\\b.*Zoom in`, "i") });

/** Activate clusters that name the rover (each zooms in) until its own marker is on the map. */
async function reveal(page: Page, who: string, kind: "current position" | "landing site") {
  const own = marker(page, who, kind).first();
  for (let i = 0; i < 6 && (await clusterOf(page, who).count()) > 0; i++) {
    await clusterOf(page, who).first().click();
    await settleFrames(page);
  }
  await expect(own, `${who} ${kind}`).toBeVisible();
  return own;
}

async function touch(
  cdp: CDPSession,
  type: "touchStart" | "touchMove" | "touchEnd",
  points: { x: number; y: number }[],
) {
  await cdp.send("Input.dispatchTouchEvent", {
    type,
    touchPoints: type === "touchEnd" ? [] : points.map((p, id) => ({ x: p.x, y: p.y, id })),
  });
}

test.describe("mars: phone (375 x 812, touch)", () => {
  test.beforeEach(() => test.skip(!isMobile(), "mobile only"));

  test("mars AC-12: no sideways scroll, buttons >= 44 px, one finger moves the map, two fingers zoom", async ({
    page,
  }) => {
    const w = watchPage(page);
    await setup(page);
    await open(page);
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);

    for (const name of ["Zoom in", "Zoom out"]) {
      const b = await boxOf(page.getByRole("button", { name, exact: true }));
      expect(b.width, name).toBeGreaterThanOrEqual(44);
      expect(b.height, name).toBeGreaterThanOrEqual(44);
    }
    const mapLoc = page.getByRole("group", MAP);
    await mapLoc.scrollIntoViewIfNeeded();
    const map = await boxOf(mapLoc);
    const cdp = await page.context().newCDPSession(page);
    const c = { x: map.x + map.width / 2, y: map.y + Math.min(map.height, 600) / 2 };

    // P2-3: before the first touch of the map a vertical swipe scrolls the page
    await page.evaluate(() => window.scrollTo(0, 0));
    await mapLoc.scrollIntoViewIfNeeded();
    const y0 = await page.evaluate(() => window.scrollY);
    await touch(cdp, "touchStart", [{ x: c.x, y: c.y }]);
    for (let i = 1; i <= 10; i++) await touch(cdp, "touchMove", [{ x: c.x, y: c.y - i * 12 }]);
    await touch(cdp, "touchEnd", []);
    await settleFrames(page);
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(y0);
    // mars-p3 AC-7: the swipe did not switch the map on
    expect(await mapLoc.evaluate((n) => getComputedStyle(n).touchAction)).not.toBe("none");

    // after a touch of the map `touch-action` is none and one finger drags the map without scrolling the page
    await page.evaluate(() => window.scrollTo(0, 0));
    await mapLoc.scrollIntoViewIfNeeded();
    const map2 = await boxOf(mapLoc);
    const d = { x: map2.x + map2.width / 2, y: map2.y + 60 };
    await touch(cdp, "touchStart", [d]);
    await touch(cdp, "touchEnd", []);
    await expect.poll(() => mapLoc.evaluate((n) => getComputedStyle(n).touchAction)).toBe("none");
    const scrollBefore = await page.evaluate(() => window.scrollY);
    const before = query(page);
    await touch(cdp, "touchStart", [d]);
    for (let i = 1; i <= 10; i++)
      await touch(cdp, "touchMove", [{ x: d.x - i * 12, y: d.y + i * 3 }]);
    await touch(cdp, "touchEnd", []);
    await expect.poll(() => query(page).lon).not.toBe(before.lon);
    expect(await page.evaluate(() => window.scrollY)).toBe(scrollBefore);

    // two fingers moving apart zoom in
    await page.goto("/mars?lat=0&lon=100&z=2");
    await page.waitForLoadState("networkidle");
    await mapLoc.scrollIntoViewIfNeeded();
    const map3 = await boxOf(mapLoc);
    const m = { x: map3.x + map3.width / 2, y: map3.y + map3.height / 2 };
    const z0 = query(page).z;
    await touch(cdp, "touchStart", [
      { x: m.x - 30, y: m.y },
      { x: m.x + 30, y: m.y },
    ]);
    for (let i = 1; i <= 10; i++) {
      await touch(cdp, "touchMove", [
        { x: m.x - 30 - i * 10, y: m.y },
        { x: m.x + 30 + i * 10, y: m.y },
      ]);
    }
    await touch(cdp, "touchEnd", []);
    await expect.poll(() => query(page).z).toBeGreaterThan(z0);
    expect(w.consoleErrors).toEqual([]);
  });

  test("mars P1-1: the default view holds the four landing sites and both positions", async ({
    page,
  }) => {
    await setup(page);
    await open(page);
    const inMap = async (loc: ReturnType<Page["locator"]>) => {
      const map = await boxOf(page.getByRole("group", MAP));
      const found = await Promise.all(
        (await loc.all()).map(async (m) => {
          const k = await m.boundingBox();
          if (!k) return false;
          // the centre of the marker: the point it stands for
          const x = k.x + k.width / 2;
          const y = k.y + k.height / 2;
          return x >= map.x && x <= map.x + map.width && y >= map.y && y <= map.y + map.height;
        }),
      );
      return found.some(Boolean);
    };
    for (const [who, kind] of [
      ["Curiosity", "landing site"],
      ["Perseverance", "landing site"],
      ["Spirit", "landing site"],
      ["Opportunity", "landing site"],
      ["Curiosity", "current position"],
      ["Perseverance", "current position"],
    ] as const) {
      // every check starts from the default view, a cluster zooms the map
      await open(page);
      const own = await inMap(marker(page, who, kind));
      const clustered = await inMap(clusterOf(page, who));
      expect(own || clustered, `${who} ${kind} is on the default view`).toBe(true);
      if (!own) {
        await reveal(page, who, kind);
        expect(await inMap(marker(page, who, kind)), `${who} ${kind} after the cluster`).toBe(true);
      }
    }
  });

  test("mars P1-2: the 44 px hit areas of different markers do not overlap (or they are one cluster)", async ({
    page,
  }) => {
    await setup(page);
    await open(page);
    const boxes = await Promise.all(
      (
        await page.getByRole("button", { name: /(current position|landing site|rovers?:)/i }).all()
      ).map(async (b) => ({
        name: (await b.getAttribute("aria-label")) ?? "",
        box: await b.boundingBox(),
      })),
    );
    const live = boxes.filter((b) => b.box);
    expect(live.length).toBeGreaterThan(0);
    for (const { name, box } of live) {
      expect(box!.width, name).toBeGreaterThanOrEqual(44);
      expect(box!.height, name).toBeGreaterThanOrEqual(44);
    }
    const rover = (n: string) => n.split(",")[0];
    for (let i = 0; i < live.length; i++) {
      for (let j = i + 1; j < live.length; j++) {
        const a = live[i]!.box!;
        const b = live[j]!.box!;
        const hit =
          a.x < b.x + b.width &&
          a.x + a.width > b.x &&
          a.y < b.y + b.height &&
          a.y + a.height > b.y;
        if (hit)
          expect(rover(live[i]!.name), `${live[i]!.name} overlaps ${live[j]!.name}`).toBe(
            rover(live[j]!.name),
          );
      }
    }
  });

  test("mars AC-14: 'Mars' is reachable in the header at 375 px", async ({ page }) => {
    await setup(page);
    await page.goto("/");
    const more = page
      .getByRole("group", { name: /more/i })
      .or(page.locator("summary", { hasText: "More" }));
    if (await more.count()) await more.first().click();
    const link = page.getByRole("link", { name: "Mars", exact: true }).first();
    await link.focus();
    await expect(link).toBeVisible();
    const b = await boxOf(link);
    expect(b.x).toBeGreaterThanOrEqual(0);
    expect(b.x + b.width).toBeLessThanOrEqual(page.viewportSize()!.width + 1);
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
  });

  test("mars P2-6: the zoom buttons of the rover maps are at least 44 x 44", async ({ page }) => {
    await mockApi(page);
    await mockRoute(page, "curiosity", [
      stopAt(10, 1, 0, 137.291, -4.541),
      stopAt(20, 2, 4, 137.293, -4.543),
      stopAt(30, 3, 8, 137.295, -4.545),
    ]);
    await page.route(
      (url) => url.pathname.startsWith("/tiles/"),
      (r) => r.fulfill({ status: 404, body: "Not found" }),
    );
    await page.goto("/rovers/curiosity/map");
    await expect(page.getByTestId("route-map-canvas")).toBeVisible();
    for (const name of ["Zoom in", "Zoom out"]) {
      const b = await boxOf(page.getByRole("button", { name, exact: true }).first());
      expect(b.width, name).toBeGreaterThanOrEqual(44);
      expect(b.height, name).toBeGreaterThanOrEqual(44);
    }
  });
});

// ----- review of the finished screen, P2 -----

const zoomButton = (page: Page, name: "Zoom in" | "Zoom out") =>
  page.getByRole("button", { name, exact: true });

/** Level and height in px of a tile of the chosen level: together they give the scale of the view. */
const scaleNow = (page: Page) =>
  page.evaluate(() => {
    const top = [...document.querySelectorAll('[data-layer="mars"]')]
      .filter((g) => g.querySelector("image"))
      .at(-1);
    const image = top?.querySelector("image");
    if (!image) return { z: -1, h: 0 };
    const z = Number(/\/mars\/(\d+)\//.exec(image.getAttribute("href") ?? "")?.[1] ?? NaN);
    return { z, h: image.getBoundingClientRect().height };
  });

async function reloadKeepsScale(page: Page) {
  await page.waitForLoadState("networkidle");
  await settleFrames(page);
  const before = await scaleNow(page);
  expect(before.h).toBeGreaterThan(0);
  await page.reload();
  await expect(page.getByText("Current position and landing site")).toHaveCount(2);
  await page.waitForLoadState("networkidle");
  await settleFrames(page);
  const after = await scaleNow(page);
  expect(after.z, page.url()).toBe(before.z);
  expect(Math.abs(after.h / before.h - 1), page.url()).toBeLessThanOrEqual(0.05);
}

interface Rect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}
const overlaps = (a: Rect, b: Rect) =>
  a.left < b.right - 1 && a.right > b.left + 1 && a.top < b.bottom - 1 && a.bottom > b.top + 1;

/** Markers, labels, true points and leader lines of the map, as drawn. */
const layout = (page: Page) =>
  page.getByRole("group", MAP).evaluate((map) => {
    const rect = (e: Element) => {
      const r = e.getBoundingClientRect();
      return { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
    };
    const markers = [...map.querySelectorAll("button")]
      .map((b) => ({ name: b.getAttribute("aria-label") ?? "", b }))
      .filter((x) => /current position|landing site|rovers:/i.test(x.name))
      .map((x) => ({
        name: x.name,
        hit: rect(x.b),
        icon: rect(x.b.firstElementChild ?? x.b),
      }));
    // a label of one rover, "landing", or the names under a cluster
    const text = /^(landing|(Curiosity|Perseverance|Spirit|Opportunity)( landing|(, \w+)+)?)$/;
    const labels = [...map.querySelectorAll("*")]
      .filter((e) => e.children.length === 0 && text.test((e.textContent ?? "").trim()))
      .filter((e) => e.getClientRects().length > 0)
      .map((e) => ({ text: (e.textContent ?? "").trim(), box: rect(e) }));
    const points = [...map.querySelectorAll(".mars-true")].map(rect);
    const leaders = [...map.querySelectorAll(".mars-leader")].map((l) =>
      parseFloat(getComputedStyle(l).strokeWidth),
    );
    return { map: rect(map), markers, labels, points, leaders };
  });

type Layout = Awaited<ReturnType<typeof layout>>;

const centre = (r: Rect) => ({ x: (r.left + r.right) / 2, y: (r.top + r.bottom) / 2 });
const distance = (a: Rect, b: Rect) =>
  Math.hypot(centre(a).x - centre(b).x, centre(a).y - centre(b).y);

/** The marker a label belongs to. */
function ownerOf(l: Layout["labels"][number], markers: Layout["markers"]) {
  const who = l.text.split(/[ ,]/)[0]!;
  const want =
    l.text === "landing"
      ? markers.filter((m) => /landing site/i.test(m.name))
      : l.text.includes(",")
        ? markers.filter((m) => /rovers:/i.test(m.name) && m.name.includes(l.text))
        : l.text.endsWith(" landing")
          ? markers.filter((m) => m.name === `${who}, landing site`)
          : markers.filter((m) => m.name.startsWith(`${who},`) && /current/i.test(m.name));
  return [...want].sort((a, b) => distance(l.box, a.hit) - distance(l.box, b.hit))[0];
}

test.describe("mars: review P2, both widths", () => {
  test("mars review P2-3: in the default view no label covers a foreign marker or label; hit areas stay inside the map", async ({
    page,
  }) => {
    await setup(page);
    await open(page);
    const { map, markers, labels } = await layout(page);
    expect(markers.length).toBeGreaterThan(0);
    expect(labels.length).toBeGreaterThan(0);
    for (const m of markers) {
      expect(m.hit.left, m.name).toBeGreaterThanOrEqual(map.left - 0.5);
      expect(m.hit.right, m.name).toBeLessThanOrEqual(map.right + 0.5);
      expect(m.hit.top, m.name).toBeGreaterThanOrEqual(map.top - 0.5);
      expect(m.hit.bottom, m.name).toBeLessThanOrEqual(map.bottom + 0.5);
    }
    const bad: string[] = [];
    for (const [i, l] of labels.entries()) {
      const own = ownerOf(l, markers);
      for (const m of markers) {
        if (m === own) continue;
        // the other marker of the same rover: what is seen (the icon); another rover: the whole hit area
        const sameRover = own && m.name.split(",")[0] === own.name.split(",")[0];
        if (overlaps(l.box, sameRover ? m.icon : m.hit)) bad.push(`"${l.text}" on ${m.name}`);
      }
      for (const other of labels.slice(i + 1)) {
        if (overlaps(l.box, other.box)) bad.push(`"${l.text}" on "${other.text}"`);
      }
    }
    expect(bad).toEqual([]);
  });

  test("mars review P2-4: every ring of a spread pair says 'landing'; a 2 px line that no label hides", async ({
    page,
  }) => {
    await setup(page);
    await open(page);
    const { markers, labels, points, leaders } = await layout(page);
    const pairs = ["Curiosity", "Perseverance"].filter(
      (r) => markers.filter((m) => m.name.startsWith(`${r},`)).length === 2,
    );
    expect(pairs.length).toBeGreaterThan(0);
    for (const r of pairs) {
      const ring = markers.find((m) => m.name === `${r}, landing site`)!;
      const mine = labels.filter((l) => l.text === "landing" && ownerOf(l, markers) === ring);
      expect(mine, `"landing" at the ring of ${r}`).toHaveLength(1);
      expect(distance(mine[0]!.box, ring.hit), r).toBeLessThanOrEqual(48);
    }
    expect(leaders.length).toBeGreaterThan(0);
    for (const w of leaders) expect(w).toBeGreaterThanOrEqual(2);
    for (const p of points) {
      const c = centre(p);
      const hidden = labels.filter(
        (l) => c.x > l.box.left && c.x < l.box.right && c.y > l.box.top && c.y < l.box.bottom,
      );
      expect(hidden.map((l) => l.text)).toEqual([]);
    }
  });

  test("mars review P2-7: a visible hint under the map that fits the pointer", async ({ page }) => {
    await setup(page);
    await open(page);
    const fine = page.getByText("Drag to pan; click the map, then scroll to zoom");
    const coarse = page.getByText("Tap the map, then drag; pinch to zoom");
    const [shown, hidden] = isMobile() ? [coarse, fine] : [fine, coarse];
    await expect(shown).toBeVisible();
    await expect(hidden).toBeHidden();
    const map = await boxOf(page.getByRole("group", MAP));
    const hint = await boxOf(shown);
    expect(hint.y).toBeGreaterThanOrEqual(map.y + map.height - 1);
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
  });

  test("mars review P2-8: one step in from the default view survives a reload", async ({
    page,
  }) => {
    await setup(page);
    await open(page);
    const start = page.url();
    await zoomButton(page, "Zoom in").click();
    await expect.poll(() => page.url()).not.toBe(start);
    await reloadKeepsScale(page);
  });
});

test.describe("mars: review P2, phone", () => {
  test.beforeEach(() => test.skip(!isMobile(), "mobile only"));

  test("mars review P2-1: 'Whole planet' shows 360 degrees across the map and 'Zoom out' is disabled", async ({
    page,
  }) => {
    await setup(page);
    await open(page);
    await page.getByRole("button", { name: "Whole planet" }).click();
    await expect(zoomButton(page, "Zoom out")).toBeDisabled();
    await page.waitForLoadState("networkidle");
    await settleFrames(page);
    const map = await boxOf(page.getByRole("group", MAP));
    const { z, h } = await scaleNow(page);
    // pixels per degree from the height of a tile (a band of `bandHeight(z)` degrees); 3 % for the seam overlap
    const degrees = map.width / (h / bandHeight(z));
    expect(Math.abs(degrees / 360 - 1), `${degrees} degrees`).toBeLessThanOrEqual(0.03);
    expect(await covered(page, map.y + map.height / 2, map.x, map.x + map.width)).toBe(true);
  });

  for (const who of ["Perseverance", "Opportunity"]) {
    test(`mars review P2-2: the card of ${who} is under the map and hides no part of its marker`, async ({
      page,
    }) => {
      await setup(page);
      await open(page);
      const mk = await reveal(page, who, "landing site");
      const map = page.getByRole("group", MAP);
      const height = (await boxOf(map)).height;
      await mk.click();
      const card = page.getByRole("dialog");
      await expect(card).toBeVisible();
      await settleFrames(page);
      expect(Math.abs((await boxOf(map)).height - height)).toBeLessThanOrEqual(0.5);

      await mk.scrollIntoViewIfNeeded();
      const m = await boxOf(mk);
      const c = await boxOf(card);
      const mp = await boxOf(map);
      expect(m.x).toBeGreaterThanOrEqual(mp.x - 0.5);
      expect(m.x + m.width).toBeLessThanOrEqual(mp.x + mp.width + 0.5);
      expect(m.y).toBeGreaterThanOrEqual(mp.y - 0.5);
      expect(m.y + m.height).toBeLessThanOrEqual(mp.y + mp.height + 0.5);
      const onTop = await mk.evaluate((el) => {
        const r = el.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return el.contains(hit) ? "marker" : (hit?.outerHTML.slice(0, 80) ?? "nothing");
      });
      expect(onTop).toBe("marker");
      // in the flow right under the map, inside the block of the map, before the imagery credit
      expect(c.y).toBeGreaterThanOrEqual(mp.y + mp.height - 1);
      expect(c.y - (mp.y + mp.height)).toBeLessThanOrEqual(16);
      expect(Math.abs(c.width - mp.width)).toBeLessThanOrEqual(4);
      const credit = await boxOf(page.getByText("Imagery:"));
      expect(credit.y).toBeGreaterThanOrEqual(c.y + c.height - 1);
      const o = await horizontalOverflow(page);
      expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);

      await page.keyboard.press("Escape");
      await expect(card).toBeHidden();
      expect(Math.abs((await boxOf(map)).height - height)).toBeLessThanOrEqual(0.5);
    });
  }

  test("mars review P2-5: the names of the rovers are written under a cluster", async ({
    page,
  }) => {
    await setup(page);
    await open(page);
    const all = page.getByRole("button", { name: /rovers: .*Zoom in/i });
    expect(await all.count()).toBeGreaterThan(0);
    const map = await boxOf(page.getByRole("group", MAP));
    for (const cluster of await all.all()) {
      const label = (await cluster.getAttribute("aria-label"))!;
      const names = /rovers: (.*)\. Zoom in/i.exec(label)![1]!;
      const text = page.getByRole("group", MAP).getByText(names, { exact: true });
      await expect(text).toBeVisible();
      const t = await boxOf(text);
      const c = await boxOf(cluster);
      expect(t.y, names).toBeGreaterThanOrEqual(c.y + c.height / 2);
      expect(t.y - (c.y + c.height), names).toBeLessThanOrEqual(12);
      expect(t.x + t.width / 2, names).toBeGreaterThanOrEqual(c.x - 22);
      expect(t.x + t.width / 2, names).toBeLessThanOrEqual(c.x + c.width + 22);
      expect(t.x).toBeGreaterThanOrEqual(map.x);
      expect(t.x + t.width).toBeLessThanOrEqual(map.x + map.width);
    }
  });

  test("mars review P2-6: Enter on a cluster puts the focus on a marker of its rovers", async ({
    page,
  }) => {
    await setup(page);
    await open(page);
    const cluster = page.getByRole("button", { name: /rovers: .*Zoom in/i }).first();
    const label = (await cluster.getAttribute("aria-label"))!;
    const rovers = /rovers: (.*)\. Zoom in/i.exec(label)![1]!.split(", ");
    await cluster.focus();
    await page.keyboard.press("Enter");
    const focused = () =>
      page.evaluate(() => document.activeElement?.getAttribute("aria-label") ?? "");
    await expect
      .poll(focused)
      .toMatch(
        new RegExp(
          `^(${rovers.join("|")}), (current position|landing site)$|rovers: .*(${rovers.join("|")})`,
        ),
      );
  });

  test("mars review P2-8: the view of an opened cluster survives a reload", async ({ page }) => {
    await setup(page);
    await open(page);
    const start = page.url();
    await page
      .getByRole("button", { name: /rovers: .*Zoom in/i })
      .first()
      .click();
    await expect.poll(() => page.url()).not.toBe(start);
    await reloadKeepsScale(page);
  });

  test("mars review P2-8: the whole planet survives a reload", async ({ page }) => {
    await setup(page);
    await open(page);
    await page.getByRole("button", { name: "Whole planet" }).click();
    await expect(zoomButton(page, "Zoom out")).toBeDisabled();
    await expect.poll(() => page.url()).toMatch(/z=-/); // the address follows the view with a delay
    await reloadKeepsScale(page);
  });
});

// ----- docs/proposals/mars-p3-polish.md: what needs a real layout -----

/** Pairs of boxes that cross: meridian and parallel labels against markers, their names, 'Map edge', the readout. */
const gridClashes = (page: Page) =>
  page.evaluate(() => {
    const rects = (sel: string) =>
      [...document.querySelectorAll(sel)].map((e) => ({
        text: (e.textContent ?? "").trim(),
        r: e.getBoundingClientRect(),
      }));
    const grid = rects('[data-testid="grid-label"]').filter((g) => g.text !== "Map edge");
    const edges = [...document.querySelectorAll("svg text")]
      .filter((e) => e.textContent?.trim() === "Map edge")
      .map((e) => ({ text: "Map edge", r: e.getBoundingClientRect() }));
    const others = [
      ...rects(".mars-mk-ico"),
      ...rects(".mars-lab"),
      ...rects('[data-testid="coord-readout"]'),
      ...edges,
    ];
    const hits: string[] = [];
    for (const g of grid)
      for (const o of others)
        if (
          g.r.left < o.r.right &&
          o.r.left < g.r.right &&
          g.r.top < o.r.bottom &&
          o.r.top < g.r.bottom
        )
          hits.push(`${g.text} x ${o.text || "marker"}`);
    return { grid: grid.length, hits };
  });

test.describe("mars-p3: grid labels (375 and 1280 px)", () => {
  for (const q of [
    "",
    "?lat=0&lon=0&z=1",
    "?lat=-80&lon=10&z=3",
    "?lat=0&lon=100&z=6",
    "?lat=0&lon=101.5&z=6",
    "?lat=0&lon=103&z=6",
  ]) {
    test(`mars-p3 AC-3 AC-4 /mars${q}: no grid label under a marker, a name or the readout`, async ({
      page,
    }) => {
      await setup(page);
      await open(page, q);
      const seen = await gridClashes(page);
      expect(seen.grid).toBeGreaterThan(0);
      expect(seen.hits).toEqual([]);
    });
  }

  test("mars-p3 AC-6: the announcement of the centre takes no room on the screen", async ({
    page,
  }) => {
    await setup(page);
    await open(page, "?lat=0&lon=100&z=6");
    const live = page.getByText(/View centre/);
    await expect(live).toBeAttached();
    const b = await boxOf(live.first());
    expect(Math.min(b.width, b.height)).toBeLessThanOrEqual(1);
    await expect(page.getByTestId("coord-readout")).toBeVisible();
  });
});

test.describe("mars-p3: phone", () => {
  test.beforeEach(() => test.skip(!isMobile(), "mobile only"));

  test("mars-p3 AC-9: the legend is one line and the map starts at 320 px or higher", async ({
    page,
  }) => {
    await setup(page);
    await open(page);
    const items = page.getByRole("group", { name: "Legend" }).locator(":scope > *");
    await expect(items).toHaveCount(2);
    const [a, b] = [await boxOf(items.nth(0)), await boxOf(items.nth(1))];
    expect(Math.abs(a.y - b.y)).toBeLessThan(4);
    // one line of text each
    expect(Math.max(a.height, b.height)).toBeLessThan(30);
    const map = await boxOf(page.getByRole("group", MAP));
    const scrolled = await page.evaluate(() => window.scrollY);
    expect(map.y + scrolled).toBeLessThanOrEqual(320);
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
  });
});

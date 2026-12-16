import { expect, test, type Page, type Route } from "@playwright/test";
import { chooseLevel, parseManifest } from "../src/lib/basemap";
import {
  CREDIT_BODY,
  makeManifest,
  tileFileFor,
  type ManifestJson,
} from "../tests/fixtures/basemap/manifest";
import { farAwayManifest } from "../tests/fixtures/basemap/global";
import { horizontalOverflow, watchPage } from "./helpers";
import {
  detail,
  isMobile,
  json,
  mockApi,
  mockRoute,
  rectOf,
  serious,
  settleFrames,
  stopAt,
} from "./first-screen-mock";

// docs/proposals/route-map-basemap.md, AC-14..AC-17, AC-19, AC-20 in a real browser. Written from the
// specification. The whole API and /tiles/** are intercepted (page.route); tiles are the committed 512 x 512 WebP
// files of tests/fixtures/basemap. Named `basemap AC-N`.

const KEY = "solindex.map.basemap";
const CANVAS = '[data-testid="route-map-canvas"]';

/** A Curiosity route that lies on the tiles of the reference description (see tests/fixtures/basemap). */
const GALE = [
  stopAt(10, 1, 0, 137.291, -4.541),
  stopAt(20, 2, 4, 137.293, -4.543),
  stopAt(30, 3, 8, 137.295, -4.545),
  stopAt(40, 4, 12, 137.297, -4.547),
];

interface Tiles {
  /** Paths of every request that reached the network layer (the route handler), in order. */
  requests: string[];
  tiles: () => string[];
  manifests: () => number;
}

/**
 * Intercepts /tiles/**: the description (optionally held back until `gate` resolves) and the committed tiles.
 * Everything else under /tiles/ is 404, so a request outside the description shows up as a bad response.
 */
async function mockTiles(
  page: Page,
  opts: { manifest?: ManifestJson | null; gate?: Promise<void>; noGlobal?: boolean } = {},
): Promise<Tiles> {
  const requests: string[] = [];
  const manifest = opts.manifest === undefined ? makeManifest("curiosity") : opts.manifest;
  await page.route(
    (url) => url.pathname.startsWith("/tiles/"),
    async (route: Route) => {
      const path = new URL(route.request().url()).pathname;
      requests.push(path);
      // The global layer (stage 24) is asked for by every rover map; here it holds no tile near the route.
      if (path === "/tiles/mars.json") {
        if (opts.noGlobal) return route.fulfill({ status: 404, body: "Not found" });
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(farAwayManifest()),
        });
      }
      if (path === "/tiles/curiosity.json") {
        if (opts.gate) await opts.gate;
        if (!manifest) return route.fulfill({ status: 404, body: "Not found" });
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          headers: { "Cache-Control": "no-cache" },
          body: JSON.stringify(manifest),
        });
      }
      const file = tileFileFor(path);
      if (!file) return route.fulfill({ status: 404, body: "Not found" });
      return route.fulfill({
        status: 200,
        contentType: "image/webp",
        headers: { "Cache-Control": "public, max-age=31536000, immutable" },
        body: file,
      });
    },
  );
  return {
    requests,
    tiles: () => requests.filter((p) => p.endsWith(".webp")),
    manifests: () => requests.filter((p) => p === "/tiles/curiosity.json").length,
  };
}

async function setup(page: Page, opts: Parameters<typeof mockTiles>[1] = {}) {
  await mockApi(page);
  await mockRoute(page, "curiosity", GALE);
  return mockTiles(page, opts);
}

const layerImages = (page: Page) => page.locator(`${CANVAS} svg g.basemap image`);

async function openMap(page: Page, waitForTiles = true) {
  await page.goto("/rovers/curiosity/map");
  await expect(page.locator(CANVAS)).toBeVisible();
  await expect(page.getByRole("table")).toBeVisible();
  if (waitForTiles) await expect(layerImages(page).first()).toBeAttached();
  // (with the description held back the network is never idle)
  if (waitForTiles) await page.waitForLoadState("networkidle");
  await settleFrames(page);
}

const zoomIn = async (page: Page) => {
  await page.locator(".mp-tools").getByRole("button", { name: "Zoom in" }).click();
  await page.waitForLoadState("networkidle");
  await settleFrames(page);
};

test.describe("basemap AC-15 only our own /tiles/ is used", () => {
  test("basemap AC-15 the description and every tile come from the same origin under /tiles/; the first view needs at most 40 tiles", async ({
    page,
    baseURL,
  }) => {
    const watch = watchPage(page);
    const t = await setup(page);
    const foreign: string[] = [];
    page.on("request", (r) => {
      const u = new URL(r.url());
      if (u.protocol.startsWith("http") && u.origin !== new URL(baseURL!).origin) {
        foreign.push(r.url());
      }
    });
    await openMap(page);
    expect(t.manifests()).toBe(1);
    expect(t.tiles().length).toBeGreaterThan(0);
    expect(t.tiles().length).toBeLessThanOrEqual(40);
    for (const p of t.requests)
      expect(p).toMatch(
        /^\/tiles\/(curiosity\.json|mars\.json|v\d+\/curiosity\/\d+\/\d+\/\d+\.webp)$/,
      );
    expect(foreign, "no request to another host").toEqual([]);
    expect(watch.badResponses).toEqual([]);
    expect(watch.consoleErrors).toEqual([]);
  });
});

test.describe("basemap AC-16 requests while zooming", () => {
  test("basemap AC-16 three 'Zoom in' steps: at most 40 new tiles each, no level finer than chooseLevel; back to the whole route: nothing new", async ({
    page,
  }) => {
    const manifest = makeManifest("curiosity");
    const parsed = parseManifest(manifest, "curiosity")!;
    const t = await setup(page, { manifest });
    await openMap(page);
    const dpr = await page.evaluate(() => window.devicePixelRatio);

    for (let step = 1; step <= 3; step++) {
      const before = t.tiles().length;
      await zoomIn(page);
      const fresh = t.tiles().slice(before);
      expect(fresh.length, `step ${step}`).toBeLessThanOrEqual(40);
      // the scale of the view, read back from the size of any tile on the screen (height = 512 * dlat(z) * ppu)
      const shown = await layerImages(page).evaluateAll((els) =>
        els.map((e) => ({
          href: e.getAttribute("href") ?? "",
          h: Number(e.getAttribute("height")),
        })),
      );
      expect(shown.length, `step ${step}: at least one tile on screen`).toBeGreaterThan(0);
      const any = shown[0]!;
      const zShown = Number(any.href.match(/\/(\d+)\/\d+\/\d+\.webp$/)![1]);
      const dlatShown = manifest.levels.find((l) => l.z === zShown)!.dlat;
      const ppu = (any.h - 0.5) / (512 * dlatShown);
      const z = chooseLevel(parsed, ppu, dpr);
      const chosen = typeof z === "number" ? z : (z as { z: number }).z;
      expect(chosen, `step ${step}: ppu read back is sane`).toBeGreaterThanOrEqual(0);
      for (const p of fresh) {
        const zr = Number(p.match(/\/(\d+)\/\d+\/\d+\.webp$/)![1]);
        expect(zr, `${p} at step ${step}`).toBeLessThanOrEqual(chosen);
      }
    }
    const all = t.tiles().length;
    await page.locator(".mp-tools").getByRole("button", { name: "Whole route" }).click();
    await page.waitForLoadState("networkidle");
    await settleFrames(page);
    expect(t.tiles().length, "returning to the first view asks for nothing new").toBe(all);
  });
});

test.describe("basemap AC-17 the route does not wait for the description", () => {
  test("basemap AC-17 route, stops and the stop table are there before the description arrives; tiles then appear without a view change", async ({
    page,
  }) => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const t = await setup(page, { gate, noGlobal: true });
    await openMap(page, false);
    await expect.poll(() => t.manifests()).toBe(1); // asked for, still held back
    const svg = page.locator(`${CANVAS} svg`).first();
    await expect(svg.locator("path.route-base")).toHaveCount(1);
    await expect(svg.locator("path.stops-base")).toHaveCount(1);
    await expect(page.getByRole("table").getByRole("row")).toHaveCount(1 + GALE.length);
    await expect(layerImages(page)).toHaveCount(0);
    await expect(page.getByTestId("basemap-credit")).toHaveCount(0);
    const d0 = await svg.locator("path.route-base").getAttribute("d");

    release();
    await expect(layerImages(page).first()).toBeAttached();
    await expect(page.getByTestId("basemap-credit")).toBeVisible();
    expect(await svg.locator("path.route-base").getAttribute("d"), "same view").toBe(d0);
  });
});

test.describe("basemap AC-12/AC-14 no description, and the credit", () => {
  test("basemap AC-12 a 404 description: a plain map, no checkbox, no credit, no console errors from the page", async ({
    page,
  }) => {
    await setup(page, { manifest: null, noGlobal: true });
    await openMap(page, false);
    await expect(page.locator(`${CANVAS} svg path.route-base`)).toHaveCount(1);
    await expect(page.getByRole("checkbox", { name: /basemap/i })).toHaveCount(0);
    await expect(page.getByTestId("basemap-credit")).toHaveCount(0);
    await expect(layerImages(page)).toHaveCount(0);
  });

  test("basemap AC-14 the credit is visible as plain text under the map, clear of the buttons, scale bar and legend; gone when the basemap is off", async ({
    page,
  }) => {
    await setup(page);
    await openMap(page);
    const credit = page.getByTestId("basemap-credit");
    await expect(credit).toBeVisible();
    await expect(credit).toContainText("HiRISE");
    expect((await credit.textContent()) ?? "").toContain(CREDIT_BODY);
    const c = await rectOf(credit);
    const canvas = await rectOf(page.locator(CANVAS));
    // basemap-polish AC-1: under the map area, not on it
    expect(c.top).toBeGreaterThanOrEqual(canvas.bottom - 0.5);
    const others = page.locator(
      `${CANVAS} button, .mp-legend, ${CANVAS} svg .scale-text, ${CANVAS} svg .scale-bar`,
    );
    const n = await others.count();
    for (let i = 0; i < n; i++) {
      const el = others.nth(i);
      if (!(await el.isVisible())) continue;
      const r = await rectOf(el);
      if (r.height === 0) continue;
      const overlaps = r.left < c.right && r.right > c.left && r.top < c.bottom && r.bottom > c.top;
      expect(
        overlaps,
        `credit overlaps element #${i} (${(await el.textContent())?.trim() ?? ""})`,
      ).toBe(false);
    }
    await page.getByRole("checkbox", { name: /basemap/i }).uncheck();
    await expect(credit).toHaveCount(0);
    await expect(layerImages(page)).toHaveCount(0);
  });
});

test.describe("basemap AC-18 keyboard", () => {
  test("basemap AC-18 Tab reaches the 'Basemap' checkbox, Space turns the layer off and on, the choice is stored", async ({
    page,
  }) => {
    await setup(page);
    await openMap(page);
    let found = false;
    for (let i = 0; i < 80 && !found; i++) {
      await page.keyboard.press("Tab");
      found = await page.evaluate(() => {
        const a = document.activeElement as HTMLInputElement | null;
        return a?.type === "checkbox" && /basemap/i.test(a.labels?.[0]?.textContent ?? "");
      });
    }
    expect(found, "the checkbox is in the Tab order").toBe(true);
    const box = page.getByRole("checkbox", { name: /basemap/i });
    await expect(box).toBeFocused();
    await expect(box).toBeChecked();
    await page.keyboard.press("Space");
    await expect(box).not.toBeChecked();
    await expect(layerImages(page)).toHaveCount(0);
    expect(await page.evaluate((k) => localStorage.getItem(k), KEY)).toBe("off");
    await page.keyboard.press("Space");
    await expect(layerImages(page).first()).toBeAttached();
    await expect(page.locator(`${CANVAS} svg g.basemap`)).toHaveAttribute("aria-hidden", "true");
    await expect(page.locator(`${CANVAS} svg[role=img]`)).toHaveAttribute(
      "aria-label",
      /on orbital imagery/i,
    );
  });
});

const luminance = (rgb: string): number => {
  const [r, g, b] = (rgb.match(/[\d.]+/g) ?? ["0", "0", "0"]).slice(0, 3).map(Number) as [
    number,
    number,
    number,
  ];
  const f = (v: number) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
};

for (const scheme of ["light", "dark"] as const) {
  for (const width of [360, 1280] as const) {
    test.describe(`basemap AC-19 ${scheme} ${width} px`, () => {
      test.use({ colorScheme: scheme, viewport: { width, height: width === 360 ? 800 : 800 } });

      test(`basemap AC-19 ${scheme} ${width} px: route halo, grid labels and selected stop are readable; no overflow; no serious axe violations`, async ({
        page,
      }, testInfo) => {
        test.skip(width === 360 ? !isMobile() : isMobile(), "one project per width");
        await setup(page);
        await openMap(page);
        const svg = page.locator(`${CANVAS} svg`).first();
        // the halo under the route and the dots (its two polarities: basemap-polish AC-6 below)
        await expect(svg.locator("path.route-halo").first()).toBeAttached();
        // grid labels keep an outline on top of the imagery
        const labels = svg.locator("text.g-label");
        expect(await labels.count()).toBeGreaterThan(0);
        expect(await labels.first().evaluate((e) => getComputedStyle(e).paintOrder)).toMatch(
          /stroke/,
        );
        // a selected stop is drawn over the imagery as well
        await page.getByRole("button", { name: /^Select stop: sol 30/ }).click();
        await settleFrames(page);
        await expect(page.getByRole("region", { name: "Selected stop" })).toBeVisible();
        // the imagery is dimmed in the dark theme by at most 15%
        const opacity = await svg
          .locator("g.basemap")
          .evaluate((e) => Number(getComputedStyle(e).opacity));
        expect(opacity).toBeGreaterThanOrEqual(0.85);
        expect(opacity).toBeLessThanOrEqual(1);
        const o = await horizontalOverflow(page);
        expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
        expect(await serious(page)).toEqual([]);
        const shot = await page.screenshot({ fullPage: true });
        await testInfo.attach(`basemap-${width}-${scheme}`, {
          body: shot,
          contentType: "image/png",
        });
        await page.screenshot({
          path: `test-results/basemap-${width}-${scheme}.png`,
          fullPage: true,
        });
      });
    });
  }
}

test.describe("basemap AC-20 the mini-map of a photo card", () => {
  test("basemap AC-20 a photo with a position: the Location block draws its mini-map and makes no /tiles/ request", async ({
    page,
  }) => {
    const t = await setup(page);
    await page.route("**/api/v2/photos/101", async (route) => {
      return json(route, {
        ...detail(101),
        rover: "curiosity",
        location: {
          sol: 344,
          site: 5,
          drive: 8,
          lat: -4.543,
          lon: 137.293,
          elev_geoid: -4000,
          exact: true,
        },
      });
    });
    await page.goto("/photos/101");
    const mini = page.getByRole("img", { name: /route with the position of this photo marked/ });
    // the mini-map loads its route only when its block comes near the viewport
    await page.locator("#loc-h").scrollIntoViewIfNeeded();
    await expect(mini).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(t.requests, "no request to /tiles/").toEqual([]);
  });
});

test.describe("basemap edge cases", () => {
  test("basemap: a stored 'off' keeps the layer off from the start and no tile is requested", async ({
    page,
  }) => {
    await page.addInitScript((k) => localStorage.setItem(k, "off"), KEY);
    const t = await setup(page);
    await openMap(page, false);
    await expect(page.getByRole("checkbox", { name: /basemap/i })).not.toBeChecked();
    await expect(layerImages(page)).toHaveCount(0);
    expect(t.tiles(), "no tile is requested while the layer is off").toEqual([]);
  });
});

// ---------------------------------------------------------------------------------------------------------------
// docs/proposals/route-map-basemap-polish.md, AC-2, AC-3, AC-6, AC-7 (computed styles), AC-8. Written from the
// specification. Viewports come from the projects of playwright.config.ts (`mobile` 375 px, `desktop` 1280 px).

type Rover = "curiosity" | "perseverance";

const ROUTES: Record<Rover, ReturnType<typeof stopAt>[]> = {
  curiosity: GALE,
  perseverance: [
    stopAt(10, 1, 0, 77.231, 18.5985),
    stopAt(20, 2, 4, 77.233, 18.5965),
    stopAt(30, 3, 8, 77.235, 18.5955),
    stopAt(40, 4, 12, 77.237, 18.5945),
  ],
};

/** The API, the route of `rover` and its basemap (the committed tiles) are intercepted. */
async function setupRover(page: Page, rover: Rover) {
  await mockApi(page);
  await mockRoute(page, rover, ROUTES[rover]);
  const manifest = makeManifest(rover);
  await page.route(
    (url) => url.pathname.startsWith("/tiles/"),
    async (route: Route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === `/tiles/${rover}.json`) {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(manifest),
        });
      }
      const file = tileFileFor(path, rover);
      if (!file) return route.fulfill({ status: 404, body: "Not found" });
      return route.fulfill({ status: 200, contentType: "image/webp", body: file });
    },
  );
}

async function openRover(page: Page, rover: Rover, query = "", basemap = true) {
  await page.goto(`/rovers/${rover}/map${query}`);
  await expect(page.locator(CANVAS)).toBeVisible();
  await expect(page.getByRole("table")).toBeVisible();
  if (basemap) await expect(layerImages(page).first()).toBeAttached();
  await page.waitForLoadState("networkidle");
  await settleFrames(page);
}

async function showView(page: Page, view: "Whole route" | "Latest stop") {
  await page.locator(".mp-tools").getByRole("button", { name: view }).click();
  await settleFrames(page);
}

interface Box {
  left: number;
  right: number;
  top: number;
  bottom: number;
}
const hit = (a: Box, b: Box) =>
  a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;

/** Rectangles of the visible, non-empty elements matched by `sel`, with a short description for messages. */
async function boxes(page: Page, sel: string): Promise<{ box: Box; text: string }[]> {
  return page.locator(sel).evaluateAll((els) =>
    els
      .map((e) => {
        const r = e.getBoundingClientRect();
        return {
          box: { left: r.left, right: r.right, top: r.top, bottom: r.bottom },
          text: (e.textContent ?? "").trim(),
          empty: r.width === 0 && r.height === 0,
        };
      })
      .filter((x) => !x.empty),
  );
}

/** Screen point of the i-th round stop dot drawn in `path.stops-base` (the stops outside any sol range). */
async function stopPoint(page: Page, i: number) {
  const svg = page.locator(`${CANVAS} svg`).first();
  const d = (await svg.locator("path.stops-base").getAttribute("d")) ?? "";
  const pts = [...d.matchAll(/M(-?[\d.]+) (-?[\d.]+)h0/g)];
  const m = pts[i];
  if (!m) throw new Error(`no stop dot #${i} in "${d}"`);
  const k = await svg.evaluate((e) => {
    const r = e.getBoundingClientRect();
    const vb = (e as unknown as SVGSVGElement).viewBox.baseVal;
    return { left: r.left, top: r.top, sx: r.width / vb.width, sy: r.height / vb.height };
  });
  return { x: k.left + Number(m[1]) * k.sx, y: k.top + Number(m[2]) * k.sy };
}

const ROVERS: Rover[] = ["curiosity", "perseverance"];
const VIEWS = ["Whole route", "Latest stop"] as const;

test.describe("basemap-polish AC-2 the credit is whole and fits the page", () => {
  for (const rover of ROVERS) {
    test(`basemap-polish AC-2 ${rover}: the full credit, no ellipsis, nothing cut off, no horizontal scroll`, async ({
      page,
    }) => {
      await setupRover(page, rover);
      await openRover(page, rover);
      const credit = page.getByTestId("basemap-credit");
      await expect(credit).toBeVisible();
      expect(((await credit.textContent()) ?? "").trim()).toContain(CREDIT_BODY);
      const m = await credit.evaluate((e) => {
        const cs = getComputedStyle(e);
        const r = e.getBoundingClientRect();
        return {
          ellipsis: cs.textOverflow === "ellipsis",
          scrollWidth: e.scrollWidth,
          clientWidth: e.clientWidth,
          scrollHeight: e.scrollHeight,
          clientHeight: e.clientHeight,
          left: r.left,
          right: r.right,
          innerWidth: window.innerWidth,
        };
      });
      expect(m.ellipsis, "no text-overflow: ellipsis").toBe(false);
      expect(m.scrollWidth).toBeLessThanOrEqual(m.clientWidth);
      expect(m.scrollHeight).toBeLessThanOrEqual(m.clientHeight + 1);
      expect(m.left).toBeGreaterThanOrEqual(0);
      expect(m.right).toBeLessThanOrEqual(m.innerWidth + 0.5);
      const o = await horizontalOverflow(page);
      expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
    });
  }
});

test.describe("basemap-polish AC-3 the credit covers no label and no latest stop", () => {
  for (const rover of ROVERS) {
    for (const view of VIEWS) {
      test(`basemap-polish AC-3 ${rover}, ${view}`, async ({ page }) => {
        await setupRover(page, rover);
        await openRover(page, rover);
        await showView(page, view);
        const credit = (await boxes(page, '[data-testid="basemap-credit"]'))[0]!;
        expect(credit, "the credit is on the page").toBeTruthy();
        const others = await boxes(
          page,
          `${CANVAS} svg text.g-label, ${CANVAS} svg .latest-mark, ${CANVAS} svg text.latest-label`,
        );
        expect(others.length, "there is something to compare with").toBeGreaterThan(0);
        for (const o of others) {
          expect(hit(credit.box, o.box), `credit overlaps "${o.text}"`).toBe(false);
        }
      });
    }
  }
});

/** An element's computed stroke and width, for the first element that matches `sel`. */
const strokeOf = (page: Page, sel: string) =>
  page
    .locator(`${CANVAS} svg ${sel}`)
    .first()
    .evaluate((e) => {
      const cs = getComputedStyle(e);
      return { stroke: cs.stroke, width: parseFloat(cs.strokeWidth) };
    });

/** [halo class, class of the line it lies under] */
const HALOS: [string, string][] = [
  ["route-halo", "route-base"],
  ["route-halo-dots", "stops-base"],
  ["route-halo-hi", "route-hi"],
  ["route-halo-hi-dots", "stops-hi"],
  ["sel-ring-halo", "sel-ring"],
];

for (const scheme of ["light", "dark"] as const) {
  test.describe(`basemap-polish AC-6 ${scheme} theme`, () => {
    test.use({ colorScheme: scheme });

    test(`basemap-polish AC-6 ${scheme}: every edge has a light and a dark part and is wide enough; without the basemap the lines are as before`, async ({
      page,
    }) => {
      await setupRover(page, "curiosity");
      // a range of sols and a selected stop, so that the five kinds of lines are all drawn
      await openRover(page, "curiosity", "?from_sol=20&to_sol=30&sol=30&site=3&drive=8");
      // hover a stop outside the range (sol 10) so that the hover ring is drawn too
      const hp = await stopPoint(page, 0);
      await page.mouse.move(hp.x, hp.y);
      await expect(page.locator(`${CANVAS} svg .hover-ring`)).toHaveCount(1);
      const ALL_HALOS: [string, string][] = [...HALOS, ["hover-ring-halo", "hover-ring"]];
      for (const [halo, line] of ALL_HALOS) {
        const light = await strokeOf(page, `.${halo}.halo-light`);
        const dark = await strokeOf(page, `.${halo}.halo-dark`);
        expect(
          luminance(light.stroke) - luminance(dark.stroke),
          `${halo}: light ${light.stroke} against dark ${dark.stroke}`,
        ).toBeGreaterThan(0.3);
        const own = await strokeOf(page, `.${line}`);
        expect(
          Math.max(light.width, dark.width),
          `${halo} is at least 3 px wider than ${line} (${own.width})`,
        ).toBeGreaterThanOrEqual(own.width + 3 - 0.01);
      }
      // the halos come before (under) their lines in the drawing order
      for (const [halo, line] of ALL_HALOS) {
        const under = await page.evaluate(
          ([h, l]) => {
            const svg = document.querySelector('[data-testid="route-map-canvas"] svg')!;
            const hs = [...svg.querySelectorAll(`.${h}`)];
            const ln = svg.querySelector(`.${l}`)!;
            return hs.every(
              (x) => x.compareDocumentPosition(ln) & Node.DOCUMENT_POSITION_FOLLOWING,
            );
          },
          [halo, line],
        );
        expect(under, `${halo} is drawn under ${line}`).toBe(true);
      }

      const withMap = {
        route: await strokeOf(page, ".route-base"),
        hi: await strokeOf(page, ".route-hi"),
        dots: await strokeOf(page, ".stops-hi"),
      };
      await page.getByRole("checkbox", { name: /basemap/i }).uncheck();
      await settleFrames(page);
      await expect(
        page.locator(`${CANVAS} svg [class*="halo-"], ${CANVAS} svg .route-halo`),
      ).toHaveCount(0);
      // the lines themselves do not change; the old plain-map look has no halos at all
      expect(await strokeOf(page, ".route-base")).toEqual(withMap.route);
      expect(await strokeOf(page, ".route-hi")).toEqual(withMap.hi);
      expect(await strokeOf(page, ".stops-hi")).toEqual(withMap.dots);
    });

    test(`basemap-polish AC-7 ${scheme}: the north arrow and N have an outline of --map-bg painted under the fill; none without the basemap`, async ({
      page,
    }) => {
      await setupRover(page, "curiosity");
      await openRover(page, "curiosity");
      const read = () =>
        page.evaluate(() => {
          const svg = document.querySelector('[data-testid="route-map-canvas"] svg')!;
          const probe = document.createElement("i");
          probe.style.color = "var(--map-bg)";
          svg.parentElement!.appendChild(probe);
          const bg = getComputedStyle(probe).color;
          probe.remove();
          const n = svg.querySelector("text.north")!;
          const arrow = n.parentElement!.querySelector("path")!;
          const f = (e: Element) => {
            const cs = getComputedStyle(e);
            return { stroke: cs.stroke, order: cs.paintOrder, width: parseFloat(cs.strokeWidth) };
          };
          return { bg, n: f(n), arrow: f(arrow) };
        });
      const on = await read();
      for (const part of [on.n, on.arrow]) {
        expect(part.stroke).toBe(on.bg);
        expect(part.order).toMatch(/^stroke/);
        expect(part.width).toBeGreaterThan(0);
      }
      await page.getByRole("checkbox", { name: /basemap/i }).uncheck();
      await settleFrames(page);
      const off = await read();
      for (const part of [off.n, off.arrow]) {
        expect(part.stroke, "as before: no outline").toBe("none");
        expect(part.order).toBe("normal");
      }
    });
  });
}

test.describe("basemap-polish AC-8 the scale never lies on grid labels", () => {
  for (const rover of ROVERS) {
    for (const view of VIEWS) {
      for (const basemap of [true, false]) {
        test(`basemap-polish AC-8 ${rover}, ${view}, basemap ${basemap ? "on" : "off"}`, async ({
          page,
        }) => {
          await setupRover(page, rover);
          if (!basemap) await page.addInitScript((k) => localStorage.setItem(k, "off"), KEY);
          await openRover(page, rover, "", basemap);
          await showView(page, view);
          const scale = await boxes(page, `${CANVAS} svg .scale-text, ${CANVAS} svg .scale-line`);
          expect(scale.length, "scale text and bar are drawn").toBeGreaterThanOrEqual(2);
          const north = await boxes(page, `${CANVAS} svg text.north, ${CANVAS} svg .north-arrow`);
          const labels = await boxes(page, `${CANVAS} svg text.g-label`);
          for (const l of labels) {
            for (const s of scale) {
              expect(hit(s.box, l.box), `scale "${s.text}" overlaps grid label "${l.text}"`).toBe(
                false,
              );
            }
            for (const n of north) {
              expect(hit(n.box, l.box), `north arrow overlaps grid label "${l.text}"`).toBe(false);
            }
          }
        });
      }
    }
  }
});

test.describe("basemap-polish AC-9 wheel zoom needs an active map", () => {
  const routeD = (page: Page) => page.locator(`${CANVAS} svg path.route-base`).getAttribute("d");
  const scrollY = (page: Page) => page.evaluate(() => window.scrollY);
  /** The pointer goes to an empty spot of the map, then the wheel turns there. */
  async function overMap(page: Page) {
    const r = await rectOf(page.locator(CANVAS));
    const x = (r.left + r.right) / 2;
    const y = Math.min((r.top + r.bottom) / 2, 600);
    await page.mouse.move(x, y);
    return { x, y };
  }

  test.beforeEach(async ({ page }) => {
    await setupRover(page, "curiosity");
    await openRover(page, "curiosity");
    // the page must be able to scroll for "the wheel scrolls the page" to be observable
    await page.addStyleTag({ content: "main { padding-bottom: 2000px !important; }" });
    await page.locator(CANVAS).scrollIntoViewIfNeeded();
    await settleFrames(page);
  });

  test("basemap-polish AC-9 inactive: the plain wheel scrolls the page and does not change the scale", async ({
    page,
  }) => {
    test.skip(isMobile(), "no wheel on a phone");
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "false");
    await overMap(page);
    const d0 = await routeD(page);
    const y0 = await scrollY(page);
    await page.mouse.wheel(0, 300);
    await expect.poll(() => scrollY(page)).toBeGreaterThan(y0);
    expect(await routeD(page)).toBe(d0);
  });

  test("basemap-polish AC-9 after a click the plain wheel zooms around the cursor, up is closer, the page stays", async ({
    page,
  }) => {
    test.skip(isMobile(), "no wheel on a phone");
    const { x, y } = await overMap(page);
    await page.mouse.click(x + 1, y + 1);
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "true");
    const w0 = Number(await layerImages(page).first().getAttribute("width"));
    const d0 = await routeD(page);
    const y0 = await scrollY(page);
    await page.mouse.wheel(0, -300);
    await expect.poll(() => routeD(page)).not.toBe(d0);
    await settleFrames(page);
    expect(Number(await layerImages(page).first().getAttribute("width"))).toBeGreaterThan(w0);
    expect(await scrollY(page), "the page did not scroll").toBe(y0);
    // click outside: inactive again, the wheel scrolls the page
    await page.getByRole("heading", { level: 1 }).click();
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "false");
    await page.mouse.move(x, y);
    const d1 = await routeD(page);
    const y1 = await scrollY(page);
    await page.mouse.wheel(0, 300);
    await expect.poll(() => scrollY(page)).toBeGreaterThan(y1);
    expect(await routeD(page)).toBe(d1);
  });

  test("basemap-polish AC-9 Tab reaches the map and activates it, Tab away deactivates it", async ({
    page,
  }) => {
    const onCanvas = () =>
      page.evaluate((sel) => document.activeElement === document.querySelector(sel), CANVAS);
    let found = false;
    for (let i = 0; i < 80 && !found; i++) {
      await page.keyboard.press("Tab");
      found = await onCanvas();
    }
    expect(found, "the map is in the Tab order").toBe(true);
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "true");
    let left = false;
    for (let i = 0; i < 40 && !left; i++) {
      await page.keyboard.press("Tab");
      left = await page.evaluate(
        (sel) => !document.querySelector(sel)!.contains(document.activeElement),
        CANVAS,
      );
    }
    expect(left, "focus moved out of the map").toBe(true);
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "false");
  });

  test("basemap-polish AC-9 Ctrl + wheel zooms even when the map is inactive", async ({ page }) => {
    test.skip(isMobile(), "no wheel on a phone");
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "false");
    await overMap(page);
    const d0 = await routeD(page);
    await page.keyboard.down("Control");
    await page.mouse.wheel(0, -300);
    await page.keyboard.up("Control");
    await expect.poll(() => routeD(page)).not.toBe(d0);
  });

  test("basemap-polish AC-9 a mouse click on a stop on the map selects it and activates the map", async ({
    page,
  }) => {
    test.skip(isMobile(), "mouse only");
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "false");
    const p = await stopPoint(page, 1);
    await page.mouse.click(p.x, p.y);
    await expect(page.getByRole("region", { name: "Selected stop" })).toBeVisible();
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "true");
  });

  test("basemap-polish AC-9 a tap on the map activates it (phone)", async ({ page }) => {
    test.skip(!isMobile(), "touch only");
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "false");
    const p = await stopPoint(page, 1);
    await page.touchscreen.tap(p.x, p.y);
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "true");
  });

  test("basemap-polish AC-9 a drag that starts on the map and ends outside keeps it active and the selection unchanged", async ({
    page,
  }) => {
    test.skip(isMobile(), "mouse only");
    await page.getByRole("button", { name: /^Select stop: sol 20/ }).click();
    const panel = page.getByRole("region", { name: "Selected stop" });
    await expect(panel).toBeVisible();
    const before = await panel.textContent();
    await page.locator(CANVAS).scrollIntoViewIfNeeded();
    const r = await rectOf(page.locator(CANVAS));
    const win = await page.evaluate(() => window.innerHeight);
    const outsideY = r.bottom + 20 < win ? r.bottom + 20 : Math.max(r.top - 20, 1);
    await page.mouse.move(r.left + 8, r.bottom - 8 > 0 ? Math.min(r.bottom - 8, win - 2) : 5);
    await page.mouse.down();
    await page.mouse.move(r.left + 60, Math.min(r.bottom - 40, win - 2), { steps: 4 });
    await page.mouse.move(r.left + 60, outsideY, { steps: 4 });
    await page.mouse.up();
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "true");
    expect(await panel.textContent()).toBe(before);
  });

  test("basemap-polish AC-9 'Show on map' by mouse leaves the map inactive: the plain wheel scrolls the page", async ({
    page,
  }) => {
    test.skip(isMobile(), "no wheel on a phone");
    await page.locator("section.latest-pos").getByRole("button", { name: "Show on map" }).click();
    await expect(page.getByRole("region", { name: "Selected stop" })).toBeVisible();
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "false");
    await overMap(page);
    const d0 = await routeD(page);
    const y0 = await scrollY(page);
    await page.mouse.wheel(0, 300);
    await expect.poll(() => scrollY(page)).toBeGreaterThan(y0);
    expect(await routeD(page)).toBe(d0);
  });

  test("basemap-polish AC-9 a wheel with deltaY 0 changes nothing; ten tiny wheel events zoom moderately", async ({
    page,
  }) => {
    test.skip(isMobile(), "no wheel on a phone");
    const { x, y } = await overMap(page);
    await page.mouse.click(x + 1, y + 1);
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "true");
    const width = async () => Number(await layerImages(page).first().getAttribute("width"));
    const fire = (deltaY: number, n: number) =>
      page.evaluate(
        ([sel, dy, count, cx, cy]) => {
          const el = document.querySelector(sel as string)!;
          let prevented = 0;
          for (let i = 0; i < (count as number); i++) {
            const e = new WheelEvent("wheel", {
              deltaY: dy as number,
              clientX: cx as number,
              clientY: cy as number,
              bubbles: true,
              cancelable: true,
            });
            el.dispatchEvent(e);
            if (e.defaultPrevented) prevented++;
          }
          return prevented;
        },
        [CANVAS, deltaY, n, x, y],
      );
    const w0 = await width();
    const d0 = await routeD(page);
    expect(await fire(0, 1), "deltaY 0 is not prevented").toBe(0);
    await settleFrames(page);
    expect(await width()).toBe(w0);
    expect(await routeD(page)).toBe(d0);
    await fire(-4, 10);
    await settleFrames(page);
    const ratio = (await width()) / w0;
    expect(ratio).toBeGreaterThan(1);
    expect(ratio, "far less than ten full 1.25 steps").toBeLessThan(1.3);
  });

  test("basemap-polish AC-9 the point under the cursor stays under the cursor while zooming", async ({
    page,
  }) => {
    test.skip(isMobile(), "no wheel on a phone");
    const { x, y } = await overMap(page);
    await page.mouse.click(x + 1, y + 1);
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "true");
    const frac = () =>
      layerImages(page)
        .first()
        .evaluate(
          (e, [cx, cy]) => {
            const r = e.getBoundingClientRect();
            return { fx: (cx! - r.left) / r.width, fy: (cy! - r.top) / r.height, w: r.width };
          },
          [x, y],
        );
    const a = await frac();
    await page.mouse.wheel(0, -300);
    await expect.poll(async () => (await frac()).w).toBeGreaterThan(a.w * 1.1);
    await settleFrames(page);
    const b = await frac();
    expect(Math.abs(b.fx - a.fx)).toBeLessThan(0.01);
    expect(Math.abs(b.fy - a.fy)).toBeLessThan(0.01);
  });

  test("basemap-polish AC-9 the footer hint tells to click the map and scroll", async ({
    page,
  }) => {
    await expect(page.getByText(/click the map/i)).toContainText(/scroll to zoom/i);
  });
});

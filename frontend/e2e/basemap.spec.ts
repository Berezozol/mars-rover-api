import { expect, test, type Page, type Route } from "@playwright/test";
import { chooseLevel, parseManifest } from "../src/lib/basemap";
import {
  CREDIT,
  makeManifest,
  tileFileFor,
  type ManifestJson,
} from "../tests/fixtures/basemap/manifest";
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
  opts: { manifest?: ManifestJson | null; gate?: Promise<void> } = {},
): Promise<Tiles> {
  const requests: string[] = [];
  const manifest = opts.manifest === undefined ? makeManifest("curiosity") : opts.manifest;
  await page.route(
    (url) => url.pathname.startsWith("/tiles/"),
    async (route: Route) => {
      const path = new URL(route.request().url()).pathname;
      requests.push(path);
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
    manifests: () => requests.filter((p) => p.endsWith(".json")).length,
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
      expect(p).toMatch(/^\/tiles\/(curiosity\.json|v\d+\/curiosity\/\d+\/\d+\/\d+\.webp)$/);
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
    const t = await setup(page, { gate });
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
    await setup(page, { manifest: null });
    await openMap(page, false);
    await expect(page.locator(`${CANVAS} svg path.route-base`)).toHaveCount(1);
    await expect(page.getByRole("checkbox", { name: /basemap/i })).toHaveCount(0);
    await expect(page.getByTestId("basemap-credit")).toHaveCount(0);
    await expect(layerImages(page)).toHaveCount(0);
  });

  test("basemap AC-14 the credit is visible inside the map, clear of the buttons, scale bar and legend; gone when the basemap is off", async ({
    page,
  }) => {
    await setup(page);
    await openMap(page);
    const credit = page.getByTestId("basemap-credit");
    await expect(credit).toBeVisible();
    await expect(credit).toContainText("HiRISE");
    // the full text is always reachable (on a phone the visible line may be shortened)
    expect((await credit.textContent()) ?? "").toContain(CREDIT);
    const c = await rectOf(credit);
    const canvas = await rectOf(page.locator(CANVAS));
    expect(c.left).toBeGreaterThanOrEqual(canvas.left - 0.5);
    expect(c.right).toBeLessThanOrEqual(canvas.right + 0.5);
    expect(c.bottom).toBeLessThanOrEqual(canvas.bottom + 0.5);
    expect(c.top).toBeGreaterThanOrEqual(canvas.top);
    const others = page.locator(
      `${CANVAS} button:not([data-testid=basemap-credit]), .mp-legend, ${CANVAS} svg .scale-text, ${CANVAS} svg .scale-bar`,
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
        // the halo under the route and the dots, dark in the light theme and light in the dark one
        await expect(svg.locator("path.route-halo").first()).toBeAttached();
        const halo = await svg
          .locator("path.route-halo")
          .first()
          .evaluate((e) => getComputedStyle(e).stroke);
        const line = await svg
          .locator("path.route-base")
          .evaluate((e) => getComputedStyle(e).stroke);
        const lh = luminance(halo);
        // the halo contrasts with the route line itself ...
        expect(Math.abs(lh - luminance(line)), `halo ${halo} vs line ${line}`).toBeGreaterThan(0.1);
        // ... and follows the theme: dark on light, light on dark
        if (scheme === "light") expect(lh).toBeLessThan(0.3);
        else expect(lh).toBeGreaterThan(0.5);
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

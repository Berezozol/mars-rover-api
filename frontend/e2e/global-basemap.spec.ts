import { expect, test, type Page, type Route } from "@playwright/test";
import { CREDIT_BODY, makeManifest, tileFileFor } from "../tests/fixtures/basemap/manifest";
import {
  CTX_CREDIT,
  THEMIS_CREDIT,
  globalTileExists,
  globalTileFile,
  makeGlobalManifest,
  type GlobalManifestJson,
} from "../tests/fixtures/basemap/global";
import { horizontalOverflow } from "./helpers";
import { mockApi, mockRoute, rectOf, serious, settleFrames, stopAt } from "./first-screen-mock";

// docs/proposals/global-basemap-a.md, AC-20..AC-25 in a real browser. Written from the specification. The whole API and
// /tiles/** are intercepted: the description of the rover (the committed tiles of tests/fixtures/basemap) and the
// description `mars.json` of the small test set (2 levels, a 3 x 3 block of tiles round each site, one committed
// single-colour WebP serves all of them). Named `global-basemap AC-N`. Viewports come from the projects of
// playwright.config.ts (`mobile` 375 px, `desktop` 1280 px). Owner decision: no "whole Mars" screen.

const KEY = "solindex.map.basemap";
const CANVAS = '[data-testid="route-map-canvas"]';
const NEAR = "[data-testid=near-mode]";

type Rover = "curiosity" | "perseverance";
const ROVERS: Rover[] = ["curiosity", "perseverance"];

const ROUTES: Record<Rover, ReturnType<typeof stopAt>[]> = {
  curiosity: [
    stopAt(10, 1, 0, 137.291, -4.541),
    stopAt(20, 2, 4, 137.293, -4.543),
    stopAt(30, 3, 8, 137.295, -4.545),
    stopAt(40, 4, 12, 137.297, -4.547),
  ],
  perseverance: [
    stopAt(10, 1, 0, 77.231, 18.5985),
    stopAt(20, 2, 4, 77.233, 18.5965),
    stopAt(30, 3, 8, 77.235, 18.5955),
    stopAt(40, 4, 12, 77.237, 18.5945),
  ],
};

type MarsAnswer = GlobalManifestJson | "404" | "broken" | "format1";

interface Net {
  /** Every /tiles/ path that reached the network layer, in order. */
  requests: string[];
  mars: () => string[];
  rover: () => string[];
  /** Tile requests that no file of the test set answers (a request for a tile that does not exist). */
  missing: string[];
  errors: string[];
}

async function setup(
  page: Page,
  rover: Rover,
  mars: MarsAnswer = makeGlobalManifest(),
): Promise<Net> {
  await mockApi(page);
  await mockRoute(page, rover, ROUTES[rover]);
  const net: Net = {
    requests: [],
    mars: () => net.requests.filter((p) => p.includes("/mars/") && p.endsWith(".webp")),
    rover: () => net.requests.filter((p) => p.includes(`/${rover}/`) && p.endsWith(".webp")),
    missing: [],
    errors: [],
  };
  page.on("pageerror", (e) => net.errors.push(e.message));
  const marsJson = typeof mars === "object" ? mars : null;
  await page.route(
    (url) => url.pathname.startsWith("/tiles/"),
    async (route: Route) => {
      const path = new URL(route.request().url()).pathname;
      net.requests.push(path);
      if (path === `/tiles/${rover}.json`) {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(makeManifest(rover)),
        });
      }
      if (path === "/tiles/mars.json") {
        if (mars === "404") return route.fulfill({ status: 404, body: "Not found" });
        if (mars === "broken") {
          return route.fulfill({ status: 200, contentType: "application/json", body: "{not json" });
        }
        const body = mars === "format1" ? { ...makeGlobalManifest(), format: 1 } : marsJson;
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          headers: { "Cache-Control": "no-cache" },
          body: JSON.stringify(body),
        });
      }
      if (path.includes("/mars/")) {
        if (!marsJson || !globalTileExists(path, marsJson)) {
          net.missing.push(path);
          return route.fulfill({ status: 404, body: "Not found" });
        }
        return route.fulfill({
          status: 200,
          contentType: "image/webp",
          headers: { "Cache-Control": "public, max-age=31536000, immutable" },
          body: globalTileFile(),
        });
      }
      const file = tileFileFor(path, rover);
      if (!file) {
        net.missing.push(path);
        return route.fulfill({ status: 404, body: "Not found" });
      }
      return route.fulfill({
        status: 200,
        contentType: "image/webp",
        headers: { "Cache-Control": "public, max-age=31536000, immutable" },
        body: file,
      });
    },
  );
  return net;
}

const images = (page: Page, scope = CANVAS) => page.locator(`${scope} svg image`);
const marsImages = (page: Page, scope = CANVAS) =>
  page.locator(`${scope} svg image[href*="/tiles/v1/mars/"]`);
const roverImages = (page: Page, rover: Rover, scope = CANVAS) =>
  page.locator(`${scope} svg image[href*="/tiles/v1/${rover}/"]`);

async function openMap(page: Page, rover: Rover, waitMars = true) {
  await page.goto(`/rovers/${rover}/map`);
  await expect(page.locator(CANVAS)).toBeVisible();
  await expect(page.getByRole("table")).toBeVisible();
  await expect(roverImages(page, rover).first()).toBeAttached();
  if (waitMars) await expect(marsImages(page).first()).toBeAttached();
  await page.waitForLoadState("networkidle");
  await settleFrames(page);
}

const nearUrl = (rover: Rover, lat: number, lon: number, radius: number) =>
  `/rovers/${rover}/map?near=${lat},${lon}&radius_km=${radius}`;

test.describe("global-basemap AC-20 the route map at full zoom-out", () => {
  for (const rover of ROVERS) {
    test(`global-basemap AC-20 ${rover}: mars tiles lie under the HiRISE tiles, every request is for an existing tile`, async ({
      page,
    }) => {
      const net = await setup(page, rover);
      await openMap(page, rover);
      const order = await page.evaluate(
        ([sel, r]) => {
          const m = [...document.querySelectorAll(`${sel} svg image[href*="/tiles/v1/mars/"]`)];
          const h = [...document.querySelectorAll(`${sel} svg image[href*="/tiles/v1/${r}/"]`)];
          return {
            mars: m.length,
            rover: h.length,
            under:
              !!m.length &&
              !!h.length &&
              !!(
                m[m.length - 1]!.compareDocumentPosition(h[0]!) & Node.DOCUMENT_POSITION_FOLLOWING
              ),
          };
        },
        [CANVAS, rover],
      );
      expect(order.mars).toBeGreaterThan(0);
      expect(order.rover).toBeGreaterThan(0);
      expect(order.under, "mars is before the rover layer in the document").toBe(true);
      expect(net.mars().length).toBeGreaterThan(0);
      expect(net.missing, "no request for a tile that does not exist").toEqual([]);
      expect(net.errors).toEqual([]);
      // the description is asked for once
      expect(net.requests.filter((p) => p === "/tiles/mars.json")).toHaveLength(1);
    });
  }

  test("global-basemap AC-20 the page still does not scroll sideways and has no serious accessibility violation", async ({
    page,
  }) => {
    await setup(page, "curiosity");
    await openMap(page, "curiosity");
    const w = await horizontalOverflow(page);
    expect(w.scrollWidth).toBeLessThanOrEqual(w.innerWidth);
    expect(await serious(page)).toEqual([]);
  });

  test("global-basemap AC-20 the dark theme keeps the layer (the tiles are the same, the page is dark)", async ({
    page,
  }) => {
    await page.emulateMedia({ colorScheme: "dark" });
    await setup(page, "curiosity");
    await openMap(page, "curiosity");
    expect(await marsImages(page).count()).toBeGreaterThan(0);
    expect(await serious(page)).toEqual([]);
  });
});

test.describe('global-basemap AC-21 "Photos near a point"', () => {
  test("global-basemap AC-21 a point outside the corridor: mars tiles, no HiRISE tile; inside: HiRISE over mars", async ({
    page,
  }) => {
    const net = await setup(page, "curiosity");
    await page.goto(nearUrl("curiosity", -4.6, 137.4, 0.5));
    await expect(page.locator(`${NEAR} .mp-wrap`)).toBeVisible();
    await expect(marsImages(page, NEAR).first()).toBeAttached();
    await page.waitForLoadState("networkidle");
    await expect(roverImages(page, "curiosity", NEAR)).toHaveCount(0);
    expect(net.missing).toEqual([]);

    const first = ROUTES.curiosity[0]!;
    await page.goto(nearUrl("curiosity", first.lat, first.lon, 0.2));
    await expect(roverImages(page, "curiosity", NEAR).first()).toBeAttached();
    await expect(marsImages(page, NEAR).first()).toBeAttached();
    const under = await page.evaluate((sel) => {
      const m = [...document.querySelectorAll(`${sel} svg image[href*="/tiles/v1/mars/"]`)];
      const h = [...document.querySelectorAll(`${sel} svg image[href*="/tiles/v1/curiosity/"]`)];
      return !!(m[m.length - 1]!.compareDocumentPosition(h[0]!) & Node.DOCUMENT_POSITION_FOLLOWING);
    }, NEAR);
    expect(under).toBe(true);
    expect(net.errors).toEqual([]);
  });
});

test.describe("global-basemap AC-22 no usable mars.json", () => {
  for (const [name, answer] of [
    ["404", "404"],
    ["broken JSON", "broken"],
    ["format 1", "format1"],
  ] as const) {
    test(`global-basemap AC-22 ${name}: the map is as before (rover layer, switch, credit), no script error, no mars request`, async ({
      page,
    }) => {
      const net = await setup(page, "curiosity", answer);
      await openMap(page, "curiosity", false);
      await expect(marsImages(page)).toHaveCount(0);
      expect(await roverImages(page, "curiosity").count()).toBeGreaterThan(0);
      await expect(page.getByRole("checkbox", { name: /basemap/i })).toBeChecked();
      await expect(page.getByTestId("basemap-credit")).toContainText(CREDIT_BODY);
      await expect(page.getByTestId("basemap-credit")).not.toContainText(CTX_CREDIT);
      expect(net.mars()).toEqual([]);
      expect(net.errors).toEqual([]);
      await expect(page.getByRole("alert")).toHaveCount(0);
    });
  }
});

test.describe("global-basemap AC-23 / AC-24 requests", () => {
  test("global-basemap AC-23 only tiles of the description are requested, also after zooming in and out", async ({
    page,
  }) => {
    const net = await setup(page, "curiosity");
    await openMap(page, "curiosity");
    const tools = page.locator(".mp-tools");
    for (const name of ["Zoom in", "Zoom in", "Zoom out", "Zoom out", "Zoom out"]) {
      await tools.getByRole("button", { name }).click();
      await page.waitForLoadState("networkidle");
      await settleFrames(page);
    }
    expect(net.missing).toEqual([]);
    expect(net.errors).toEqual([]);
  });

  test("global-basemap AC-24 in any view at most 48 tiles per layer on the page and at most 150 in all", async ({
    page,
  }) => {
    await setup(page, "curiosity");
    await openMap(page, "curiosity");
    const count = async () => ({
      all: await images(page).count(),
      mars: await marsImages(page).count(),
      rover: await roverImages(page, "curiosity").count(),
    });
    const tools = page.locator(".mp-tools");
    for (const name of ["Zoom in", "Zoom out", "Zoom out", "Zoom out", "Zoom out"]) {
      await tools.getByRole("button", { name }).click();
      await page.waitForLoadState("networkidle");
      await settleFrames(page);
      const c = await count();
      expect(c.mars).toBeLessThanOrEqual(48);
      expect(c.rover).toBeLessThanOrEqual(48);
      expect(c.all).toBeLessThanOrEqual(150);
    }
  });

  test("global-basemap AC-24 the whole first view costs at most 150 tile requests", async ({
    page,
  }) => {
    const net = await setup(page, "curiosity");
    await openMap(page, "curiosity");
    expect(net.mars().length + net.rover().length).toBeLessThanOrEqual(150);
    expect(net.mars().length).toBeLessThanOrEqual(64); // the layer and its coarse underlay
  });
});

test.describe("global-basemap AC-25 the switch and the credit", () => {
  test("global-basemap AC-25 the switch hides both layers and the credit, the choice is remembered; the credit names CTX and HiRISE while both show", async ({
    page,
  }) => {
    await setup(page, "curiosity");
    await openMap(page, "curiosity");
    const credit = page.getByTestId("basemap-credit");
    await expect(credit).toBeVisible();
    await expect(credit).toContainText(CTX_CREDIT);
    await expect(credit).toContainText(CREDIT_BODY);
    // THEMIS fills holes at every level: its line shows while the layer is visible
    await expect(credit).toContainText(THEMIS_CREDIT);
    const c = await rectOf(credit);
    expect(c.right).toBeLessThanOrEqual((await page.viewportSize())!.width + 0.5);

    const box = page.getByRole("checkbox", { name: /basemap/i });
    await box.uncheck();
    await expect(images(page)).toHaveCount(0);
    await expect(credit).toHaveCount(0);
    expect(await page.evaluate((k) => localStorage.getItem(k), KEY)).toBe("off");

    await page.reload();
    await expect(page.getByRole("table")).toBeVisible();
    await expect(page.getByRole("checkbox", { name: /basemap/i })).not.toBeChecked();
    await expect(images(page)).toHaveCount(0);

    await page.getByRole("checkbox", { name: /basemap/i }).check();
    await expect(marsImages(page).first()).toBeAttached();
    await expect(roverImages(page, "curiosity").first()).toBeAttached();
  });

  test("global-basemap AC-25 the switch works from the keyboard", async ({ page }) => {
    await setup(page, "perseverance");
    await openMap(page, "perseverance");
    const box = page.getByRole("checkbox", { name: /basemap/i });
    await box.focus();
    await page.keyboard.press("Space");
    await expect(images(page)).toHaveCount(0);
    await page.keyboard.press("Space");
    await expect(marsImages(page).first()).toBeAttached();
  });

  test("global-basemap AC-25 the credit of the layer is on the page, whole, and the page does not scroll sideways", async ({
    page,
  }) => {
    await setup(page, "perseverance");
    await openMap(page, "perseverance");
    const w = await horizontalOverflow(page);
    expect(w.scrollWidth).toBeLessThanOrEqual(w.innerWidth);
    const credit = page.getByTestId("basemap-credit");
    const fits = await credit.evaluate((e) => e.scrollWidth <= e.clientWidth + 1);
    expect(fits, "the credit is not cut off").toBe(true);
    await expect(credit).toContainText(CTX_CREDIT);
  });
});

test.describe("global-basemap AC-28 the Basemap checkbox does not move with the view", () => {
  test("global-basemap AC-28 panning past the HiRISE edge and back, zooming in and out: the checkbox and the footer move at most 2 px", async ({
    page,
  }) => {
    await setup(page, "curiosity");
    await openMap(page, "curiosity");
    const box = page.getByRole("checkbox", { name: /basemap/i });
    const foot = page.locator(".mp-foot").first();
    const top = async () => ({
      box: (await rectOf(box)).top,
      foot: (await rectOf(foot)).top,
    });
    const before = await top();
    const canvas = page.locator(CANVAS);
    const b = (await canvas.boundingBox())!;
    const cx = b.x + b.width / 2;
    const cy = b.y + b.height / 2;
    const check = async () => {
      await settleFrames(page);
      const now = await top();
      expect(Math.abs(now.box - before.box)).toBeLessThanOrEqual(2);
      expect(Math.abs(now.foot - before.foot)).toBeLessThanOrEqual(2);
      await expect(page.getByTestId("basemap-credit-line")).toHaveCount(3);
    };
    await page.mouse.move(cx, cy);
    await page.mouse.down();
    await page.mouse.move(cx - b.width / 2 + 5, cy, { steps: 6 });
    await page.mouse.up();
    await check();
    await page.mouse.move(cx - b.width / 2 + 5, cy);
    await page.mouse.down();
    await page.mouse.move(cx + b.width / 2 - 5, cy, { steps: 6 });
    await page.mouse.up();
    await check();
    await page.keyboard.down("Control");
    await page.mouse.move(cx, cy);
    await page.mouse.wheel(0, -300);
    await check();
    await page.mouse.wheel(0, 600);
    await check();
    await page.keyboard.up("Control");
  });
});

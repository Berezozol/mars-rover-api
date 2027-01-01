import { expect, test, type Page, type Route } from "@playwright/test";
import {
  globalLevel,
  globalTileFile,
  makeGlobalManifest,
  type Rows,
} from "../tests/fixtures/basemap/global";
import { makeManifest, tileFileFor } from "../tests/fixtures/basemap/manifest";
import { bandHeight, nCols } from "../src/lib/globalGrid";
import { mockApi, mockRoute, settleFrames, stopAt } from "./first-screen-mock";

// Stage 25 (docs/proposals/stage-25-whole-mars.md), AC-28 in a real browser: on both rover maps "Zoom out" goes on to a
// view at least 200 km wide (read from the scale bar) and the planet layer `mars` covers all of it. The API and
// /tiles/** are intercepted: `mars` levels 0..5 cover the whole planet. Viewports come from playwright.config.ts
// (`mobile` 375 px, `desktop` 1280 px).

type Rover = "curiosity" | "perseverance";
const ROVERS: Rover[] = ["curiosity", "perseverance"];

const ROUTES: Record<Rover, ReturnType<typeof stopAt>[]> = {
  curiosity: [stopAt(10, 1, 0, 137.3, -4.54), stopAt(40, 4, 12, 137.44, -4.66)],
  perseverance: [stopAt(10, 1, 0, 77.2, 18.62), stopAt(40, 4, 12, 77.36, 18.48)],
};

function planetManifest() {
  const levels = [0, 1, 2, 3, 4, 5].map((z) => {
    const rows: Rows = {};
    for (let y = 0; y < Math.ceil(180 / bandHeight(z)); y++)
      rows[String(y)] = [[0, nCols(z, y) - 1]];
    return globalLevel(z, rows);
  });
  return makeGlobalManifest({ levels });
}

async function setup(page: Page, rover: Rover) {
  await mockApi(page);
  await mockRoute(page, rover, ROUTES[rover]);
  const mars = planetManifest();
  const missing: string[] = [];
  await page.route(
    (url) => url.pathname.startsWith("/tiles/"),
    async (route: Route) => {
      const path = new URL(route.request().url()).pathname;
      const json = (body: unknown) =>
        route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
      if (path === "/tiles/mars.json") return json(mars);
      if (path === `/tiles/${rover}.json`) return json(makeManifest(rover));
      const hit = /\/mars\/(\d+)\/(\d+)\/(\d+)\.webp$/.exec(path);
      if (hit) {
        const [z, x, y] = [Number(hit[1]), Number(hit[2]), Number(hit[3])];
        const row = mars.levels.find((l) => l.z === z)?.rows[String(y)];
        if (row?.some(([a, b]) => x >= a && x <= b))
          return route.fulfill({ status: 200, contentType: "image/webp", body: globalTileFile() });
        missing.push(path);
      }
      const file = tileFileFor(path, rover);
      if (!file) return route.fulfill({ status: 404, body: "Not found" });
      return route.fulfill({ status: 200, contentType: "image/webp", body: file });
    },
  );
  return missing;
}

/** Visible width of the map in km (by its scale bar) and the points of the map no `mars` tile covers. */
const measure = (page: Page, canvas: string) =>
  page.evaluate((sel) => {
    const svg = document.querySelector<SVGSVGElement>(`${sel} svg`)!;
    const box = svg.getBoundingClientRect();
    const d = svg.querySelector(".scale-line")!.getAttribute("d")!;
    const barUnits = Number(/H(-?[\d.]+)/.exec(d)![1]) - Number(/^M(-?[\d.]+)/.exec(d)![1]);
    const vb = svg.viewBox.baseVal;
    const unit = vb && vb.width ? box.width / vb.width : 1;
    const barKm = parseFloat(svg.querySelector(".scale-text")!.textContent!.replace(/,/g, ""));
    const rects = [...svg.querySelectorAll('g.basemap image[href*="/mars/"]')].map((e) =>
      e.getBoundingClientRect(),
    );
    const holes: string[] = [];
    for (let i = 0; i <= 10; i++) {
      for (let j = 0; j <= 10; j++) {
        const x = box.left + 1 + ((box.width - 2) * i) / 10;
        const y = box.top + 1 + ((box.height - 2) * j) / 10;
        if (!rects.some((r) => x >= r.left && x <= r.right && y >= r.top && y <= r.bottom))
          holes.push(`${i},${j}`);
      }
    }
    return { km: (barKm * box.width) / (barUnits * unit), holes };
  }, canvas);

test.describe("route-map AC-28 'Zoom out' to the end shows 200 km, covered by the planet layer", () => {
  for (const rover of ROVERS) {
    for (const mode of ["route", "near"] as const) {
      test(`route-map AC-28 ${rover}, ${mode} map`, async ({ page }) => {
        const missing = await setup(page, rover);
        const p = ROUTES[rover][0]!;
        const query = mode === "near" ? `?near=${p.lat},${p.lon}&radius_km=0.2` : "";
        await page.goto(`/rovers/${rover}/map${query}`);
        const canvas = `[data-testid=${mode}-map-canvas]`;
        await expect(page.locator(`${canvas} g.basemap image`).first()).toBeAttached();
        const out = page.getByRole("button", { name: "Zoom out" });
        for (let i = 0; i < 60 && (await out.isEnabled()); i++) await out.click();
        await expect(out).toBeDisabled();
        await page.waitForLoadState("networkidle");
        await settleFrames(page);
        const seen = await measure(page, canvas);
        expect(seen.km).toBeGreaterThan(199);
        expect(seen.km).toBeLessThan(205);
        expect(seen.holes).toEqual([]);
        expect(missing, "no tile outside the layer is requested").toEqual([]);
      });
    }
  }
});

// ----- docs/proposals/mars-p3-polish.md, route map -----

test.describe("mars-p3: route map", () => {
  for (const rover of ROVERS) {
    test(`mars-p3 AC-11 ${rover}: the sol buttons of the stop list are at least 44 x 36`, async ({
      page,
    }) => {
      await setup(page, rover);
      await page.goto(`/rovers/${rover}/map`);
      const buttons = page.getByRole("table").getByRole("button", { name: /^Select stop:/ });
      await expect(buttons).toHaveCount(ROUTES[rover].length);
      for (const b of await buttons.all()) {
        const box = (await b.boundingBox())!;
        expect(box.width).toBeGreaterThanOrEqual(44);
        expect(box.height).toBeGreaterThanOrEqual(36);
      }
    });
  }

  test("mars-p3 AC-10: a disabled zoom button looks the same on /mars and on the route map", async ({
    page,
  }) => {
    await setup(page, "curiosity");
    await mockRoute(page, "perseverance", ROUTES.perseverance);
    const look = () =>
      page.getByRole("button", { name: "Zoom out" }).evaluate((n) => {
        const s = getComputedStyle(n);
        return [
          s.opacity,
          s.color,
          s.backgroundColor,
          s.borderTopColor,
          s.borderTopStyle,
          s.cursor,
        ];
      });
    await page.goto("/rovers/curiosity/map");
    const out = page.getByRole("button", { name: "Zoom out" });
    await expect(
      page.locator("[data-testid=route-map-canvas] g.basemap image").first(),
    ).toBeAttached();
    for (let i = 0; i < 60 && (await out.isEnabled()); i++) await out.click();
    await expect(out).toBeDisabled();
    await page.mouse.move(0, 0);
    await page.locator("h1").click();
    const route = await look();
    await page.goto("/mars?lat=0&lon=100&z=-5");
    await expect(out).toBeDisabled();
    expect(await look()).toEqual(route);
  });
});

import { expect, test, type Locator, type Page } from "@playwright/test";
import { curSol, perSol, weatherDetail, weatherList } from "../tests/fixtures/weather";
import { ROVERS, mockApi, mockRoute, rectOf, settleFrames, stopAt } from "./first-screen-mock";

// Regression for the Preact 11 migration: core no longer appends "px" to numeric inline style values, so the
// tooltips stopped following the cursor and the skeletons and margins collapsed. A real browser drops an
// invalid `left: 123` declaration, so these tests read the inline style and the box the user actually sees.
// Everything is intercepted; run with `npx playwright test -c e2e/preview.config.ts inline-units`.

const PX = /^-?\d+(\.\d+)?px$/;

/** Distance in px from a screen point to the nearest edge of a box (0 when the point is inside). */
const distanceTo = (
  r: { left: number; right: number; top: number; bottom: number },
  x: number,
  y: number,
) => Math.hypot(Math.max(r.left - x, 0, x - r.right), Math.max(r.top - y, 0, y - r.bottom));

/** Inline left/top of a tooltip are px values (not dropped) and the box lies close to the point. */
async function expectTipAt(tip: Locator, pt: { x: number; y: number }, what: string) {
  const inline = await tip.evaluate((e) => ({
    left: (e as HTMLElement).style.left,
    top: (e as HTMLElement).style.top,
  }));
  expect(inline.left, `${what}: inline left`).toMatch(PX);
  expect(inline.top, `${what}: inline top`).toMatch(PX);
  const r = await rectOf(tip);
  expect(distanceTo(r, pt.x, pt.y), `${what}: tooltip is near the stop`).toBeLessThanOrEqual(40);
  return r;
}

/** Screen point of the i-th dot (`M x y h0`) of a path inside the first svg of `canvas`. */
async function dotPoint(page: Page, canvas: string, sel: string, i: number) {
  const svg = page.locator(`${canvas} svg`).first();
  const d = (await svg.locator(sel).getAttribute("d")) ?? "";
  const m = [...d.matchAll(/M(-?[\d.]+) (-?[\d.]+)h0/g)].at(i);
  if (!m) throw new Error(`no dot #${i} in "${d}"`);
  const k = await svg.evaluate((e) => {
    const r = e.getBoundingClientRect();
    const vb = (e as unknown as SVGSVGElement).viewBox.baseVal;
    return { left: r.left, top: r.top, sx: r.width / vb.width, sy: r.height / vb.height };
  });
  return { x: k.left + Number(m[1]) * k.sx, y: k.top + Number(m[2]) * k.sy };
}

const ROUTE = [
  stopAt(10, 1, 0, 137.291, -4.541),
  stopAt(20, 2, 4, 137.293, -4.543),
  stopAt(30, 3, 8, 137.295, -4.545),
  stopAt(40, 4, 12, 137.297, -4.547),
];

test.describe("inline units: map tooltips", () => {
  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await mockRoute(page, "curiosity", ROUTE);
  });

  test("route map: the hover tooltip has px left/top, sits at the stop and follows another stop", async ({
    page,
  }) => {
    await page.goto("/rovers/curiosity/map");
    const canvas = '[data-testid="route-map-canvas"]';
    await expect(page.locator(canvas)).toBeVisible();
    await expect(page.getByRole("table")).toBeVisible();
    await page.waitForLoadState("networkidle");
    await settleFrames(page);
    const tip = page.locator(`${canvas} .mp-tip`);

    const a = await dotPoint(page, canvas, "path.stops-base", 0);
    await page.mouse.move(a.x, a.y);
    await expect(tip).toContainText("Sol 10");
    const ra = await expectTipAt(tip, a, "route map, first stop");

    const b = await dotPoint(page, canvas, "path.stops-base", 3);
    await page.mouse.move(b.x, b.y);
    await expect(tip).toContainText("Sol 40");
    const rb = await expectTipAt(tip, b, "route map, last stop");
    expect(
      Math.abs(rb.left - ra.left) + Math.abs(rb.top - ra.top),
      "the tooltip moved",
    ).toBeGreaterThan(20);
  });

  test("near a point: the hover tooltip has px left/top, sits at the stop and follows another stop", async ({
    page,
  }) => {
    const p = ROUTE[0]!;
    await page.goto(`/rovers/curiosity/map?near=${p.lat},${p.lon}&radius_km=0.5`);
    const canvas = "[data-testid=near-mode] .mp-wrap";
    await expect(page.locator(canvas)).toBeVisible();
    await page.waitForLoadState("networkidle");
    await settleFrames(page);
    await page.locator(canvas).scrollIntoViewIfNeeded();
    await settleFrames(page);
    const tip = page.locator(`${canvas} .mp-tip`);

    const a = await dotPoint(page, canvas, "path.stops-in", 0);
    await page.mouse.move(a.x, a.y);
    await expect(tip).toBeVisible();
    const ra = await expectTipAt(tip, a, "near map, first stop");

    const b = await dotPoint(page, canvas, "path.stops-in", -1);
    await page.mouse.move(b.x, b.y);
    const rb = await expectTipAt(tip, b, "near map, last stop");
    expect(
      Math.abs(rb.left - ra.left) + Math.abs(rb.top - ra.top),
      "the tooltip moved",
    ).toBeGreaterThan(10);
  });
});

test.describe("inline units: weather", () => {
  const per = Array.from({ length: 60 }, (_, i) => perSol(100 + i));
  const cur = Array.from({ length: 60 }, (_, i) => curSol(10 + i));
  const json = (body: unknown, status = 200) => ({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });

  /** `hold` keeps the weather list pending until `release()`. */
  async function mockWeather(page: Page, hold?: Promise<void>) {
    await mockApi(page);
    await page.route("**/api/v2/rovers/*/weather**", async (route) => {
      const url = new URL(route.request().url());
      const m = url.pathname.match(/\/rovers\/(perseverance|curiosity)\/weather(?:\/(\d+))?$/);
      if (!m)
        return route.fulfill(
          json({ error: { code: "not_found", message: "x", details: null } }, 404),
        );
      const id = m[1] as "perseverance" | "curiosity";
      const items = id === "perseverance" ? per : cur;
      if (m[2] === undefined) {
        if (hold) await hold;
        return route.fulfill(json(weatherList(id, items)));
      }
      const item = items.find((i) => i.sol === Number(m[2]));
      return route.fulfill(
        item
          ? json(weatherDetail(id, item))
          : json({ error: { code: "sol_not_found", message: "x", details: null } }, 404),
      );
    });
  }

  test("weather chart: the tooltip has a px left and follows the pointer", async ({ page }) => {
    test.skip(
      test.info().project.name === "mobile",
      "the tooltip is for a mouse only (pointerType)",
    );
    await mockWeather(page);
    await page.goto("/data/weather");
    const chart = page.getByTestId("weather-chart").first();
    await expect(chart).toBeVisible();
    await settleFrames(page);
    const box = (await chart.boundingBox())!;
    const tip = page.getByTestId("weather-tooltip");

    const at = async (fraction: number) => {
      const x = box.x + box.width * fraction;
      await page.mouse.move(x - 5, box.y + box.height / 2);
      await page.mouse.move(x, box.y + box.height / 2);
      await expect(tip).toBeAttached();
      const left = await tip.evaluate((e) => (e as HTMLElement).style.left);
      expect(left, "inline left").toMatch(PX);
      const r = await rectOf(tip);
      expect(Math.abs(r.left - x), "tooltip starts next to the pointer").toBeLessThanOrEqual(30);
      return r.left;
    };
    const first = await at(0.3);
    const second = await at(0.6);
    expect(second - first, "the tooltip moved with the pointer").toBeGreaterThan(50);
  });

  test("loading skeleton: inline height is a px value and the block has a real height", async ({
    page,
  }) => {
    let release!: () => void;
    const hold = new Promise<void>((res) => (release = res));
    await mockWeather(page, hold);
    await page.goto("/data/weather");
    const skeletons = page.getByRole("status", { name: "Loading weather" }).locator(".skeleton");
    await expect(skeletons.first()).toBeAttached();
    const first = await skeletons.first().evaluate((e) => ({
      inline: (e as HTMLElement).style.height,
      px: e.getBoundingClientRect().height,
    }));
    expect(first.inline).toMatch(PX);
    expect(first.px).toBeGreaterThanOrEqual(80);
    const second = await skeletons.nth(1).evaluate((e) => ({
      height: (e as HTMLElement).style.height,
      margin: (e as HTMLElement).style.marginTop,
      px: e.getBoundingClientRect().height,
    }));
    expect(second.height).toMatch(PX);
    expect(second.margin, "inline margin-top").toMatch(PX);
    expect(second.px).toBeGreaterThanOrEqual(170);
    release();
    await expect(page.getByTestId("weather-chart").first()).toBeVisible();
  });
});

test.describe("inline units: timeline tooltip", () => {
  const sols = Array.from({ length: 400 }, (_, i) => ({
    sol: i * 10,
    earth_date: "2024-01-01",
    total_photos: 100 + i,
    cameras: ["NAVCAM_LEFT"],
  }));

  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await page.route("**/api/v2/rovers/curiosity/manifest**", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          rover: { ...ROVERS.find((r) => r.id === "curiosity")!, max_sol: 3990 },
          sols,
        }),
      }),
    );
  });

  test("heatmap cell: the tooltip has px left/top, sits above the cell and follows another cell", async ({
    page,
  }) => {
    await page.goto("/rovers/curiosity/timeline");
    const cell = (i: number) => page.locator(`.heat button[data-bin="${i}"]`);
    await expect(cell(0)).toBeVisible();
    await settleFrames(page);
    const tip = page.getByRole("tooltip");

    const at = async (i: number) => {
      await cell(i).scrollIntoViewIfNeeded();
      const r = await rectOf(cell(i));
      const pt = { x: (r.left + r.right) / 2, y: (r.top + r.bottom) / 2 };
      await page.mouse.move(pt.x - 1, pt.y);
      await page.mouse.move(pt.x, pt.y);
      await expect(tip).toContainText(`Sols ${i * 10}–${i * 10 + 9}`);
      const box = await expectTipAt(tip, pt, `heatmap cell ${i}`);
      return box;
    };
    const a = await at(2);
    const b = await at(330);
    expect(
      Math.abs(b.left - a.left) + Math.abs(b.top - a.top),
      "the tooltip moved to the other cell",
    ).toBeGreaterThan(20);
  });

  test("keyboard focus on a heatmap cell shows a tooltip with px left/top near the cell", async ({
    page,
  }) => {
    await page.goto("/rovers/curiosity/timeline");
    const cell = page.locator('.heat button[data-bin="5"]');
    await expect(cell).toBeVisible();
    await settleFrames(page);
    await cell.focus();
    const tip = page.getByRole("tooltip");
    await expect(tip).toContainText("Sols 50–59");
    const r = await rectOf(cell);
    await expectTipAt(tip, { x: (r.left + r.right) / 2, y: r.top }, "focused cell");
  });
});

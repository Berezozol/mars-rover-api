import { expect, test, type Page } from "@playwright/test";
import { horizontalOverflow } from "./helpers";
import {
  isMobile,
  mockApi,
  mockRoute,
  rectOf,
  serious,
  settleFrames,
  stopAt,
} from "./first-screen-mock";

// docs/proposals/frontend-map-p2-followup.md, AC-1..AC-3, in a real browser. Written against the specification.
// Mocks: first-screen-mock.ts (mockRoute replaces the route of one rover). Tests are named `map-p2 AC-N`.

const CANVAS = '[data-testid="route-map-canvas"]';
// the near-a-point mode has no test id on its canvas
const NEAR_CANVAS = "[data-testid=near-mode] .mp-wrap";

async function openMap(page: Page, path = "/rovers/perseverance/map") {
  await page.goto(path);
  await expect(page.locator(CANVAS)).toBeVisible();
  await expect(page.locator(".mp-legend")).toBeVisible();
}

/** Perseverance as on the live site: stops far from each other, the latest one (sol 2022) far from all the rest. */
const FAR_STOPS = [
  stopAt(800, 40, 200, 77.0, 18.0),
  stopAt(1000, 48, 280, 77.004, 18.003),
  stopAt(1206, 55, 340, 77.008, 18.006),
  stopAt(1500, 62, 400, 77.05, 18.04),
  stopAt(1520, 63, 410, 77.052, 18.042),
  stopAt(1550, 64, 420, 77.054, 18.043),
  stopAt(1600, 65, 430, 77.056, 18.045),
  stopAt(2022, 90, 600, 77.6, 18.4),
];
const FAR_RANGE = "/rovers/perseverance/map?from_sol=1500&to_sol=1600";
const FAR_STOP = "/rovers/perseverance/map?sol=1206&site=55&drive=340";
const NEAR = "/rovers/perseverance/map?near=18.002,77.004&radius_km=1";

/** What the canvas says about the latest stop: labels, whether the marker is in the canvas, label-to-marker gap. */
const latestState = (page: Page) =>
  page.evaluate(() => {
    const canvas = document.querySelector('[data-testid="route-map-canvas"]')!;
    const c = canvas.getBoundingClientRect();
    const labels = [...canvas.querySelectorAll("svg text")].filter((t) =>
      /Latest stop · sol \d+/.test(t.textContent ?? ""),
    );
    const mark = canvas.querySelector("svg .latest-mark");
    let markerInCanvas = false;
    let gap: number | null = null;
    if (mark) {
      const m = mark.getBoundingClientRect();
      const cx = (m.left + m.right) / 2;
      const cy = (m.top + m.bottom) / 2;
      markerInCanvas = cx >= c.left && cx <= c.right && cy >= c.top && cy <= c.bottom;
      if (labels[0]) {
        const l = labels[0].getBoundingClientRect();
        const dx = Math.max(0, l.left - m.right, m.left - l.right);
        const dy = Math.max(0, l.top - m.bottom, m.top - l.bottom);
        gap = Math.hypot(dx, dy);
      }
    }
    return { labels: labels.length, hasMarker: !!mark, markerInCanvas, gap };
  });

/** The rule of AC-1 as it must hold in any state of the map. */
async function expectLatestConsistent(page: Page) {
  const s = await latestState(page);
  if (!s.hasMarker || !s.markerInCanvas) {
    expect(s.labels, "no label without a marker in the canvas").toBe(0);
  } else {
    expect(s.labels, "the marker is in the canvas: the label is there").toBe(1);
    expect(s.gap, "the label is next to the marker").toBeLessThanOrEqual(150);
  }
}

const zoomIn = async (page: Page, times: number) => {
  for (let i = 0; i < times; i++) {
    await page.locator(".mp-tools").getByRole("button", { name: "Zoom in" }).click();
  }
  await settleFrames(page);
};

test.describe("map-p2 AC-1 'Latest stop' label only next to a visible marker", () => {
  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await mockRoute(page, "perseverance", FAR_STOPS);
  });

  test("map-p2 AC-1 marker in the canvas: the label is there, within 150 px of it", async ({
    page,
  }) => {
    await openMap(page);
    await settleFrames(page);
    const s = await latestState(page);
    expect(s.markerInCanvas, "the latest stop is in the whole-route view").toBe(true);
    expect(s.labels).toBe(1);
    expect(s.gap).toBeLessThanOrEqual(150);
    await expect(page.locator(CANVAS)).toContainText("Latest stop · sol 2022");
  });

  test("map-p2 AC-1 range 1500-1600: the latest stop is off the canvas, so is its label", async ({
    page,
  }) => {
    await openMap(page, FAR_RANGE);
    await expect(
      page.locator(".mp-tools").getByRole("button", { name: "Selected range" }),
    ).toBeEnabled();
    await settleFrames(page);
    const s = await latestState(page);
    expect(s.markerInCanvas).toBe(false);
    expect(s.labels).toBe(0);
    await expect(page.locator(CANVAS)).not.toContainText("Latest stop · sol");
  });

  test("map-p2 AC-1 ?sol=1206&site=55&drive=340: the label never hangs without its marker", async ({
    page,
  }) => {
    await openMap(page, FAR_STOP);
    await settleFrames(page);
    await expectLatestConsistent(page);
  });

  test("map-p2 AC-1 after two 'Zoom in' on a far stop: no label", async ({ page }) => {
    await openMap(page, FAR_STOP);
    await zoomIn(page, 2);
    const s = await latestState(page);
    expect(s.markerInCanvas, "the latest stop is out of the zoomed view").toBe(false);
    expect(s.labels).toBe(0);
  });

  test("map-p2 AC-1 after two 'Zoom in' on the range: no label", async ({ page }) => {
    await openMap(page, FAR_RANGE);
    await zoomIn(page, 2);
    await expectLatestConsistent(page);
    expect((await latestState(page)).labels).toBe(0);
  });

  test("map-p2 AC-1 'Whole route' brings the marker and its label back", async ({ page }) => {
    await openMap(page, FAR_RANGE);
    await page.locator(".mp-tools").getByRole("button", { name: "Whole route" }).click();
    await expect.poll(async () => (await latestState(page)).labels).toBe(1);
    await expectLatestConsistent(page);
  });
});

test.describe("map-p2 AC-2 grid labels have no minus sign", () => {
  // Curiosity: southern latitude
  const south = [0, 1, 2, 3, 4, 5].map((i) =>
    stopAt(10 + i * 10, i + 1, i * 4, 137.4 + i * 0.002, -4.8 + i * 0.001),
  );

  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await mockRoute(page, "curiosity", south);
  });

  test("map-p2 AC-2 /rovers/curiosity/map: southern latitudes are 'N.N°S', nothing starts with a minus", async ({
    page,
  }) => {
    await openMap(page, "/rovers/curiosity/map");
    const texts = await page.locator(`${CANVAS} svg text`).allTextContents();
    expect(texts.length).toBeGreaterThan(0);
    for (const t of texts) expect(t.trim(), `label "${t}"`).not.toMatch(/^[-−]/);
    const lats = texts.filter((t) => /°[NS]$/.test(t));
    expect(lats.length, "latitude labels").toBeGreaterThan(0);
    for (const t of lats) expect(t).toMatch(/^\d+(\.\d+)?°S$/);
    expect(
      lats.some((t) => t.startsWith("4.8")),
      "4.8°S is among them",
    ).toBe(true);
  });

  test("map-p2 AC-2 near a point (Curiosity, south): no label starts with a minus, southern latitudes are 'N.N°S'", async ({
    page,
  }) => {
    await page.goto("/rovers/curiosity/map?near=-4.798,137.404&radius_km=1");
    await expect(page.locator(NEAR_CANVAS)).toBeVisible();
    // grid labels only: the pin has its own "lat, lon" label
    await expect(page.locator(`${NEAR_CANVAS} svg text.g-label`).first()).toBeVisible();
    const texts = await page.locator(`${NEAR_CANVAS} svg text.g-label`).allTextContents();
    expect(texts.length).toBeGreaterThan(0);
    for (const t of texts) expect(t.trim(), `label "${t}"`).not.toMatch(/^[-−]/);
    const lats = texts.filter((t) => /°[NS]$/.test(t));
    expect(lats.length, "latitude labels").toBeGreaterThan(0);
    for (const t of lats) expect(t).toMatch(/^\d+(\.\d+)?°S$/);
    for (const t of texts.filter((x) => /°[EW]$/.test(x))) expect(t).toMatch(/^\d+(\.\d+)?°E$/);
  });

  test("map-p2 AC-2 after zooming in the labels keep the rule", async ({ page }) => {
    await openMap(page, "/rovers/curiosity/map");
    for (let i = 0; i < 2; i++) {
      await zoomIn(page, 1);
      const texts = await page.locator(`${CANVAS} svg text`).allTextContents();
      for (const t of texts) expect(t.trim()).not.toMatch(/^[-−]/);
      for (const t of texts.filter((x) => /°[NS]$/.test(x))) {
        expect(t).toMatch(/^\d+(\.\d+)?°S$/);
      }
    }
  });
});

test.describe("map-p2 AC-3 the near-a-point legend stays readable on a phone", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  for (const width of [375, 360]) {
    test(`map-p2 AC-3 ${width} px ?near=...: every legend item is on one line`, async ({
      page,
    }) => {
      test.skip(!isMobile(), "phone widths");
      await page.setViewportSize({ width, height: 812 });
      await page.goto(NEAR);
      const tools = page.locator("[data-testid=near-mode] .mp-tools");
      await expect(tools).toBeVisible();
      const items = tools.locator(".mp-legend > span");
      const n = await items.count();
      expect(n, "legend items").toBeGreaterThanOrEqual(4);
      for (let i = 0; i < n; i++) {
        const m = await items.nth(i).evaluate((el) => {
          const cs = getComputedStyle(el);
          const line =
            cs.lineHeight === "normal" ? parseFloat(cs.fontSize) * 1.2 : parseFloat(cs.lineHeight);
          return { text: el.textContent ?? "", h: el.getBoundingClientRect().height, line };
        });
        expect(m.h, `legend item "${m.text.trim()}" on one line`).toBeLessThanOrEqual(m.line * 1.5);
      }
      const o = await horizontalOverflow(page);
      expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
    });
  }

  for (const width of [375, 360]) {
    test(`map-p2 AC-3 ${width} px ?near=...: the toolbar with its legend does not grow (no-regression, <= 160 px)`, async ({
      page,
    }) => {
      // 149 px is the existing near-mode layout (two rows of buttons, wrapped legend); this guards against growth.
      test.skip(!isMobile(), "phone widths");
      await page.setViewportSize({ width, height: 812 });
      await page.goto(NEAR);
      const tools = page.locator("[data-testid=near-mode] .mp-tools");
      await expect(tools).toBeVisible();
      expect(await tools.evaluate((el) => (el as HTMLElement).offsetHeight)).toBeLessThanOrEqual(
        160,
      );
    });
  }
});

test.describe("map-p2 AC-3 the toolbar of a phone", () => {
  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await mockRoute(page, "perseverance", FAR_STOPS);
  });

  const names = ["Zoom out", "Zoom in", "Whole route", "Selected range", "Latest stop"];
  const innerText = (page: Page, name: string) =>
    page
      .locator(".mp-tools")
      .getByRole("button", { name, exact: true })
      .evaluate((n) => (n as HTMLElement).innerText.trim());

  test("map-p2 AC-3 375x812 with a range: one line, five buttons fully visible, canvas ends within the screen", async ({
    page,
  }) => {
    test.skip(!isMobile(), "specified for 375x812");
    await openMap(page, FAR_RANGE);
    const tools = page.locator(".mp-tools");
    expect(await tools.evaluate((n) => (n as HTMLElement).offsetHeight)).toBeLessThanOrEqual(52);
    for (const name of names) {
      await expect(tools.getByRole("button", { name, exact: true })).toBeVisible();
    }
    await expect(tools.getByRole("button")).toHaveCount(5);
    const t = await rectOf(tools);
    const buttons = tools.getByRole("button");
    for (let i = 0; i < 5; i++) {
      const r = await rectOf(buttons.nth(i));
      expect(r.left, `button #${i} left`).toBeGreaterThanOrEqual(Math.max(0, t.left - 0.5));
      expect(r.right, `button #${i} right`).toBeLessThanOrEqual(Math.min(375, t.right + 0.5));
    }
    expect(await tools.evaluate((n) => n.scrollWidth <= n.clientWidth)).toBe(true);
    expect(await page.evaluate(() => window.scrollY)).toBe(0);
    expect((await rectOf(page.locator(CANVAS))).bottom, "bottom of the canvas").toBeLessThanOrEqual(
      812,
    );
  });

  test("map-p2 AC-3 375x812: the visible words are inside the accessible names (WCAG 2.5.3)", async ({
    page,
  }) => {
    test.skip(!isMobile(), "specified for 375x812");
    await openMap(page, FAR_RANGE);
    for (const name of ["Whole route", "Selected range", "Latest stop"]) {
      const shown = await innerText(page, name);
      expect(shown.length).toBeGreaterThan(0);
      expect(name.toLowerCase()).toContain(shown.toLowerCase());
    }
  });

  test("map-p2 AC-3 1280 px: the visible labels are the full ones", async ({ page }) => {
    test.skip(isMobile(), "specified for >= 641 px");
    await openMap(page, FAR_RANGE);
    for (const name of ["Whole route", "Selected range", "Latest stop"]) {
      expect(await innerText(page, name)).toBe(name);
    }
    for (const name of names) {
      await expect(
        page.locator(".mp-tools").getByRole("button", { name, exact: true }),
      ).toBeVisible();
    }
  });

  test("map-p2 AC-3 641 px: full labels; 640 px: short ones, still one line", async ({ page }) => {
    test.skip(isMobile(), "sets its own widths");
    await openMap(page, FAR_RANGE);
    await page.setViewportSize({ width: 641, height: 800 });
    expect(await innerText(page, "Whole route")).toBe("Whole route");
    await page.setViewportSize({ width: 640, height: 800 });
    expect(await innerText(page, "Whole route")).not.toBe("Whole route");
    expect(
      await page.locator(".mp-tools").evaluate((n) => (n as HTMLElement).offsetHeight),
    ).toBeLessThanOrEqual(52);
  });
});

test.describe("map-p2 AC-3 the near-a-point toolbar on a phone", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  test("map-p2 AC-3 375x812 ?near=...: .mp-tools has no horizontal overflow, the page does not scroll sideways", async ({
    page,
  }) => {
    test.skip(!isMobile(), "specified for 375x812");
    await page.goto(NEAR);
    const tools = page.locator(".mp-tools");
    await expect(tools).toBeVisible();
    await expect(page.locator(NEAR_CANVAS)).toBeVisible();
    const m = await tools.evaluate((n) => ({ s: n.scrollWidth, c: n.clientWidth }));
    expect(m.s, "toolbar scrollWidth <= clientWidth").toBeLessThanOrEqual(m.c);
    const buttons = tools.getByRole("button");
    const n = await buttons.count();
    expect(n).toBeGreaterThanOrEqual(3);
    for (let i = 0; i < n; i++) {
      const r = await rectOf(buttons.nth(i));
      expect(r.left, `button #${i} left`).toBeGreaterThanOrEqual(-0.5);
      expect(r.right, `button #${i} right`).toBeLessThanOrEqual(375.5);
    }
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
  });
});

for (const scheme of ["light", "dark"] as const) {
  test(`map-p2 axe the far-range map and the near mode (${scheme}): no serious violations`, async ({
    page,
  }) => {
    await mockApi(page);
    await mockRoute(page, "perseverance", FAR_STOPS);
    await page.emulateMedia({ colorScheme: scheme });
    await openMap(page, FAR_RANGE);
    expect(await serious(page)).toEqual([]);
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
    await page.goto(NEAR);
    await expect(page.locator(NEAR_CANVAS)).toBeVisible();
    expect(await serious(page)).toEqual([]);
  });
}

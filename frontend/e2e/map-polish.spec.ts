import { expect, test, type Locator, type Page } from "@playwright/test";
import { horizontalOverflow } from "./helpers";
import {
  headerBottom,
  isMobile,
  mockApi,
  rectOf,
  serious,
  settleFrames,
  topOf,
} from "./first-screen-mock";

// Map and first-screen polish (docs/proposals/frontend-map-first-screen-polish.md), AC-1..AC-5 and AC-11 in a real
// browser (AC-6..AC-10 are component tests: tests/map-polish.test.tsx). Written against the specification, not
// against the implementation. The mocks are those of first-screen.spec.ts (Perseverance stops with sealed samples,
// so the legend says "Sample sealed here"; Curiosity sol 344 with 10 cameras). Viewports come from the projects of
// playwright.config.ts: `desktop` 1280x800 and `mobile` 375x812. Tests are named `map-polish AC-N`.

const CANVAS = '[data-testid="route-map-canvas"]';
const STRIP = '[data-testid="map-sel-strip"]';

/** Opens a map and waits until the canvas, the legend and the latest-position card are there. */
async function openMap(page: Page, path = "/rovers/perseverance/map") {
  await page.goto(path);
  await expect(page.locator(CANVAS)).toBeVisible();
  await expect(page.locator(".mp-legend")).toBeVisible();
  await expect(page.locator("section.latest-pos")).toBeVisible();
}

/** The page is made longer than the screen, so that scrolling a block to the top is physically possible. */
const makeScrollable = (page: Page) =>
  page.addStyleTag({ content: "main { padding-bottom: 2000px !important; }" });

const inWindow = async (el: Locator) => {
  const r = await rectOf(el);
  const win = await el.page().evaluate(() => ({ w: window.innerWidth, h: window.innerHeight }));
  return r.top >= 0 && r.bottom <= win.h && r.left >= 0 && r.right <= win.w;
};

// ------------------------------------------------------------------------------------------------------- AC-1

test.describe("map-polish AC-1 'Show on map' keeps the toolbar visible", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  test("map-polish AC-1 the toolbar is under the sticky header, all its buttons are in the window, the canvas has the focus", async ({
    page,
  }) => {
    await openMap(page);
    await makeScrollable(page);
    await page.locator("section.latest-pos").getByRole("button", { name: "Show on map" }).click();
    await expect(page.getByRole("region", { name: "Selected stop" })).toContainText("60");
    await expect(page.locator(CANVAS)).toBeFocused();
    const tools = page.locator(".mp-tools");
    const limit = isMobile() ? 200 : 130;
    await expect
      .poll(
        async () => {
          const t = (await rectOf(tools)).top;
          const h = await headerBottom(page);
          return t >= h - 0.5 && t <= h + 48;
        },
        { message: "the top of .mp-tools is between the bottom of the header and 48 px below it" },
      )
      .toBe(true);
    await settleFrames(page);
    expect(await topOf(page.locator(CANVAS)), "top of the canvas").toBeLessThanOrEqual(limit);
    const buttons = tools.getByRole("button");
    const n = await buttons.count();
    expect(n).toBeGreaterThanOrEqual(4);
    for (let i = 0; i < n; i++) {
      expect(await inWindow(buttons.nth(i)), `toolbar button #${i} is entirely in the window`).toBe(
        true,
      );
    }
  });
});

// ------------------------------------------------------------------------------------------------------- AC-2

test.describe("map-polish AC-2 the legend is in the first screen at 1280x800", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  for (const id of ["perseverance", "curiosity"]) {
    test(`map-polish AC-2 /rovers/${id}/map: canvas top <= 400, canvas and legend end within 800 px`, async ({
      page,
    }) => {
      test.skip(isMobile(), "specified for 1280x800");
      await openMap(page, `/rovers/${id}/map`);
      const canvas = await rectOf(page.locator(CANVAS));
      const legend = page.locator(".mp-legend");
      const l = await rectOf(legend);
      expect(canvas.top, "top of the canvas").toBeLessThanOrEqual(400);
      expect(canvas.bottom, "bottom of the canvas").toBeLessThanOrEqual(800);
      expect(l.bottom, "bottom of the legend").toBeLessThanOrEqual(800);
      for (const word of ["Route", "Stop", "Latest"]) await expect(legend).toContainText(word);
      if (id === "perseverance") await expect(legend).toContainText("Sample sealed here");
      expect(canvas.height, "the canvas is not squeezed").toBeGreaterThanOrEqual(320);
    });
  }

  test("map-polish AC-2 1280x1000: the canvas is at least 440 px high", async ({ page }) => {
    test.skip(isMobile(), "specified for 1280x1000");
    await page.setViewportSize({ width: 1280, height: 1000 });
    await openMap(page);
    expect((await rectOf(page.locator(CANVAS))).height).toBeGreaterThanOrEqual(440);
  });
});

// ------------------------------------------------------------------------------------------------------- AC-3

test.describe("map-polish AC-3 the toolbar is one line on a phone", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  test("map-polish AC-3 375 px, no range: one line (<= 52 px), no 'Selected range', canvas top <= 460", async ({
    page,
  }) => {
    test.skip(!isMobile(), "specified for 375x812");
    await openMap(page);
    const tools = page.locator(".mp-tools");
    expect(await tools.evaluate((n) => (n as HTMLElement).offsetHeight)).toBeLessThanOrEqual(52);
    await expect(tools.getByRole("button", { name: "Selected range" })).toHaveCount(0);
    expect(await topOf(page.locator(CANVAS)), "top of the canvas").toBeLessThanOrEqual(460);
  });

  test("map-polish AC-3 with a range 'Selected range' is there and fits the range", async ({
    page,
  }) => {
    await openMap(page, "/rovers/perseverance/map?from_sol=20&to_sol=40");
    const tools = page.locator(".mp-tools");
    const btn = tools.getByRole("button", { name: "Selected range" });
    await expect(btn).toBeEnabled();
    const route = () => page.locator("svg path.route-base").getAttribute("d");
    const ranged = await route();
    await tools.getByRole("button", { name: "Whole route" }).click();
    await expect.poll(route).not.toBe(ranged);
    await btn.click();
    await expect.poll(route).toBe(ranged);
  });

  test("map-polish AC-3 the Samples checkbox is in the legend, after the canvas, and hides and shows the markers", async ({
    page,
  }) => {
    await openMap(page);
    const box = page.locator(".mp-legend").getByRole("checkbox", { name: "Samples" });
    await expect(box).toBeVisible();
    await expect(page.locator(".mp-tools").getByRole("checkbox")).toHaveCount(0);
    expect((await rectOf(box)).top).toBeGreaterThanOrEqual(
      (await rectOf(page.locator(CANVAS))).bottom - 1,
    );
    const markers = page.locator("svg g.smp-g");
    await expect(markers.first()).toBeVisible();
    await box.uncheck();
    await expect(markers).toHaveCount(0);
    await expect(page.locator(".mp-legend")).not.toContainText("Sample sealed here");
    await box.check();
    await expect(markers.first()).toBeVisible();
    await expect(page.locator(".mp-legend")).toContainText("Sample sealed here");
  });

  test("map-polish AC-3 Tab: the toolbar, then the canvas, then the Samples checkbox", async ({
    page,
  }) => {
    await openMap(page);
    await page.locator(".mp-tools").getByRole("button").first().focus();
    const seen: string[] = [];
    for (let i = 0; i < 12 && !seen.includes("samples"); i++) {
      await page.keyboard.press("Tab");
      seen.push(
        await page.evaluate(() => {
          const a = document.activeElement as HTMLElement;
          if (a.matches('[data-testid="route-map-canvas"]')) return "canvas";
          if (a.matches('.mp-legend input[type="checkbox"]')) return "samples";
          return a.closest(".mp-tools") ? "tools" : "other";
        }),
      );
    }
    const canvasAt = seen.indexOf("canvas");
    expect(canvasAt, `Tab order: ${seen.join(" > ")}`).toBeGreaterThanOrEqual(0);
    expect(seen.indexOf("samples")).toBeGreaterThan(canvasAt);
    expect(seen.slice(0, canvasAt).every((s) => s === "tools")).toBe(true);
  });
});

// ------------------------------------------------------------------------------------------------------- AC-4

test.describe("map-polish AC-4 the strip of the selected stop under the canvas", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  test("map-polish AC-4 375 px: no stop, no strip", async ({ page }) => {
    test.skip(!isMobile(), "specified for 375x812");
    await openMap(page);
    await expect(page.locator(STRIP)).toHaveCount(0);
  });

  test("map-polish AC-4 375 px: 'Show on map' puts the strip right under the canvas, the link is in the first screen", async ({
    page,
  }) => {
    test.skip(!isMobile(), "specified for 375x812");
    await openMap(page);
    await makeScrollable(page);
    await page.locator("section.latest-pos").getByRole("button", { name: "Show on map" }).click();
    const strip = page.locator(STRIP);
    await expect(strip).toBeVisible();
    await expect(strip).toContainText("Sol 60 · site 6 · drive 20");
    const link = strip.getByRole("link", { name: "Photos of sol 60" });
    await expect(link).toBeVisible();
    await expect
      .poll(() => inWindow(link), { message: "the link of the strip is in the first screen" })
      .toBe(true);
    const c = await rectOf(page.locator(CANVAS));
    const s = await rectOf(strip);
    const l = await rectOf(page.locator(".mp-legend"));
    expect(s.top, "the strip is under the canvas").toBeGreaterThanOrEqual(c.bottom - 1);
    expect(s.top - c.bottom, "and right under it").toBeLessThanOrEqual(24);
    expect(l.top, "the legend follows the strip").toBeGreaterThanOrEqual(s.bottom - 1);
    const panelLink = page.getByRole("region", { name: "Selected stop" }).locator("#open-photos");
    expect(await link.getAttribute("href")).toBe(await panelLink.getAttribute("href"));
  });

  test("map-polish AC-4 375 px: a tap on a stop in the list, and Enter on it, fill the strip", async ({
    page,
  }) => {
    test.skip(!isMobile(), "specified for 375x812");
    await openMap(page);
    const strip = page.locator(STRIP);
    await page.getByRole("button", { name: /^Select stop: sol 40, / }).tap();
    await expect(strip).toContainText("Sol 40 · site 4 · drive 12");
    await expect(strip.getByRole("link", { name: "Photos of sol 40" })).toBeVisible();
    await page.getByRole("button", { name: /^Select stop: sol 30, / }).focus();
    await page.keyboard.press("Enter");
    await expect(strip).toContainText("Sol 30 · site 3 · drive 8");
  });

  test("map-polish AC-4 1280 px: the strip is not shown (display: none), the side panel stays", async ({
    page,
  }) => {
    test.skip(isMobile(), "specified for >= 980 px");
    await openMap(page);
    await page.locator("section.latest-pos").getByRole("button", { name: "Show on map" }).click();
    const panel = page.getByRole("region", { name: "Selected stop" });
    await expect(panel).toContainText("60");
    await expect(panel.getByRole("link", { name: "Photos of sol 60" })).toBeVisible();
    const strip = page.locator(STRIP);
    await expect(strip).toBeHidden();
    expect(await strip.evaluate((n) => getComputedStyle(n).display)).toBe("none");
  });
});

test.describe("map-polish AC-4 Enter on the canvas moves the focus to the photos link", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  test("map-polish AC-4 Enter on the canvas with a stop selected: the strip link below 980 px, #open-photos from 980 px", async ({
    page,
  }) => {
    await openMap(page);
    await page.locator("section.latest-pos").getByRole("button", { name: "Show on map" }).click();
    await expect(page.getByRole("region", { name: "Selected stop" })).toContainText("60");
    await expect(page.locator(CANVAS)).toBeFocused();
    await page.keyboard.press("Enter");
    if (isMobile()) {
      await expect(page.locator(`${STRIP} a`)).toBeFocused();
    } else {
      await expect(page.locator("#open-photos")).toBeFocused();
    }
  });
});

// ------------------------------------------------------------------------------------------------------- AC-5

test.describe("map-polish AC-5 nothing is said twice or left empty", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  test("map-polish AC-5 the latest-position card has no 'photos reach sol'; the banner keeps the note", async ({
    page,
  }) => {
    await openMap(page);
    await expect(page.locator("section.latest-pos")).not.toContainText(/photos reach sol/i);
    await expect(page.locator(".banner")).toContainText(/Photos reach sol 2031/);
  });

  test("map-polish AC-5 375 px: the odd 'Updated' tile takes the whole row", async ({ page }) => {
    test.skip(!isMobile(), "specified for 375x812");
    await openMap(page);
    const summary = page.getByRole("region", { name: "Route summary" });
    const tiles = summary.locator(".tile-stat");
    await expect(tiles).toHaveCount(3);
    const s = await rectOf(summary);
    const last = await rectOf(tiles.nth(2));
    await expect(tiles.nth(2)).toContainText("Updated");
    expect(
      last.right - last.left,
      "the last tile is as wide as the summary",
    ).toBeGreaterThanOrEqual(s.right - s.left - 2);
    const first = await rectOf(tiles.nth(0));
    const second = await rectOf(tiles.nth(1));
    expect(Math.abs(first.top - second.top), "the first two share a row").toBeLessThanOrEqual(1);
    expect(last.top, "the last one is under them").toBeGreaterThanOrEqual(first.bottom - 1);
  });
});

// ------------------------------------------------------------------------------------------------------- AC-11

test.describe("map-polish AC-11 the tab title of a rover page", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  for (const path of ["/rovers/nosuch", "/rovers/nosuch/map", "/rovers/nosuch/timeline"]) {
    test(`map-polish AC-11 ${path}: 'Page not found — Sol Index'`, async ({ page }) => {
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1, name: "Rover not found" })).toBeVisible();
      await expect(page).toHaveTitle("Page not found — Sol Index");
    });
  }

  test("map-polish AC-11 known rovers show their display name", async ({ page }) => {
    await page.goto("/rovers/perseverance/map");
    await expect(page.locator(CANVAS)).toBeVisible();
    await expect(page).toHaveTitle("Perseverance route map on Mars — Sol Index");
    await page.goto("/rovers/curiosity?sol=344");
    await expect(page.locator(".photo-grid img").first()).toBeVisible();
    await expect(page).toHaveTitle("Curiosity photos, sol 344 (2026-11-06) — Sol Index");
  });
});

// ------------------------------------------------------------------------------------------------------- axe, overflow

for (const scheme of ["light", "dark"] as const) {
  test.describe(`map-polish axe and layout, ${scheme} theme`, () => {
    test.beforeEach(async ({ page }) => {
      await mockApi(page);
      await page.emulateMedia({ colorScheme: scheme });
    });

    for (const id of ["perseverance", "curiosity"]) {
      test(`map-polish axe /rovers/${id}/map with a selected stop (${scheme}): no serious violations, no sideways scroll, no nested scroll areas`, async ({
        page,
      }) => {
        await openMap(page, `/rovers/${id}/map`);
        await page
          .locator("section.latest-pos")
          .getByRole("button", { name: "Show on map" })
          .click();
        await expect(page.getByRole("region", { name: "Selected stop" })).toContainText("60");
        if (isMobile()) await expect(page.locator(STRIP)).toBeVisible();
        expect(await serious(page)).toEqual([]);
        const o = await horizontalOverflow(page);
        expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
        const nested = await page.evaluate(() =>
          [...document.querySelectorAll<HTMLElement>("main *")]
            .filter((n) => {
              const st = getComputedStyle(n);
              return /(auto|scroll)/.test(st.overflowY) && n.scrollHeight > n.clientHeight + 1;
            })
            .map((n) => n.className || n.tagName),
        );
        expect(nested, "areas that scroll on their own and take the wheel").toEqual([]);
      });
    }

    test(`map-polish axe the map with a sol range (${scheme}): no serious violations`, async ({
      page,
    }) => {
      await openMap(page, "/rovers/perseverance/map?from_sol=20&to_sol=40");
      await expect(
        page.locator(".mp-tools").getByRole("button", { name: "Selected range" }),
      ).toBeVisible();
      expect(await serious(page)).toEqual([]);
      const o = await horizontalOverflow(page);
      expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
    });
  });
}

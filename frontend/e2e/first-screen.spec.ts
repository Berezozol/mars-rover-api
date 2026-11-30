import { expect, test, type Page } from "@playwright/test";
import { horizontalOverflow } from "./helpers";
import {
  mockApi,
  isMobile,
  serious,
  rectOf,
  topOf,
  headerBottom,
  settleFrames,
  pickerButton,
  openFilters,
} from "./first-screen-mock";

// Package 5 of the frontend review (docs/proposals/frontend-first-screen.md): the main object of a screen is visible
// without scrolling. Written against the specification, not against the implementation. The whole API is
// intercepted (page.route); images are replaced by an SVG of the size the photo says it has. Viewports come from the
// projects of playwright.config.ts: `desktop` 1280x800 and `mobile` 375x812. Tests are named `first-screen AC-N`.

// ------------------------------------------------------------------------------------------------------- AC-1

test.describe("first-screen AC-1 the camera list is folded on Search and Stats", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  test("first-screen AC-1 /search: the picker button is folded with 'All cameras'; it opens the list", async ({
    page,
  }) => {
    await page.goto("/search");
    await expect(page.getByTestId("search-form")).toBeVisible();
    if (isMobile()) await openFilters(page, "search-form");
    const toggle = pickerButton(page, "search");
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(page.getByTestId("search-form")).toContainText("All cameras");
    await expect(page.getByRole("button", { name: /^NAV_LEFT_B\b/ })).toHaveCount(0);
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await expect(page.getByRole("button", { name: /^NAV_LEFT_B\b/ }).first()).toBeVisible();
  });

  test("first-screen AC-1 /search: cameras from the address are counted on the button and kept by a submit", async ({
    page,
  }) => {
    await page.goto("/search?rovers=curiosity&camera=MAST_LEFT,MAHLI&sol=344");
    await expect(page.getByTestId("search-form")).toBeVisible();
    if (isMobile()) await openFilters(page, "search-form");
    const toggle = pickerButton(page, "search");
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(toggle).toContainText("2");
    await page.getByTestId("search-submit").click();
    await settleFrames(page);
    expect(decodeURIComponent(new URL(page.url()).search)).toContain("camera=MAST_LEFT,MAHLI");
    await expect(toggle).toContainText("2");
  });

  test("first-screen AC-1 /stats: the picker button is folded; at 1280x800 the summary starts in the first screen", async ({
    page,
  }) => {
    await page.goto("/stats");
    const summary = page.getByTestId("stats-summary");
    await expect(summary).toBeVisible();
    if (isMobile()) await openFilters(page, "stats-form");
    await expect(pickerButton(page, "stats")).toHaveAttribute("aria-expanded", "false");
    await expect(page.getByTestId("stats-form")).toContainText("All cameras");
    if (!isMobile()) {
      const top = await topOf(summary);
      expect(top, "top of [data-testid=stats-summary]").toBeLessThanOrEqual(800);
      expect(top).toBeGreaterThanOrEqual(0);
    }
  });
});

// ------------------------------------------------------------------------------------------------------- AC-2

test.describe("first-screen AC-2 Search scrolls to the results after a submit", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  const resultsHeading = (page: Page) => page.getByRole("heading", { level: 2, name: "Results" });
  /** Waits for the (possibly smooth) scroll to end and checks that the heading is in the first screen. */
  const expectInFirstScreen = async (page: Page) => {
    await expect
      .poll(async () => {
        const t = await topOf(resultsHeading(page));
        const h = await headerBottom(page);
        return t >= h - 0.5 && t <= h + 48;
      })
      .toBe(true);
  };

  test("first-screen AC-2 the button: the Results heading is at the top and has the focus", async ({
    page,
  }) => {
    await page.goto("/search");
    await expect(page.getByTestId("search-results").getByRole("img").first()).toBeVisible();
    await openFilters(page, "search-form");
    await page.getByLabel("From sol").fill("344");
    await page.getByLabel("To sol").fill("344");
    await page.getByTestId("search-submit").click();
    await expect(resultsHeading(page)).toBeFocused();
    await expectInFirstScreen(page);
  });

  test("first-screen AC-2 Enter in a field does the same", async ({ page }) => {
    await page.goto("/search");
    await expect(page.getByTestId("search-results").getByRole("img").first()).toBeVisible();
    await openFilters(page, "search-form");
    await page.getByLabel("From sol").fill("345");
    await page.getByLabel("To sol").fill("345");
    await page.getByLabel("To sol").press("Enter");
    await expect(resultsHeading(page)).toBeFocused();
    await expectInFirstScreen(page);
  });

  test("first-screen AC-2 a first visit by address does not move the focus to the results", async ({
    page,
  }) => {
    await page.goto("/search?sol=344");
    await expect(page.getByTestId("search-results").getByRole("img").first()).toBeVisible();
    await expect(resultsHeading(page)).not.toBeFocused();
  });

  test("first-screen AC-2 Back returns to the saved scroll position, not to the results", async ({
    page,
  }) => {
    await page.goto("/search?sol=344");
    await expect(page.getByTestId("search-results").getByRole("img").first()).toBeVisible();
    await page.evaluate(() => window.scrollTo(0, 300));
    await expect.poll(() => page.evaluate(() => Math.round(window.scrollY))).toBeGreaterThan(100);
    const y = await page.evaluate(() => window.scrollY);
    await page.getByTestId("search-results").locator("a[href^='/photos/']").first().click();
    await expect(page).toHaveURL(/\/photos\/\d+/);
    await page.goBack();
    await expect(page).toHaveURL(/\/search\?sol=344/);
    await expect(page.getByTestId("search-results").getByRole("img").first()).toBeVisible();
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(y - 40);
    await expect(resultsHeading(page)).not.toBeFocused();
  });
});

// ------------------------------------------------------------------------------------------------------- AC-3

const FIRST_TILE = "#results a[href^='/photos/']";

test.describe("first-screen AC-3 Photos filters fold into one line on a phone", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  const bar = (page: Page) => page.locator('.filters-bar[data-testid="photos-filters-summary"]');
  const toggle = (page: Page) => bar(page).locator(".filters-toggle");

  test("first-screen AC-3 375 px: a summary line, the folded toggle and the first tile within 660 px", async ({
    page,
  }) => {
    test.skip(!isMobile(), "the folded form is specified for 375 px");
    await page.goto("/rovers/curiosity?sol=344");
    await expect(page.locator(FIRST_TILE).first()).toBeVisible();
    await expect(bar(page)).toBeVisible();
    await expect(bar(page)).toContainText("Sol 344 · All cameras");
    await expect(toggle(page)).toHaveAttribute("aria-expanded", "false");
    await expect(toggle(page)).toContainText("Filters");
    await expect(page.getByRole("link", { name: "Previous sol" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Next sol" })).toBeVisible();
    // the full form is not on the screen
    await expect(page.getByRole("button", { name: "Latest sol" })).toBeHidden();
    expect(
      await topOf(page.locator(FIRST_TILE).first()),
      "top of the first tile",
    ).toBeLessThanOrEqual(660);
  });

  test("first-screen AC-3 375 px: the toggle shows the number of set filters and unfolds the form", async ({
    page,
  }) => {
    test.skip(!isMobile(), "the folded form is specified for 375 px");
    await page.goto("/rovers/curiosity?sol=344&camera=NAVCAM_LEFT&sample_type=full");
    await expect(page.locator(FIRST_TILE).first()).toBeVisible();
    await expect(toggle(page)).toContainText("2");
    await expect(bar(page)).toContainText("NAVCAM_LEFT");
    await toggle(page).click();
    await expect(toggle(page)).toHaveAttribute("aria-expanded", "true");
    await expect(page.getByRole("button", { name: "Latest sol" })).toBeVisible();
    await toggle(page).click();
    await expect(toggle(page)).toHaveAttribute("aria-expanded", "false");
    await expect(page.getByRole("button", { name: "Latest sol" })).toBeHidden();
  });

  test("first-screen AC-3 375 px: the sol arrows work folded and keep the camera and per_page", async ({
    page,
  }) => {
    test.skip(!isMobile(), "the folded form is specified for 375 px");
    await page.goto("/rovers/curiosity?sol=344&camera=NAVCAM_LEFT&per_page=48");
    await expect(page.locator(FIRST_TILE).first()).toBeVisible();
    await expect(toggle(page)).toHaveAttribute("aria-expanded", "false");
    await page.getByRole("link", { name: "Next sol" }).click();
    await expect(page).toHaveURL(/sol=345/);
    expect(page.url()).toContain("camera=NAVCAM_LEFT");
    expect(page.url()).toContain("per_page=48");
    await expect(toggle(page)).toHaveAttribute("aria-expanded", "false");
    await page.getByRole("link", { name: "Previous sol" }).click();
    await expect(page).toHaveURL(/sol=344/);
    expect(page.url()).toContain("camera=NAVCAM_LEFT");
    expect(page.url()).toContain("per_page=48");
  });

  test("first-screen AC-3 1280 px: the form is unfolded as before", async ({ page }) => {
    test.skip(isMobile(), "the unfolded form is specified for 760 px and wider");
    await page.goto("/rovers/curiosity?sol=344");
    await expect(page.locator(FIRST_TILE).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "Latest sol" })).toBeVisible();
    await expect(page.getByLabel("Earth date (UTC)")).toBeVisible();
    if (await toggle(page).count()) {
      await expect(toggle(page)).not.toHaveAttribute("aria-expanded", "false");
    }
  });
});

test("first-screen AC-4 1280x800: Tab walks the Photos form in the visual order (Sample type right after 'Latest sol', cameras after it)", async ({
  page,
}) => {
  test.skip(isMobile(), "the two-column form is the layout of 760 px and wider");
  await mockApi(page);
  await page.goto("/rovers/curiosity?sol=344");
  await expect(page.locator(FIRST_TILE).first()).toBeVisible();
  const latest = page.getByRole("button", { name: "Latest sol" });
  await expect(latest).toBeVisible();
  await latest.focus();
  const where: string[] = [];
  for (let i = 0; i < 12; i++) {
    await page.keyboard.press("Tab");
    where.push(
      await page.evaluate(() => {
        const el = document.activeElement as HTMLElement | null;
        if (!el) return "none";
        if (el.closest('[aria-labelledby="st-label"]')) return "sample-type";
        if (el.closest('[aria-labelledby="cam-label"]')) return "camera";
        return "other";
      }),
    );
  }
  expect(where[0], `the first stop after 'Latest sol': ${where.join(", ")}`).toBe("sample-type");
  const firstCamera = where.indexOf("camera");
  expect(firstCamera, "a camera chip is reached").toBeGreaterThan(0);
  expect(
    where.lastIndexOf("sample-type"),
    "all Sample type stops come before the cameras",
  ).toBeLessThan(firstCamera);
  // the visual order agrees: Sample type is not below the cameras
  const tops = await page.evaluate(() => ({
    st: document.getElementById("st-label")!.getBoundingClientRect().top,
    cam: document.getElementById("cam-label")!.getBoundingClientRect().top,
  }));
  expect(tops.st).toBeLessThan(tops.cam);
});

test.describe("first-screen AC-9 the focus follows the folding of the Photos filters", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  test("first-screen AC-9 1280 -> 375 px with the focus in the sol field: the focus is on 'Filters'", async ({
    page,
  }) => {
    test.skip(isMobile(), "the window is resized from 1280 to 375 px inside the test");
    await page.goto("/rovers/curiosity?sol=344");
    await expect(page.locator(FIRST_TILE).first()).toBeVisible();
    await page.locator("#sol").focus();
    await page.setViewportSize({ width: 375, height: 812 });
    const toggle = page.locator(
      '.filters-bar[data-testid="photos-filters-summary"] .filters-toggle',
    );
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(toggle).toBeFocused();
  });

  test("first-screen AC-9 the focus outside the form body is not moved", async ({ page }) => {
    test.skip(isMobile(), "the window is resized from 1280 to 375 px inside the test");
    await page.goto("/rovers/curiosity?sol=344");
    await expect(page.locator(FIRST_TILE).first()).toBeVisible();
    await page.locator("#per-page").focus();
    await page.setViewportSize({ width: 375, height: 812 });
    await expect(
      page.locator('.filters-bar[data-testid="photos-filters-summary"] .filters-toggle'),
    ).toHaveAttribute("aria-expanded", "false");
    await expect(page.locator("#per-page")).toBeFocused();
  });
});

// ------------------------------------------------------------------------------------------------------- AC-4

test.describe("first-screen AC-4 the first row of photos is in the first screen; the 3D model is last", () => {
  test("first-screen AC-4 1280x800: the first row of tiles ends within 800 px", async ({
    page,
  }) => {
    test.skip(isMobile(), "specified for 1280x800");
    await mockApi(page);
    await page.goto("/rovers/curiosity?sol=344");
    await expect(page.locator(FIRST_TILE).first()).toBeVisible();
    const boxes = await page.locator(FIRST_TILE).evaluateAll((as) =>
      as.map((a) => {
        const b = a.getBoundingClientRect();
        return { top: Math.round(b.top), bottom: b.bottom };
      }),
    );
    // "Find by" and "Sample type" share one row of the form (what the live data with 10 cameras needed)
    const labelTop = (id: string) =>
      page.locator(`#${id}`).evaluate((n) => Math.round(n.getBoundingClientRect().top));
    expect(
      Math.abs((await labelTop("mode-label")) - (await labelTop("st-label"))),
    ).toBeLessThanOrEqual(4);
    const firstTop = Math.min(...boxes.map((b) => b.top));
    const row = boxes.filter((b) => Math.abs(b.top - firstTop) <= 2);
    expect(row.length, "more than one tile in the first row").toBeGreaterThan(1);
    expect(Math.max(...row.map((b) => b.bottom)), "bottom of the first row").toBeLessThanOrEqual(
      800,
    );
  });

  test("first-screen AC-4 section.rover3d is after the grid and the pager and loads no model before the click", async ({
    page,
  }) => {
    const glb: string[] = [];
    await mockApi(page, glb);
    await page.goto("/rovers/curiosity?sol=344");
    await expect(page.locator(FIRST_TILE).first()).toBeVisible();
    const model = page.locator("section.rover3d");
    await expect(model).toHaveCount(1);
    const order = await page.evaluate(() => {
      const m = document.querySelector("section.rover3d")!;
      const grid = [...document.querySelectorAll("#results a[href^='/photos/']")].at(-1)!;
      const pager = document.querySelector("nav[aria-label='Pagination']");
      const follows = (a: Node, b: Node) => (a.compareDocumentPosition(b) & 4) !== 0;
      return {
        afterGrid: follows(grid, m),
        afterPager: pager ? follows(pager, m) : null,
        modelTop: m.getBoundingClientRect().top + window.scrollY,
        gridBottom: grid.getBoundingClientRect().bottom + window.scrollY,
      };
    });
    expect(order.afterGrid).toBe(true);
    expect(
      order.afterPager,
      "there is a pager (100 photos, 24 per page) and the model is after it",
    ).toBe(true);
    expect(order.modelTop).toBeGreaterThan(order.gridBottom);
    await expect(page.locator("model-viewer")).toHaveCount(0);
    await settleFrames(page);
    expect(glb, "no model file is requested before the button").toEqual([]);
  });
});

// ------------------------------------------------------------------------------------------------------- AC-5, AC-6

test.describe("first-screen AC-5 the route map: canvas first, the latest position once, under it", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  for (const id of ["perseverance", "curiosity"]) {
    test(`first-screen AC-5 /rovers/${id}/map: the canvas starts within 400 px at 1280x800`, async ({
      page,
    }) => {
      test.skip(isMobile(), "specified for 1280x800");
      await page.goto(`/rovers/${id}/map`);
      const canvas = page.getByRole("group", { name: /^Route map\. Use left and right/ });
      await expect(canvas).toBeVisible();
      expect(await topOf(canvas), "top of the map canvas").toBeLessThanOrEqual(400);
    });

    test(`first-screen AC-5 /rovers/${id}/map: one card of the latest position, no 'Latest stop' tile, order under the map`, async ({
      page,
    }) => {
      await page.goto(`/rovers/${id}/map`);
      const canvas = page.getByRole("group", { name: /^Route map\. Use left and right/ });
      await expect(canvas).toBeVisible();
      const latest = page.locator("section.latest-pos");
      await expect(latest).toHaveCount(1);
      await expect(latest).toBeVisible();
      const summary = page.getByRole("region", { name: "Route summary" });
      await expect(summary).toBeVisible();
      await expect(summary).not.toContainText("Latest stop");
      await expect(summary.locator(".tile-stat")).toHaveCount(3);
      const banner = page.locator(".banner");
      await expect(banner).toHaveCount(1);
      const legend = page.locator(".mp-legend");
      await expect(legend).toBeVisible();
      if (id === "perseverance") await expect(legend).toContainText("Sample sealed here");
      const c = await rectOf(canvas);
      expect(
        (await rectOf(legend)).top,
        "the legend is under the top of the canvas",
      ).toBeGreaterThan(c.top);
      const l = await rectOf(latest);
      const b = await rectOf(banner);
      const s = await rectOf(summary);
      expect(l.top, "the card is under the canvas").toBeGreaterThanOrEqual(c.bottom - 1);
      expect(b.top, "the banner is under the card").toBeGreaterThanOrEqual(l.bottom - 1);
      expect(s.top, "the tiles are under the banner").toBeGreaterThanOrEqual(b.bottom - 1);
    });
  }
});

test.describe("first-screen AC-6 'Show on map' leads to the map", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  // Rewritten under map-polish AC-1 (decision 1 of docs/proposals/frontend-map-first-screen-polish.md): the map
  // card (toolbar first) is scrolled to, not the canvas, so the canvas top is 130 px (1280) / 200 px (375) at most
  // and the toolbar is not hidden behind the sticky header. The old limit (0..120 px) hid the toolbar.
  test("first-screen AC-6 the latest stop is selected, the map is in the first screen and has the focus", async ({
    page,
  }) => {
    await page.goto("/rovers/perseverance/map");
    const canvas = page.getByRole("group", { name: /^Route map\. Use left and right/ });
    await expect(canvas).toBeVisible();
    const latest = page.locator("section.latest-pos");
    await expect(latest).toBeVisible();
    // Make the page longer than the screen, so that scrolling the map to the top is physically possible.
    await page.addStyleTag({ content: "main { padding-bottom: 2000px !important; }" });
    expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBeGreaterThan(
      (await topOf(canvas)) + (await page.evaluate(() => window.innerHeight)),
    );
    await latest.getByRole("button", { name: "Show on map" }).click();
    await expect(page.getByRole("region", { name: "Selected stop" })).toContainText("60");
    await expect(canvas).toBeFocused();
    await expect(page.getByTestId("route-map-canvas")).toBeFocused();
    await expect(canvas).toHaveAttribute("tabindex", "0");
    const tools = page.locator(".mp-tools");
    const limit = isMobile() ? 200 : 130;
    await expect
      .poll(async () => {
        const t = (await rectOf(tools)).top;
        const h = await headerBottom(page);
        // the toolbar is just under the sticky header, not behind it, and the canvas follows soon after
        return t >= h - 0.5 && t <= h + 48 && (await topOf(canvas)) <= limit;
      })
      .toBe(true);
  });
});

// ------------------------------------------------------------------------------------------------------- AC-7

test.describe("first-screen AC-7 Newer and Older are in the first screen of a photo", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  for (const [id, shape] of [
    [101, "horizontal"],
    [102, "vertical"],
  ] as const) {
    test(`first-screen AC-7 ${shape} frame (#${id}): nav.seq ends within the screen and the frame is scaled, not cut`, async ({
      page,
    }) => {
      test.skip(isMobile(), "specified for 1280x800");
      await page.goto(`/photos/${id}`);
      const img = page.locator(".stage img").first();
      await expect(img).toBeVisible();
      const seq = page.locator("nav.seq");
      await expect(seq.getByRole("link", { name: /Newer/ })).toBeVisible();
      await expect(seq.getByRole("link", { name: /Older/ })).toBeVisible();
      const s = await rectOf(seq);
      expect(s.bottom, "bottom of nav.seq").toBeLessThanOrEqual(800);
      // the picture has to be loaded to know its box
      await expect.poll(() => img.evaluate((n) => (n as HTMLImageElement).complete)).toBe(true);
      const fit = await img.evaluate((n) => {
        const i = n as HTMLImageElement;
        const b = i.getBoundingClientRect();
        const stage = i.closest(".stage")!.getBoundingClientRect();
        return {
          objectFit: getComputedStyle(i).objectFit,
          ratio: b.width / b.height,
          natural: i.naturalWidth / i.naturalHeight,
          inside: b.left >= stage.left - 1 && b.right <= stage.right + 1,
        };
      });
      expect(
        fit.objectFit === "contain" || Math.abs(fit.ratio - fit.natural) < 0.02,
        `the frame is contained or keeps its proportions (object-fit ${fit.objectFit}, box ${fit.ratio.toFixed(3)}, picture ${fit.natural.toFixed(3)})`,
      ).toBe(true);
      expect(fit.inside, "the picture is inside the stage").toBe(true);
    });
  }

  test("first-screen AC-7 375 px: the order of the blocks is as before (frame, then Newer/Older)", async ({
    page,
  }) => {
    test.skip(!isMobile(), "specified for 375 px");
    await page.goto("/photos/101");
    const stage = page.locator(".stage");
    await expect(stage).toBeVisible();
    const seq = page.locator("nav.seq");
    await expect(seq).toBeVisible();
    const st = await rectOf(stage);
    const sq = await rectOf(seq);
    expect(sq.top, "nav.seq follows the frame").toBeGreaterThanOrEqual(st.bottom - 1);
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
  });
});

// ------------------------------------------------------------------------------------------------------- AC-8

test.describe("first-screen AC-8 the arrow keys step through the photos of a sol", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  test("first-screen AC-8 ArrowRight opens the Older photo, ArrowLeft the Newer one (both as the links do)", async ({
    page,
  }) => {
    const start = "/photos/101?from=%2Frovers%2Fcuriosity%3Fsol%3D344";
    await page.goto(start);
    const older = page.locator("nav.seq a[rel='next']");
    const newer = page.locator("nav.seq a[rel='prev']");
    await expect(older).toBeVisible();
    const olderHref = (await older.getAttribute("href"))!;
    const newerHref = (await newer.getAttribute("href"))!;
    expect(olderHref).toContain("/photos/102?from=");
    expect(newerHref).toContain("/photos/100?from=");
    await page.keyboard.press("ArrowRight");
    await expect
      .poll(() => new URL(page.url()).pathname + new URL(page.url()).search)
      .toBe(olderHref);
    // from the Older photo, Newer leads back
    await expect(page.locator("nav.seq a[rel='prev']")).toHaveAttribute("href", start);
    await page.keyboard.press("ArrowLeft");
    await expect.poll(() => new URL(page.url()).pathname + new URL(page.url()).search).toBe(start);
    await expect(older).toBeVisible();
    await page.keyboard.press("ArrowLeft");
    await expect
      .poll(() => new URL(page.url()).pathname + new URL(page.url()).search)
      .toBe(newerHref);
  });

  test("first-screen AC-8 at the edge of the sol the key does nothing", async ({ page }) => {
    await page.goto("/photos/100");
    await expect(page.locator("nav.seq a[rel='next']")).toBeVisible();
    await expect(page.locator("nav.seq a[rel='prev']")).toHaveCount(0);
    await page.keyboard.press("ArrowLeft");
    await settleFrames(page);
    expect(new URL(page.url()).pathname).toBe("/photos/100");
    await page.goto("/photos/104");
    await expect(page.locator("nav.seq a[rel='prev']")).toBeVisible();
    await page.keyboard.press("ArrowRight");
    await settleFrames(page);
    expect(new URL(page.url()).pathname).toBe("/photos/104");
  });

  test("first-screen AC-8 on a size radio the arrows change the size, not the photo", async ({
    page,
  }) => {
    await page.goto("/photos/101");
    const large = page.getByLabel("Large");
    await large.focus();
    await page.keyboard.press("ArrowRight");
    await settleFrames(page);
    expect(new URL(page.url()).pathname).toBe("/photos/101");
    await expect(page.getByLabel("Full")).toBeChecked();
    await page.keyboard.press("ArrowLeft");
    await settleFrames(page);
    expect(new URL(page.url()).pathname).toBe("/photos/101");
    await expect(page.getByLabel("Large")).toBeChecked();
  });

  test("first-screen AC-8 in a text field, a select, a textarea and a contenteditable the arrows stay local", async ({
    page,
  }) => {
    await page.goto("/photos/101");
    await expect(page.locator("nav.seq a[rel='next']")).toBeVisible();
    for (const html of [
      "<input id='probe' type='text' value='abc'>",
      "<textarea id='probe'>abc</textarea>",
      "<select id='probe'><option>a</option><option>b</option></select>",
      "<div id='probe' contenteditable='true' tabindex='0'>abc</div>",
    ]) {
      await page.evaluate((h) => {
        document.getElementById("probe")?.remove();
        const wrap = document.createElement("div");
        wrap.innerHTML = h;
        document.body.appendChild(wrap.firstElementChild!);
        document.getElementById("probe")!.focus();
      }, html);
      await page.keyboard.press("ArrowRight");
      await page.keyboard.press("ArrowLeft");
      await settleFrames(page);
      expect(new URL(page.url()).pathname, html).toBe("/photos/101");
    }
  });

  test("first-screen AC-8 Ctrl, Alt and Meta with an arrow are left to the browser", async ({
    page,
  }) => {
    await page.goto("/photos/101");
    await expect(page.locator("nav.seq a[rel='next']")).toBeVisible();
    for (const mod of ["Control", "Alt", "Meta"]) {
      await page.keyboard.press(`${mod}+ArrowRight`);
      await page.keyboard.press(`${mod}+ArrowLeft`);
    }
    await settleFrames(page);
    expect(new URL(page.url()).pathname).toBe("/photos/101");
  });
});

// ------------------------------------------------------------------------------------------------------- axe, overflow

for (const scheme of ["light", "dark"] as const) {
  test.describe(`first-screen axe and layout, ${scheme} theme`, () => {
    test.beforeEach(async ({ page }) => {
      await mockApi(page);
      await page.emulateMedia({ colorScheme: scheme });
    });

    const pages: [string, (page: Page) => Promise<void>][] = [
      ["/search", async (p) => void (await expect(p.getByTestId("search-results")).toBeVisible())],
      ["/stats", async (p) => void (await expect(p.getByTestId("stats-summary")).toBeVisible())],
      [
        "/rovers/curiosity?sol=344",
        async (p) => void (await expect(p.locator(FIRST_TILE).first()).toBeVisible()),
      ],
      ["/photos/101", async (p) => void (await expect(p.locator("nav.seq")).toBeVisible())],
      ["/photos/102", async (p) => void (await expect(p.locator("nav.seq")).toBeVisible())],
      [
        "/rovers/perseverance/map",
        async (p) => void (await expect(p.locator("section.latest-pos")).toBeVisible()),
      ],
    ];
    for (const [url, ready] of pages) {
      test(`first-screen axe ${url} (${scheme}): no serious violations, no sideways scroll`, async ({
        page,
      }) => {
        await page.goto(url);
        await ready(page);
        expect(await serious(page)).toEqual([]);
        const o = await horizontalOverflow(page);
        expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
      });
    }

    test(`first-screen axe the unfolded filters of Search and Photos (${scheme})`, async ({
      page,
    }) => {
      await page.goto("/search");
      await expect(page.getByTestId("search-results")).toBeVisible();
      await openFilters(page, "search-form");
      await pickerButton(page, "search").click();
      await expect(page.getByRole("button", { name: /^NAV_LEFT_B\b/ }).first()).toBeVisible();
      expect(await serious(page)).toEqual([]);
      await page.goto("/rovers/curiosity?sol=344&camera=NAVCAM_LEFT");
      await expect(page.locator(FIRST_TILE).first()).toBeVisible();
      if (isMobile()) await page.locator(".filters-bar .filters-toggle").click();
      expect(await serious(page)).toEqual([]);
    });
  });
}

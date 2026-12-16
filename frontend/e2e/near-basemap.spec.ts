import { expect, test, type Page, type Route } from "@playwright/test";
import { CREDIT_BODY, makeManifest, tileFileFor } from "../tests/fixtures/basemap/manifest";
import { farAwayManifest } from "../tests/fixtures/basemap/global";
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

// docs/proposals/near-map-basemap.md, AC-1..AC-6 in a real browser (AC-7, the footer text, is a component test).
// Written from the specification. The whole API and /tiles/** are intercepted; tiles are the committed 512 x 512 WebP
// files of tests/fixtures/basemap. Named `near-basemap AC-N`. Viewports come from the projects of
// playwright.config.ts (`mobile` 375 px, `desktop` 1280 px).

const KEY = "solindex.map.basemap";
const NEAR = "[data-testid=near-mode]";
const CANVAS = `${NEAR} .mp-wrap`;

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

/** The API, the route of `rover` and its basemap (the committed tiles) are intercepted; `manifest: false` is a 404. */
async function setup(page: Page, rover: Rover, manifest = true) {
  await mockApi(page);
  await mockRoute(page, rover, ROUTES[rover]);
  const description = makeManifest(rover);
  await page.route(
    (url) => url.pathname.startsWith("/tiles/"),
    async (route: Route) => {
      const path = new URL(route.request().url()).pathname;
      // The global layer (stage 24) is asked for by the maps; here it holds no tile near the route (and is absent when the rover has no description).
      if (path === "/tiles/mars.json") {
        if (!manifest) return route.fulfill({ status: 404, body: "Not found" });
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(farAwayManifest()),
        });
      }
      if (path === `/tiles/${rover}.json`) {
        if (!manifest) return route.fulfill({ status: 404, body: "Not found" });
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(description),
        });
      }
      const file = tileFileFor(path, rover);
      if (!file) return route.fulfill({ status: 404, body: "Not found" });
      return route.fulfill({ status: 200, contentType: "image/webp", body: file });
    },
  );
}

const layerImages = (page: Page) => page.locator(`${CANVAS} svg g.basemap image`);

/** The mode with a point on the first stop and a radius that keeps the first two stops inside. */
const nearUrl = (rover: Rover, radius = 0.2) => {
  const p = ROUTES[rover][0]!;
  return `/rovers/${rover}/map?near=${p.lat},${p.lon}&radius_km=${radius}`;
};

async function openNear(page: Page, rover: Rover, url = nearUrl(rover), basemap = true) {
  await page.goto(url);
  await expect(page.locator(CANVAS)).toBeVisible();
  if (basemap) await expect(layerImages(page).first()).toBeAttached();
  await page.waitForLoadState("networkidle");
  await settleFrames(page);
}

async function showView(page: Page, view: "Whole route" | "Zoom to circle") {
  await page.locator(`${NEAR} .mp-tools`).getByRole("button", { name: view }).click();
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

/** Screen point of the i-th (negative: from the end) round dot drawn in the path `sel`. */
async function dotPoint(page: Page, sel: string, i: number) {
  const svg = page.locator(`${CANVAS} svg`).first();
  const d = (await svg.locator(sel).getAttribute("d")) ?? "";
  const pts = [...d.matchAll(/M(-?[\d.]+) (-?[\d.]+)h0/g)];
  const m = pts.at(i);
  if (!m) throw new Error(`no dot #${i} in "${d}"`);
  const k = await svg.evaluate((e) => {
    const r = e.getBoundingClientRect();
    const vb = (e as unknown as SVGSVGElement).viewBox.baseVal;
    return { left: r.left, top: r.top, sx: r.width / vb.width, sy: r.height / vb.height };
  });
  return { x: k.left + Number(m[1]) * k.sx, y: k.top + Number(m[2]) * k.sy };
}

const luminance = (rgb: string): number => {
  const [r, g, b] = (rgb.match(/[\d.]+/g) ?? ["0", "0", "0"]).slice(0, 3).map(Number) as [
    number,
    number,
    number,
  ];
  const f = (v: number) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
};

const strokeOf = (page: Page, sel: string) =>
  page
    .locator(`${CANVAS} svg ${sel}`)
    .first()
    .evaluate((e) => {
      const cs = getComputedStyle(e);
      return { stroke: cs.stroke, width: parseFloat(cs.strokeWidth) };
    });

test.describe("near-basemap AC-1 the layer under the map of the mode", () => {
  for (const rover of ROVERS) {
    test(`near-basemap AC-1 ${rover}: tiles are drawn under the grid and the route; the page has no console errors and no failed responses`, async ({
      page,
    }) => {
      const bad: string[] = [];
      page.on("console", (m) => m.type() === "error" && bad.push(m.text()));
      page.on("response", (r) => r.status() >= 400 && bad.push(`${r.status()} ${r.url()}`));
      await setup(page, rover);
      await openNear(page, rover);
      const under = await page.evaluate((canvas) => {
        const svg = document.querySelector(`${canvas} svg`)!;
        const layer = svg.querySelector("g.basemap")!;
        return ["line.g-line", "path.route-base", "path.stops-base", "circle.ring"].map((s) => [
          s,
          !!(
            layer.compareDocumentPosition(svg.querySelector(s)!) & Node.DOCUMENT_POSITION_FOLLOWING
          ),
        ]);
      }, CANVAS);
      for (const [sel, ok] of under) expect(ok, `the layer is under ${sel}`).toBe(true);
      expect(bad).toEqual([]);
    });
  }

  test("near-basemap AC-1 no description (404): a plain map as before, no switch, no credit, no tiles", async ({
    page,
  }) => {
    await setup(page, "curiosity", false);
    await openNear(page, "curiosity", nearUrl("curiosity"), false);
    await expect(page.locator(`${CANVAS} svg path.route-base`)).toHaveCount(1);
    await expect(page.locator(`${CANVAS} svg circle.ring`)).toHaveCount(1);
    await expect(layerImages(page)).toHaveCount(0);
    await expect(page.getByTestId("basemap-toggle")).toHaveCount(0);
    await expect(page.getByTestId("basemap-credit")).toHaveCount(0);
    await expect(page.locator(`${CANVAS} [role=alert]`)).toHaveCount(0);
  });
});

test.describe("near-basemap AC-2 the switch, shared with the route map", () => {
  test("near-basemap AC-2 Tab reaches the switch, Space turns the layer and the credit off and on; the choice is stored; the route map follows it", async ({
    page,
  }) => {
    await setup(page, "curiosity");
    await openNear(page, "curiosity");
    let found = false;
    for (let i = 0; i < 120 && !found; i++) {
      await page.keyboard.press("Tab");
      found = await page.evaluate(
        () => document.activeElement === document.querySelector('[data-testid="basemap-toggle"]'),
      );
    }
    expect(found, "the switch is in the Tab order").toBe(true);
    const box = page.getByRole("checkbox", { name: /basemap/i });
    await expect(box).toBeChecked();
    await page.keyboard.press("Space");
    await expect(box).not.toBeChecked();
    await expect(layerImages(page)).toHaveCount(0);
    await expect(page.getByTestId("basemap-credit")).toHaveCount(0);
    expect(await page.evaluate((k) => localStorage.getItem(k), KEY)).toBe("off");
    // the point and the radius stay
    await expect(page.locator(`${CANVAS} svg circle.ring`)).toHaveCount(1);
    expect(page.url()).toContain("near=");

    // the route map of the same rover is plain too
    await page.goto("/rovers/curiosity/map");
    await expect(page.getByRole("table")).toBeVisible();
    await expect(page.getByRole("checkbox", { name: /basemap/i })).not.toBeChecked();
    await expect(page.locator("g.basemap image")).toHaveCount(0);
    // and back on there: this mode has its layer again
    await page.getByRole("checkbox", { name: /basemap/i }).check();
    await page.goto(nearUrl("curiosity"));
    await expect(layerImages(page).first()).toBeAttached();
    await expect(page.getByRole("checkbox", { name: /basemap/i })).toBeChecked();
  });

  test("near-basemap AC-2 a stored 'off' keeps the layer off from the start and no tile is requested", async ({
    page,
  }) => {
    await page.addInitScript((k) => localStorage.setItem(k, "off"), KEY);
    await setup(page, "curiosity");
    const tiles: string[] = [];
    page.on("request", (r) => r.url().endsWith(".webp") && tiles.push(r.url()));
    await openNear(page, "curiosity", nearUrl("curiosity"), false);
    await expect(page.getByRole("checkbox", { name: /basemap/i })).not.toBeChecked();
    await expect(layerImages(page)).toHaveCount(0);
    expect(tiles).toEqual([]);
  });
});

test.describe("near-basemap AC-3 the credit is plain text and fits the page", () => {
  for (const rover of ROVERS) {
    test(`near-basemap AC-3 ${rover}: the full credit under the map, not a button, not in the Tab order, no ellipsis, no horizontal scroll, clear of the controls`, async ({
      page,
    }) => {
      await setup(page, rover);
      await openNear(page, rover);
      const credit = page.getByTestId("basemap-credit");
      await expect(credit).toBeVisible();
      expect(((await credit.textContent()) ?? "").trim()).toContain(CREDIT_BODY);
      const m = await credit.evaluate((e) => {
        const cs = getComputedStyle(e);
        const r = e.getBoundingClientRect();
        return {
          tag: e.tagName,
          inSvg: !!e.closest("svg"),
          inButton: !!e.closest("button"),
          focusable:
            e.querySelectorAll("a, button, input, [tabindex]").length +
            (e.hasAttribute("tabindex") ? 1 : 0),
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
      expect(m.inSvg).toBe(false);
      expect(m.inButton).toBe(false);
      expect(m.focusable).toBe(0);
      expect(m.ellipsis, "no text-overflow: ellipsis").toBe(false);
      expect(m.scrollWidth).toBeLessThanOrEqual(m.clientWidth);
      expect(m.scrollHeight).toBeLessThanOrEqual(m.clientHeight + 1);
      expect(m.left).toBeGreaterThanOrEqual(0);
      expect(m.right).toBeLessThanOrEqual(m.innerWidth + 0.5);
      const o = await horizontalOverflow(page);
      expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);

      // under the map area, not on it, and clear of the buttons, the scale and the grid labels
      const c = await rectOf(credit);
      const canvas = await rectOf(page.locator(CANVAS));
      expect(c.top).toBeGreaterThanOrEqual(canvas.bottom - 0.5);
      const credBox = (await boxes(page, '[data-testid="basemap-credit"]'))[0]!;
      const others = await boxes(
        page,
        `${NEAR} .mp-tools button, ${NEAR} .mp-legend, ${CANVAS} svg text.g-label, ${CANVAS} svg .scale-text`,
      );
      for (const o2 of others) {
        expect(hit(credBox.box, o2.box), `credit overlaps "${o2.text}"`).toBe(false);
      }

      // Tab never lands on the credit
      for (let i = 0; i < 60; i++) {
        await page.keyboard.press("Tab");
        const on = await page.evaluate(() => {
          const a = document.activeElement;
          return !!a && !!document.querySelector('[data-testid="basemap-credit"]')?.contains(a);
        });
        expect(on, "the credit is in the Tab order").toBe(false);
      }
    });
  }
});

for (const scheme of ["light", "dark"] as const) {
  test.describe(`near-basemap AC-4 ${scheme} theme`, () => {
    test.use({ colorScheme: scheme });

    test(`near-basemap AC-4 ${scheme}: every edge has a light and a dark part, is at least 3 px wider than its line and lies under it; none without the basemap`, async ({
      page,
    }) => {
      await setup(page, "curiosity");
      await openNear(page, "curiosity");
      // hover a stop inside the circle (the one on screen) so that the hover ring is drawn too (a mouse only)
      await page.locator(CANVAS).scrollIntoViewIfNeeded();
      await settleFrames(page);
      if (!isMobile()) {
        const hp = await dotPoint(page, "path.stops-in", -1);
        await page.mouse.move(hp.x, hp.y);
        await expect(page.locator(`${CANVAS} svg .hover-ring`)).toHaveCount(1);
      }

      /** [halo class, class of the line it lies under] */
      const HALOS: [string, string][] = [
        ["route-halo", "route-base"],
        ["route-halo-dots", "stops-base"],
        ["stops-in-halo", "stops-in"],
        ["ring-halo", "ring"],
        ["pin-halo", "pin-dot"],
        ...(isMobile() ? [] : [["hover-ring-halo", "hover-ring"] as [string, string]]),
      ];
      for (const [halo, line] of HALOS) {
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
        const under = await page.evaluate(
          ([h, l, canvas]) => {
            const svg = document.querySelector(`${canvas} svg`)!;
            const ln = svg.querySelector(`.${l}`)!;
            return [...svg.querySelectorAll(`.${h}`)].every(
              (x) => x.compareDocumentPosition(ln) & Node.DOCUMENT_POSITION_FOLLOWING,
            );
          },
          [halo, line, CANVAS],
        );
        expect(under, `${halo} is drawn under ${line}`).toBe(true);
      }

      const withMap = {
        route: await strokeOf(page, ".route-base"),
        ring: await strokeOf(page, ".ring"),
        dots: await strokeOf(page, ".stops-in"),
      };
      await page.getByRole("checkbox", { name: /basemap/i }).uncheck();
      await settleFrames(page);
      await expect(
        page.locator(`${CANVAS} svg [class*="halo-light"], ${CANVAS} svg [class*="halo-dark"]`),
      ).toHaveCount(0);
      // the lines themselves do not change
      expect(await strokeOf(page, ".route-base")).toEqual(withMap.route);
      expect(await strokeOf(page, ".ring")).toEqual(withMap.ring);
      expect(await strokeOf(page, ".stops-in")).toEqual(withMap.dots);
    });

    test(`near-basemap AC-4 ${scheme}: the north arrow and N have an outline of --map-bg painted under the fill; none without the basemap; no serious axe violations`, async ({
      page,
    }) => {
      await setup(page, "curiosity");
      await openNear(page, "curiosity");
      const read = () =>
        page.evaluate((canvas) => {
          const svg = document.querySelector(`${canvas} svg`)!;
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
        }, CANVAS);
      const on = await read();
      for (const part of [on.n, on.arrow]) {
        expect(part.stroke).toBe(on.bg);
        expect(part.order).toMatch(/^stroke/);
        expect(part.width).toBeGreaterThan(0);
      }
      expect(await serious(page)).toEqual([]);
      await page.getByRole("checkbox", { name: /basemap/i }).uncheck();
      await settleFrames(page);
      const off = await read();
      for (const part of [off.n, off.arrow]) {
        expect(part.stroke, "as before: no outline").toBe("none");
        expect(part.order).toBe("normal");
      }
      expect(await serious(page)).toEqual([]);
    });
  });
}

test.describe("near-basemap AC-5 the scale and the arrow never lie on grid labels", () => {
  for (const rover of ROVERS) {
    for (const view of ["initial", "Whole route", "Zoom to circle"] as const) {
      for (const basemap of [true, false]) {
        test(`near-basemap AC-5 ${rover}, ${view}, basemap ${basemap ? "on" : "off"}`, async ({
          page,
        }) => {
          await setup(page, rover);
          if (!basemap) await page.addInitScript((k) => localStorage.setItem(k, "off"), KEY);
          await openNear(page, rover, nearUrl(rover), basemap);
          if (view !== "initial") await showView(page, view);
          const scale = await boxes(page, `${CANVAS} svg .scale-text, ${CANVAS} svg .scale-line`);
          expect(scale.length, "scale text and bar are drawn").toBeGreaterThanOrEqual(2);
          const north = await boxes(page, `${CANVAS} svg text.north`);
          expect(north.length, "the N is drawn").toBeGreaterThan(0);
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

test.describe("near-basemap AC-6 wheel zoom needs an active map", () => {
  const routeD = (page: Page) => page.locator(`${CANVAS} svg path.route-base`).getAttribute("d");
  const scrollY = (page: Page) => page.evaluate(() => window.scrollY);
  const width = async (page: Page) => Number(await layerImages(page).first().getAttribute("width"));
  /** The pointer goes to the middle of the map (a stop lies there; the click only moves the point onto it). */
  async function overMap(page: Page) {
    const r = await rectOf(page.locator(CANVAS));
    const x = (r.left + r.right) / 2;
    const y = Math.min((r.top + r.bottom) / 2, 600);
    await page.mouse.move(x, y);
    return { x, y };
  }

  test.beforeEach(async ({ page }) => {
    await setup(page, "curiosity");
    await openNear(page, "curiosity");
    // the page must be able to scroll for "the wheel scrolls the page" to be observable
    await page.addStyleTag({ content: "main { padding-bottom: 2000px !important; }" });
    await page.locator(CANVAS).scrollIntoViewIfNeeded();
    await settleFrames(page);
  });

  test("near-basemap AC-6 inactive: the plain wheel scrolls the page and does not change the scale", async ({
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

  test("near-basemap AC-6 after a click the plain wheel zooms around the cursor, up is closer, the page stays; a click outside gives the wheel back to the page", async ({
    page,
  }) => {
    test.skip(isMobile(), "no wheel on a phone");
    const { x, y } = await overMap(page);
    await page.mouse.click(x + 1, y + 1);
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "true");
    const w0 = await width(page);
    const d0 = await routeD(page);
    const y0 = await scrollY(page);
    await page.mouse.wheel(0, -300);
    await expect.poll(() => routeD(page)).not.toBe(d0);
    await settleFrames(page);
    expect(await width(page)).toBeGreaterThan(w0);
    expect(await scrollY(page), "the page did not scroll").toBe(y0);
    await page.getByRole("heading", { level: 1 }).click();
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "false");
    await page.mouse.move(x, y);
    const d1 = await routeD(page);
    const y1 = await scrollY(page);
    await page.mouse.wheel(0, 300);
    await expect.poll(() => scrollY(page)).toBeGreaterThan(y1);
    expect(await routeD(page)).toBe(d1);
  });

  test("near-basemap AC-6 a click on an empty spot of the map places the point and activates the map in one go", async ({
    page,
  }) => {
    test.skip(isMobile(), "mouse only");
    await page.getByRole("button", { name: "Clear" }).click();
    await expect.poll(() => new URL(page.url()).searchParams.get("near")).toBe("");
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "false");
    const r = await rectOf(page.locator(CANVAS));
    const win = await page.evaluate(() => window.innerHeight);
    // the lower left corner of the map: far from every stop
    await page.mouse.click(r.left + 20, Math.min(r.bottom - 20, win - 10));
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "true");
    await expect
      .poll(() => new URL(page.url()).searchParams.get("near"))
      .toMatch(/^-?[\d.]+,-?[\d.]+$/);
    await expect(page.locator(`${CANVAS} svg circle.ring`)).toHaveCount(1);
  });

  test("near-basemap AC-6 Tab reaches the map and activates it, Tab away deactivates it", async ({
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

  test("near-basemap AC-6 Ctrl + wheel zooms even when the map is inactive", async ({ page }) => {
    test.skip(isMobile(), "no wheel on a phone");
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "false");
    await overMap(page);
    const d0 = await routeD(page);
    await page.keyboard.down("Control");
    await page.mouse.wheel(0, -300);
    await page.keyboard.up("Control");
    await expect.poll(() => routeD(page)).not.toBe(d0);
  });

  test("near-basemap AC-6 a tap on the map activates it (phone)", async ({ page }) => {
    test.skip(!isMobile(), "touch only");
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "false");
    const p = await dotPoint(page, "path.stops-in", -1);
    await page.touchscreen.tap(p.x, p.y);
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "true");
  });

  test("near-basemap AC-6 a wheel with deltaY 0 changes nothing; ten tiny wheel events zoom moderately", async ({
    page,
  }) => {
    test.skip(isMobile(), "no wheel on a phone");
    const { x, y } = await overMap(page);
    await page.mouse.click(x + 1, y + 1);
    await expect(page.locator(CANVAS)).toHaveAttribute("data-active", "true");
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
    const w0 = await width(page);
    const d0 = await routeD(page);
    expect(await fire(0, 1), "deltaY 0 is not prevented").toBe(0);
    await settleFrames(page);
    expect(await width(page)).toBe(w0);
    expect(await routeD(page)).toBe(d0);
    await fire(-4, 10);
    await settleFrames(page);
    const ratio = (await width(page)) / w0;
    expect(ratio).toBeGreaterThan(1);
    expect(ratio, "far less than ten full 1.25 steps").toBeLessThan(1.3);
  });

  test("near-basemap AC-6 the point under the cursor stays under the cursor while zooming", async ({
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

  test("near-basemap AC-6 the footer hint tells to click the map and scroll", async ({ page }) => {
    await expect(page.locator(`${NEAR} .mp-foot`)).toContainText(
      "Drag to pan; click the map, then scroll to zoom.",
    );
  });
});

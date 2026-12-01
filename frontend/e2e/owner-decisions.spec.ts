import { expect, test, type Page, type Route } from "@playwright/test";
import { radiationResponse } from "../tests/fixtures/radiation";
import { horizontalOverflow } from "./helpers";
import { isMobile, json, list, mockApi, photo, serious, settleFrames } from "./first-screen-mock";

// owner-2-7 (docs/proposals/frontend-owner-decisions-2-7.md), AC-1, AC-3, AC-4 and AC-7 in a real browser, both themes
// and both viewports of playwright.config.ts (`desktop` 1280x800, `mobile` 375x812). The whole API is intercepted
// (page.route; first-screen-mock.ts has the volumes of the live site). AC-2 is a component test, AC-5/AC-6 unit tests.
// Tests are named `owner-2-7 AC-N`.

const TOKEN = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_AbCde";

// ------------------------------------------------------------------------------------------------------- AC-1

/** Perseverance with explicit frame sizes: a vertical one (102), a very wide one (103), a normal one (104). */
const PER_PHOTOS = [
  photo(102, "perseverance", 2031),
  photo(103, "perseverance", 2031),
  photo(104, "perseverance", 2031),
].map((p) => ({
  ...p,
  ...(p.id === 102
    ? { width: 1200, height: 1600 }
    : p.id === 103
      ? { width: 3000, height: 1000 }
      : { width: 1600, height: 1200 }),
}));

interface TileBox {
  w: number;
  h: number;
  top: number;
  bottom: number;
  fit: string;
  bg: string;
  imgW: number;
  imgH: number;
}

async function tileBoxes(page: Page, selector: string): Promise<TileBox[]> {
  // images are the SVGs of the mock: wait until every one of them is decoded
  await page.waitForFunction((sel) => {
    const imgs = [...document.querySelectorAll<HTMLImageElement>(`${sel} img`)];
    for (const i of imgs) i.loading = "eager"; // lazy tiles below the fold; the layout does not depend on it
    for (const i of imgs) i.loading = "eager"; // lazy tiles below the fold; layout does not depend on it
    return imgs.length > 0 && imgs.every((i) => i.complete && i.naturalWidth > 0);
  }, selector);
  return page.locator(selector).evaluateAll((els) =>
    els.map((el) => {
      const r = el.getBoundingClientRect();
      const img = el.querySelector("img")!;
      const ir = img.getBoundingClientRect();
      return {
        w: r.width,
        h: r.height,
        top: r.top + window.scrollY,
        bottom: r.bottom + window.scrollY,
        fit: getComputedStyle(img).objectFit,
        bg: getComputedStyle(el).backgroundColor,
        imgW: ir.width,
        imgH: ir.height,
      };
    }),
  );
}

function expectUniform(boxes: TileBox[]) {
  expect(boxes.length).toBeGreaterThan(0);
  for (const b of boxes) {
    expect(Math.abs((b.w * 3) / 4 - b.h), `tile ${b.w}x${b.h} is 4:3 (+-1 px)`).toBeLessThanOrEqual(
      1,
    );
    expect(b.fit).toBe("contain");
    expect(b.bg, "neutral background of the tile").not.toBe("rgba(0, 0, 0, 0)");
    expect(b.imgW).toBeLessThanOrEqual(b.w + 1);
    expect(b.imgH).toBeLessThanOrEqual(b.h + 1);
  }
}

test.describe("owner-2-7 AC-1 uniform 4:3 tiles", () => {
  test.beforeEach(async ({ page }) => {
    await mockApi(page);
    await page.route("**/api/v2/rovers/perseverance/photos*", (r) =>
      json(r, list(PER_PHOTOS, 3, 1, 24)),
    );
  });

  test("owner-2-7 AC-1 Perseverance (explicit width/height, tall and wide frames): every tile is 4:3", async ({
    page,
  }) => {
    await page.goto("/rovers/perseverance?sol=2031");
    const boxes = await tileBoxes(page, "#results .thumb");
    expect(boxes).toHaveLength(3);
    expectUniform(boxes);
    expect(new Set(boxes.map((b) => Math.round(b.w))).size, "same width").toBe(1);
    const hs = boxes.map((b) => b.h);
    expect(Math.max(...hs) - Math.min(...hs), `heights ${hs.join(", ")}`).toBeLessThanOrEqual(1);
  });

  test("owner-2-7 AC-1 Curiosity sol 344 (null sizes): 4:3, and the first row ends within 800 px at 1280", async ({
    page,
  }) => {
    await page.goto("/rovers/curiosity?sol=344");
    const boxes = await tileBoxes(page, "#results .thumb");
    expectUniform(boxes);
    if (!isMobile()) {
      const firstTop = boxes[0]!.top;
      const row = boxes.filter((b) => Math.abs(b.top - firstTop) < 2);
      expect(Math.max(...row.map((b) => b.bottom)), "bottom of the first row").toBeLessThanOrEqual(
        800,
      );
    }
  });

  test("owner-2-7 AC-1 Search tiles are 4:3", async ({ page }) => {
    await page.goto("/search?rovers=curiosity&sol=344");
    expectUniform(await tileBoxes(page, '[data-testid="search-results"] .thumb'));
  });

  test("owner-2-7 AC-1 'Photos near a point' tiles are 4:3", async ({ page }) => {
    await page.goto("/rovers/curiosity/map?near=18.002,77.004&radius_km=2");
    expectUniform(await tileBoxes(page, '[data-testid="near-mode"] .thumb'));
  });

  test("owner-2-7 AC-1 the photo page shows the frame in its own proportions", async ({ page }) => {
    await page.goto("/photos/102"); // a vertical frame, 1200x1600
    const img = page.getByRole("img", { name: /frame from/i }).first();
    await expect(img).toBeVisible();
    await page.waitForFunction(() => {
      const i = document.querySelector<HTMLImageElement>("main img[alt*='frame from']");
      return !!i && i.complete && i.naturalWidth > 0;
    });
    const box = await img.boundingBox();
    expect(box).not.toBeNull();
    expect(Math.abs(box!.width / box!.height - 0.75), "1200x1600 stays vertical").toBeLessThan(
      0.03,
    );
  });
});

// ------------------------------------------------------------------------------------------------------- AC-3

test.describe("owner-2-7 AC-3 one collapsed 'API' hint", () => {
  test.beforeEach(async ({ page }) => mockApi(page));

  const screens: [string, RegExp][] = [
    ["/rovers/curiosity?sol=344", /GET \/api\/v2\/rovers\/curiosity\/photos/],
    ["/search", /GET \/api\/v2\/photos/],
    ["/stats", /GET \/api\/v2\/photos\/stats/],
    ["/rovers/perseverance/map", /GET \/api\/v2\/rovers\/perseverance\/(traverse|location)/],
    ["/rovers/curiosity/map?near=18.002,77.004&radius_km=2", /GET \/api\/v2\/photos/],
    ["/photos/101", /GET \/api\/v2\/photos\/101/],
  ];
  for (const [url, line] of screens) {
    test(`owner-2-7 AC-3 ${url}: a closed "API" summary, opened and closed from the keyboard`, async ({
      page,
    }) => {
      await page.goto(url);
      const hint = page.locator("details.api-hint");
      await expect(hint).toHaveCount(1);
      await expect(page.locator(".api-line")).toHaveCount(0);
      await expect(hint).not.toHaveAttribute("open", /.*/);
      const summary = hint.locator("summary");
      await expect(summary).toHaveText("API");
      await expect(hint.locator("code").first()).toBeHidden();
      await summary.focus();
      await page.keyboard.press("Enter");
      await expect(hint).toHaveAttribute("open", "");
      await expect(hint.locator("code").first()).toBeVisible();
      await expect(hint).toContainText(line);
      await page.keyboard.press("Enter");
      await expect(hint.locator("code").first()).toBeHidden();
    });
  }

  for (const path of ["/keys", "/keys/manage", "/keys/delete", `/keys/confirm#token=${TOKEN}`]) {
    test(`owner-2-7 AC-3 ${path.split("#")[0]}: no API lines at all`, async ({ page }) => {
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await expect(page.locator(".api-line, details.api-hint")).toHaveCount(0);
      await expect(page.locator("body")).not.toContainText(/API: (GET|POST)/);
      await expect(page.locator("body")).not.toContainText(/\/api\/v2\/account\/deletion/);
    });
  }

  test("owner-2-7 AC-3 an empty state has no address in it", async ({ page }) => {
    await page.route("**/api/v2/rovers/curiosity/photos*", (r) => json(r, list([], 0, 1, 24)));
    await page.goto("/rovers/curiosity?sol=344");
    await expect(page.locator(".empty").first()).toBeVisible();
    await expect(page.locator(".api-line")).toHaveCount(0);
    await expect(page.locator("[role=status], [role=alert], .empty")).not.toContainText("/api/v2");
  });
});

// ------------------------------------------------------------------------------------------------------- AC-4

interface Stripe {
  selector: string;
  index: number;
  width: number;
  style: string;
  left: string;
  others: string[];
  shadow: string;
}

/** Every element of the selectors with a left stripe: a 3+ px left border of its own colour, or an inset side shadow. */
async function stripesOf(
  page: Page,
  selectors: string[],
): Promise<{ found: Record<string, number>; stripes: Stripe[] }> {
  return page.evaluate((sels) => {
    const found: Record<string, number> = {};
    const stripes: Stripe[] = [];
    for (const selector of sels) {
      const els = [...document.querySelectorAll(selector)];
      found[selector] = els.length;
      els.forEach((el, index) => {
        const cs = getComputedStyle(el);
        const width = parseFloat(cs.borderLeftWidth);
        const left = cs.borderLeftColor;
        const others = [cs.borderTopColor, cs.borderRightColor, cs.borderBottomColor];
        const ownColour = others.some((c) => c !== left);
        const shadowX = /inset/.test(cs.boxShadow)
          ? cs.boxShadow.match(/(-?\d+(\.\d+)?)px/)?.[1]
          : undefined;
        const asStripe =
          (width >= 3 && cs.borderLeftStyle !== "none" && ownColour) ||
          (shadowX !== undefined && Math.abs(Number(shadowX)) >= 3);
        if (asStripe) {
          stripes.push({
            selector,
            index,
            width,
            style: cs.borderLeftStyle,
            left,
            others,
            shadow: cs.boxShadow,
          });
        }
      });
    }
    return { found, stripes };
  }, selectors);
}

const SAMPLE_AT_STOP = (n: number, match: string) => ({
  number: n,
  name: `Sample ${n}`,
  feature_name: null,
  sampling_location: "Jezero",
  status: "on_rover",
  current_location: "On the rover",
  sample_type: "rock_core",
  sample_type_label: "Rock core",
  rock_type: null,
  sealed_on: "2021-08-06",
  sol: 20,
  height_cm: null,
  height_note: null,
  dossier_url: null,
  total_photos: 5,
  location: { sol: 20, site: 2, drive: 4, lat: 18.001, lon: 77.002, elev_geoid: -2500, match },
});

const radItems = Array.from({ length: 80 }, (_, i) => ({
  sol: i + 10,
  earth_date: "2017-03-26",
  dose_b_ugy_day: { mean: 226.5, min: 205.3, max: 248.9 },
  dose_e_ugy_day: { mean: 212.1, min: 190.4, max: 236.1 },
  count_rate_b_per_s: 9.4,
  coverage: 0.86,
  observations: { used: 84, dropped_qc: 5, dropped_low_rate: 0, dropped_invalid: 0 },
  timing_caveat: false,
  source: { file: "DATA/x.TXT", link: "https://pds-ppi.igpp.ucla.edu/data/x.TXT" },
}));

for (const scheme of ["light", "dark"] as const) {
  test.describe(`owner-2-7 AC-4 no left stripes, ${scheme} theme`, () => {
    test.beforeEach(async ({ page }) => {
      await mockApi(page);
      await page.emulateMedia({ colorScheme: scheme });
    });

    test("owner-2-7 AC-4 the map: the latest-position card and the sample cards", async ({
      page,
    }) => {
      await page.route("**/api/v2/rovers/perseverance/samples", (r) =>
        json(r, {
          rover: "perseverance",
          source_url: "https://science.nasa.gov/mission/mars-2020-perseverance/mars-rock-samples/",
          source_updated_at: null,
          updated_at: null,
          items: [SAMPLE_AT_STOP(1, "exact"), SAMPLE_AT_STOP(2, "by_sol")],
        }),
      );
      await page.goto("/rovers/perseverance/map?sol=20&site=2&drive=4");
      await expect(page.locator("section.latest-pos")).toBeVisible();
      await expect(page.locator(".smp-card")).toHaveCount(2);
      const { found, stripes } = await stripesOf(page, [
        ".latest-pos",
        ".smp-card",
        ".smp-card-apx",
        ".note.warn",
      ]);
      expect(found[".smp-card-apx"]).toBe(1);
      expect(stripes).toEqual([]);
      // the approximate probe stays distinguishable from the exact one
      const looks = await page.evaluate(() => {
        const pick = (sel: string) => {
          const cs = getComputedStyle(document.querySelector(sel)!);
          return [cs.borderTopStyle, cs.borderTopColor, cs.borderTopWidth, cs.backgroundColor].join(
            "|",
          );
        };
        return { exact: pick(".smp-card:not(.smp-card-apx)"), apx: pick(".smp-card-apx") };
      });
      expect(looks.apx).not.toBe(looks.exact);
      expect(await serious(page)).toEqual([]);
    });

    test("owner-2-7 AC-4 the filter panels and warnings of Search", async ({ page }) => {
      await page.goto("/search?rovers=curiosity&camera=MAST_LEFT"); // a camera without a sol: the warning note
      await expect(page.getByTestId("search-form")).toBeVisible();
      if (isMobile()) await page.locator(".filters-bar .filters-toggle").click();
      await expect(page.locator(".note.warn").first()).toBeVisible();
      const { found, stripes } = await stripesOf(page, [".filters-panel .note", ".note.warn"]);
      expect(found[".note.warn"]).toBeGreaterThan(0);
      expect(stripes).toEqual([]);
      expect(await serious(page)).toEqual([]);
    });

    test("owner-2-7 AC-4 the Data page: the Samples source card", async ({ page }) => {
      await page.route("**/api/v2/rovers/perseverance/samples", (r) =>
        json(r, {
          rover: "perseverance",
          source_url: "https://science.nasa.gov/mission/mars-2020-perseverance/mars-rock-samples/",
          source_updated_at: null,
          updated_at: null,
          items: [SAMPLE_AT_STOP(1, "exact")],
        }),
      );
      await page.goto("/rovers/perseverance/samples");
      await expect(page.locator(".source")).toBeVisible();
      const { stripes } = await stripesOf(page, [".source"]);
      expect(stripes).toEqual([]);
    });

    test("owner-2-7 axe the Samples page: no serious violations", async ({ page }) => {
      await page.route("**/api/v2/rovers/perseverance/samples", (r) =>
        json(r, {
          rover: "perseverance",
          source_url: "https://science.nasa.gov/mission/mars-2020-perseverance/mars-rock-samples/",
          source_updated_at: null,
          updated_at: null,
          items: [SAMPLE_AT_STOP(1, "exact")],
        }),
      );
      await page.goto("/rovers/perseverance/samples");
      await expect(page.locator(".source")).toBeVisible();
      expect(await serious(page)).toEqual([]);
    });

    test("owner-2-7 AC-4 the sol table: the highlighted row", async ({ page }) => {
      await page.route("**/api/v2/rovers/curiosity/radiation*", (r) =>
        json(r, radiationResponse(radItems)),
      );
      await page.goto("/data/radiation");
      const jump = page.getByLabel("Jump to sol");
      await expect(jump).toBeVisible();
      await jump.fill("40");
      await jump.press("Enter");
      await expect(page.locator("table.sol-table tr.hl")).toHaveCount(1);
      const { stripes } = await stripesOf(page, [
        "table.sol-table tr.hl th",
        "table.sol-table tr.hl td",
        "table.sol-table tr.hl",
      ]);
      expect(stripes).toEqual([]);
      expect(await serious(page)).toEqual([]);
    });
  });
}

// ------------------------------------------------------------------------------------------------------- AC-7

const MASK = "u***@example.org";

interface Seen {
  previewBodies: string[];
  confirmBodies: string[];
  urls: string[];
  referers: string[];
}

async function mockDeletion(
  page: Page,
  preview: (r: Route) => Promise<void> | void,
): Promise<Seen> {
  const seen: Seen = { previewBodies: [], confirmBodies: [], urls: [], referers: [] };
  page.on("request", (req) => {
    seen.urls.push(req.url());
    const ref = req.headers()["referer"];
    if (ref) seen.referers.push(ref);
  });
  await page.route("**/api/v2/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (path === "/api/v2/rovers") return json(route, { items: [] });
    if (req.method() === "POST" && path === "/api/v2/account/deletion-preview") {
      seen.previewBodies.push(req.postData() ?? "");
      return preview(route);
    }
    if (req.method() === "POST" && path === "/api/v2/account/deletion-confirm") {
      seen.confirmBodies.push(req.postData() ?? "");
      return route.fulfill({ status: 204 });
    }
    return json(route, { error: { code: "not_found", message: "Not found", details: null } }, 404);
  });
  return seen;
}

const apiErr = (route: Route, status: number, code: string) =>
  json(route, { error: { code, message: code, details: null } }, status);

test.describe("owner-2-7 AC-7 the masked address before the delete button", () => {
  test("owner-2-7 AC-7 the mask is shown next to the button; the token is never in an address; confirm only on the press", async ({
    page,
  }) => {
    const seen = await mockDeletion(page, (r) => json(r, { email_masked: MASK }));
    await page.goto(`/keys/delete#token=${TOKEN}`);
    const mask = page.getByTestId("deletion-mask");
    await expect(mask).toContainText(MASK);
    const button = page.getByRole("button", { name: /yes, delete my data/i });
    await expect(button).toBeEnabled();
    // next to the button: the same card
    const sameCard = await page.evaluate(
      () =>
        document.querySelector("[data-testid=deletion-mask]")!.closest("section") ===
        [...document.querySelectorAll("button")]
          .find((b) => /yes, delete/i.test(b.textContent ?? ""))!
          .closest("section"),
    );
    expect(sameCard).toBe(true);

    expect(seen.previewBodies).toEqual([JSON.stringify({ token: TOKEN })]);
    expect(seen.confirmBodies, "nothing is deleted before the press").toEqual([]);
    expect(page.url()).not.toContain(TOKEN);
    expect(new URL(page.url()).hash).toBe("");
    for (const u of seen.urls) expect(u, "a request address").not.toContain(TOKEN);
    for (const r of seen.referers) expect(r, "a Referer").not.toContain(TOKEN);
    const history = await page.evaluate(() =>
      JSON.stringify([
        location.href,
        document.referrer,
        performance.getEntriesByType("resource").map((e) => e.name),
      ]),
    );
    expect(history).not.toContain(TOKEN);
    const storage = await page.evaluate(() =>
      JSON.stringify([{ ...sessionStorage }, { ...localStorage }]),
    );
    expect(storage).not.toContain(TOKEN);

    await button.click();
    await expect(page.getByText(/your data has been deleted/i)).toBeVisible();
    expect(seen.confirmBodies).toEqual([JSON.stringify({ token: TOKEN })]);
    expect(seen.previewBodies).toHaveLength(1);
    for (const u of seen.urls) expect(u).not.toContain(TOKEN);
  });

  test("owner-2-7 AC-7 400 invalid_token: the stale-link state and no button", async ({ page }) => {
    const seen = await mockDeletion(page, (r) => apiErr(r, 400, "invalid_token"));
    await page.goto(`/keys/delete#token=${TOKEN}`);
    await expect(page.getByText(/expired or was already used/i)).toBeVisible();
    await expect(page.getByRole("button", { name: /yes, delete my data/i })).toHaveCount(0);
    expect(seen.confirmBodies).toEqual([]);
  });

  test("owner-2-7 AC-7 a failed check (500): the button works and the note says so without a code", async ({
    page,
  }) => {
    const seen = await mockDeletion(page, (r) => apiErr(r, 500, "internal_error"));
    await page.goto(`/keys/delete#token=${TOKEN}`);
    await expect(page.getByText(/couldn.t check the address for this link/i)).toBeVisible();
    await expect(page.getByTestId("deletion-mask")).toHaveCount(0);
    await expect(page.locator("body")).not.toContainText("internal_error");
    await page.getByRole("button", { name: /yes, delete my data/i }).click();
    await expect(page.getByText(/your data has been deleted/i)).toBeVisible();
    expect(seen.confirmBodies).toHaveLength(1);
  });

  test("owner-2-7 AC-7 while the check runs the button is not available", async ({ page }) => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const seen = await mockDeletion(page, async (r) => {
      await gate;
      await json(r, { email_masked: MASK });
    });
    await page.goto(`/keys/delete#token=${TOKEN}`);
    await expect.poll(() => seen.previewBodies.length).toBe(1);
    const b = page.getByRole("button", { name: /yes, delete my data/i });
    if ((await b.count()) > 0) await expect(b).toBeDisabled();
    expect(seen.confirmBodies).toEqual([]);
    release();
    await expect(page.getByTestId("deletion-mask")).toContainText(MASK);
    await expect(b).toBeEnabled();
  });
});

// ------------------------------------------------------------------------------------------------------- axe

for (const scheme of ["light", "dark"] as const) {
  test.describe(`owner-2-7 axe and layout, ${scheme} theme`, () => {
    test.beforeEach(async ({ page }) => page.emulateMedia({ colorScheme: scheme }));

    test(`owner-2-7 axe /keys/delete#token with the mask (${scheme}): no serious violations, no sideways scroll`, async ({
      page,
    }) => {
      await mockDeletion(page, (r) => json(r, { email_masked: MASK }));
      await page.goto(`/keys/delete#token=${TOKEN}`);
      await expect(page.getByTestId("deletion-mask")).toBeVisible();
      expect(await serious(page)).toEqual([]);
      const o = await horizontalOverflow(page);
      expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
    });

    for (const url of [
      "/rovers/curiosity?sol=344",
      "/search",
      "/stats",
      "/rovers/perseverance/map",
    ]) {
      test(`owner-2-7 axe ${url} with the open API hint (${scheme})`, async ({ page }) => {
        await mockApi(page);
        await page.goto(url);
        const hint = page.locator("details.api-hint");
        await expect(hint).toHaveCount(1);
        await hint.locator("summary").click();
        await settleFrames(page);
        expect(await serious(page)).toEqual([]);
        const o = await horizontalOverflow(page);
        expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
      });
    }
  });
}

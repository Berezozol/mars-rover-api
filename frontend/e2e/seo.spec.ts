import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { watchPage } from "./helpers";

// Search visibility, release 1 (docs/proposals/search-visibility.md): AC-13, AC-14, AC-15 and the
// browser side of AC-16. Runs against the real server with a built `frontend/dist`
// (E2E_BASE_URL=http://localhost:8010). Other hosts (photos, 3D models) are never contacted.

/** The policy of the interface pages, as production sends it. */
const CSP = (() => {
  const caddyfile = readFileSync(
    resolve(import.meta.dirname, "../../deploy/vps/Caddyfile"),
    "utf8",
  );
  const found = /\?Content-Security-Policy "(default-src 'self'; script-src 'self' [^"]+)"/.exec(
    caddyfile,
  );
  if (!found) throw new Error("no interface CSP in deploy/vps/Caddyfile");
  return found[1]!;
})();

const PICTURE =
  "<svg xmlns='http://www.w3.org/2000/svg' width='1600' height='1200'><rect width='1600' height='1200' fill='#888'/></svg>";

async function stayLocal(page: Page, baseURL: string): Promise<void> {
  const own = new URL(baseURL).host;
  await page.route(
    (url) => url.protocol.startsWith("http") && url.host !== own,
    (r) => r.fulfill({ status: 200, contentType: "image/svg+xml", body: PICTURE }),
  );
}

/** Adds the production policy to every document and records what it blocks. */
async function enforceCsp(page: Page): Promise<void> {
  await page.route("**/*", async (route) => {
    if (route.request().resourceType() !== "document") return route.fallback();
    const response = await route.fetch();
    return route.fulfill({
      response,
      headers: { ...response.headers(), "content-security-policy": CSP },
    });
  });
  await page.addInitScript(() => {
    const seen: string[] = [];
    (window as unknown as { __csp: string[] }).__csp = seen;
    document.addEventListener("securitypolicyviolation", (e) =>
      seen.push(`${e.violatedDirective} ${e.blockedURI}`),
    );
  });
}

interface ServerPage {
  title: string;
  description: string | null;
  canonical: string | null;
  robots: string | null;
  h1: string[];
  lead: string[];
}

const headOf = (page: Page) =>
  page.evaluate(() => {
    const attr = (selector: string, name: string) =>
      document.head.querySelector(selector)?.getAttribute(name) ?? null;
    return {
      title: document.title,
      description: attr('meta[name="description"]', "content"),
      canonical: attr('link[rel="canonical"]', "href"),
      robots: attr('meta[name="robots"]', "content"),
    };
  });

/** What a robot gets: the head and the server's block of the HTML, without running scripts. */
async function serverPage(
  page: Page,
  request: APIRequestContext,
  path: string,
): Promise<ServerPage> {
  const response = await request.get(path);
  expect(response.status(), path).toBe(200);
  return page.evaluate(
    (html) => {
      const doc = new DOMParser().parseFromString(html, "text/html");
      const attr = (selector: string, name: string) =>
        doc.head.querySelector(selector)?.getAttribute(name) ?? null;
      const texts = (selector: string) =>
        [...doc.querySelectorAll(selector)].map((e) => e.textContent?.trim() ?? "");
      return {
        title: doc.title,
        description: attr('meta[name="description"]', "content"),
        canonical: attr('link[rel="canonical"]', "href"),
        robots: attr('meta[name="robots"]', "content"),
        h1: texts("#app h1"),
        lead: texts("#app .page-lead > p"),
      };
    },
    await response.text(),
  );
}

async function photoPath(request: APIRequestContext): Promise<string> {
  const response = await request.get("/api/v2/rovers/curiosity/photos?sol=1000&per_page=1");
  const body = (await response.json()) as { items: { id: number }[] };
  expect(body.items.length, "the dev database has photos of sol 1000").toBeGreaterThan(0);
  return `/photos/${body.items[0]!.id}`;
}

/** The pages of AC-1; `photo` is replaced by a real photo address. */
const PAGES = [
  "/",
  "/rovers/curiosity",
  "/rovers/perseverance",
  "/rovers/opportunity",
  "/rovers/spirit",
  "/rovers/ingenuity",
  "/rovers/curiosity?sol=1000",
  // Spans two Earth dates (2026-10-26 and 2026-10-27).
  "/rovers/curiosity?sol=5056",
  "photo",
  "/rovers/curiosity/map",
  "/rovers/perseverance/samples",
  "/mars",
  "/data/weather",
];

const started = async (page: Page) => {
  await expect(page.locator("footer.site-footer")).toBeVisible();
  await page.waitForLoadState("networkidle");
};

for (const name of PAGES) {
  test(`AC-13 AC-14 ${name}: same text before and after start, one h1, no CSP violation`, async ({
    page,
    request,
    baseURL,
  }) => {
    const path = name === "photo" ? await photoPath(request) : name;
    const server = await serverPage(page, request, path);
    expect(server.h1, "AC-14 one h1 in the HTML").toHaveLength(1);
    expect(server.lead.length, "AC-14 the HTML has a lead").toBeGreaterThan(0);

    await stayLocal(page, baseURL!);
    await enforceCsp(page);
    const watch = watchPage(page);
    await page.goto(path);
    await started(page);

    await expect(page.locator("h1"), "AC-13 one h1").toHaveCount(1);
    await expect(page.locator("#app > .page-lead"), "AC-13 no server block").toHaveCount(0);
    await expect(page.locator("main h1")).toHaveText(server.h1[0]!);
    for (const text of server.lead) {
      await expect(page.locator("main").getByText(text).first(), "AC-14 lead").toBeVisible();
    }
    const { title, description, canonical, robots } = server;
    const head = { title, description, canonical, robots };
    await expect.poll(() => headOf(page), { message: "AC-14 head" }).toEqual(head);

    expect(
      await page.evaluate(() => (window as unknown as { __csp: string[] }).__csp),
      "AC-13 CSP violations",
    ).toEqual([]);
    // A basemap that is not built locally answers 404.
    const noTiles = (line: string) => !line.includes("/tiles/");
    expect(watch.consoleErrors.filter(noTiles), "AC-13 console").toEqual([]);
  });
}

for (const path of ["/", "/rovers/curiosity"]) {
  test(`AC-15 ${path}: the h1 is visible before the API answers`, async ({
    page,
    request,
    baseURL,
  }) => {
    const server = await serverPage(page, request, path);
    await stayLocal(page, baseURL!);
    let release = () => {};
    const gate = new Promise<void>((done) => (release = done));
    let answered = 0;
    await page.route("**/api/**", async (route) => {
      await gate;
      answered += 1;
      await route.continue();
    });
    await page.goto(path);
    // The interface has started (not only the server's block).
    await expect(page.locator("footer.site-footer")).toBeVisible();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(server.h1[0]!);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    expect(answered).toBe(0);
    release();
  });

  test(`AC-15 ${path}: layout shift is at most 0.1 with a 500 ms API delay`, async ({
    page,
    baseURL,
  }) => {
    await stayLocal(page, baseURL!);
    await page.route("**/api/**", async (route) => {
      await new Promise((done) => setTimeout(done, 500));
      await route.continue();
    });
    await page.addInitScript(() => {
      const state = window as unknown as { __cls: number };
      state.__cls = 0;
      new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          const shift = entry as PerformanceEntry & { value: number; hadRecentInput: boolean };
          if (!shift.hadRecentInput) state.__cls += shift.value;
        }
      }).observe({ type: "layout-shift", buffered: true });
    });
    await page.goto(path);
    await started(page);
    // Two frames, so that the shift of the last paint is reported.
    await page.evaluate(
      () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))),
    );
    const cls = await page.evaluate(() => (window as unknown as { __cls: number }).__cls);
    test.info().annotations.push({ type: "CLS", description: cls.toFixed(4) });
    console.log(`CLS ${test.info().project.name} ${path} ${cls.toFixed(4)}`);
    expect(cls).toBeLessThanOrEqual(0.1);
  });
}

test("AC-16 /status (noindex first page) -> home: the home page gets its canonical", async ({
  page,
  request,
  baseURL,
}) => {
  const home = await serverPage(page, request, "/");
  expect(home.canonical).not.toBeNull();
  await stayLocal(page, baseURL!);
  await page.goto("/status");
  await started(page);
  await page
    .getByRole("banner")
    .getByRole("link", { name: /Sol Index/ })
    .first()
    .click();
  await expect(page).toHaveTitle(home.title);
  await expect.poll(async () => (await headOf(page)).canonical).toBe(home.canonical);
  expect((await headOf(page)).robots).toBeNull();
});

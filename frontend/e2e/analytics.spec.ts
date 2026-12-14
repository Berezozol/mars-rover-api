import { expect, test, type Page, type Route } from "@playwright/test";
import { mockApi } from "./first-screen-mock";

// Stage 23 part A (docs/proposals/stage-23-analytics.md): page views for Umami. Run with
// `npx playwright test -c e2e/analytics.config.ts` (a build with a website id). Written from the specification.
// The real tracker is replaced by a stand-in that behaves like the documented one: it honours
// data-do-not-track and localStorage `umami.disabled`, and posts to `{data-host-url}/api/send`. Both /_s/s.js
// and /_s/api/send are intercepted: no request leaves the machine. (The stand-in does not check
// data-domains: the preview runs on 127.0.0.1, not on solindex.net.) Tests are named `analytics AC-N`.

const STAND_IN = `(function () {
  var tag = document.currentScript;
  var host = tag.getAttribute("data-host-url");
  var dnt = tag.getAttribute("data-do-not-track") === "true" &&
    (navigator.doNotTrack === "1" || window.doNotTrack === "1");
  window.umami = {
    track: function (arg) {
      if (dnt || localStorage.getItem("umami.disabled")) return;
      var p = { website: tag.getAttribute("data-website-id"), url: location.pathname + location.search, title: document.title };
      if (typeof arg === "function") p = arg(p);
      else if (arg && typeof arg === "object") p = Object.assign(p, arg);
      // text/plain + no-cors: a simple request (no preflight), so the route below sees the POST itself.
      fetch(host + "/api/send", { method: "POST", mode: "no-cors", headers: { "Content-Type": "text/plain" },
        body: JSON.stringify({ type: "event", payload: p }) });
    }
  };
})();`;

const isSend = (url: string) => new URL(url).pathname === "/_s/api/send";

/** Mocks the API, the tracker script and the collection endpoint; returns the paths that were sent. */
async function setup(page: Page, opts: { script?: "stand-in" | "404" | "abort" } = {}) {
  await mockApi(page); // also answers every foreign host: the routes below are added later and win
  const sent: string[] = [];
  await page.route("**/_s/api/send", async (route: Route) => {
    const body = JSON.parse(route.request().postData() ?? "{}") as { payload?: { url?: string } };
    sent.push(body.payload?.url ?? "(no url)");
    await route.fulfill({ status: 200, contentType: "text/plain", body: "ok" });
  });
  await page.route("**/_s/s.js", (route) => {
    const mode = opts.script ?? "stand-in";
    if (mode === "abort") return route.abort();
    if (mode === "404") return route.fulfill({ status: 404, body: "not found" });
    return route.fulfill({ status: 200, contentType: "text/javascript", body: STAND_IN });
  });
  return sent;
}

const footerLink = (page: Page, name: string) =>
  page.getByRole("contentinfo").getByRole("link", { name });

test.describe("analytics AC-11 the tag is in the page of a build with an id", () => {
  test("analytics AC-11 the page has one tracker tag with the agreed attributes", async ({
    page,
  }) => {
    await setup(page);
    await page.goto("/keys");
    const tag = page.locator("script[data-website-id]");
    await expect(tag).toHaveCount(1);
    await expect(tag).toHaveAttribute("src", "/_s/s.js");
    await expect(tag).toHaveAttribute("data-host-url", "https://solindex.net/_s");
    await expect(tag).toHaveAttribute("data-auto-track", "false");
    await expect(tag).toHaveAttribute("data-do-not-track", "true");
    await expect(tag).toHaveAttribute("data-domains", "solindex.net");
    await expect(tag).toHaveAttribute("data-exclude-search", "true");
  });
});

test.describe("analytics AC-12 one view per real navigation", () => {
  test("analytics AC-12 load, link, Back and Forward each send one view, with the path only", async ({
    page,
  }) => {
    const sent = await setup(page);
    await page.goto("/keys?utm=campaign&q=secret#top");
    await expect.poll(() => sent).toEqual(["/keys"]);
    await footerLink(page, "My keys").click();
    await expect(page).toHaveURL(/\/keys\/manage$/);
    await expect.poll(() => sent).toEqual(["/keys", "/keys/manage"]);
    await page.goBack();
    await expect(page).toHaveURL(/\/keys\?utm=campaign/);
    await expect.poll(() => sent).toEqual(["/keys", "/keys/manage", "/keys"]);
    await page.goForward();
    await expect(page).toHaveURL(/\/keys\/manage$/);
    await expect.poll(() => sent).toEqual(["/keys", "/keys/manage", "/keys", "/keys/manage"]);
    expect(sent.join("")).not.toMatch(/[?#]|secret|campaign/);
  });

  test("analytics AC-12 a filter change (replaceState) sends nothing; the next link sends one", async ({
    page,
  }) => {
    const sent = await setup(page);
    await page.goto("/stats");
    await expect(page.getByRole("tablist", { name: "Break down by" })).toBeVisible();
    await expect.poll(() => sent).toEqual(["/stats"]);
    const before = page.url();
    await page.getByRole("tab", { selected: false }).first().click();
    await expect.poll(() => page.url()).not.toBe(before);
    // No new entry either: the filter replaced the address.
    expect(await page.evaluate(() => history.length)).toBeLessThanOrEqual(2);
    // A real navigation after the filter: exactly one more view proves the filter added none.
    await footerLink(page, "My keys").click();
    await expect(page).toHaveURL(/\/keys\/manage$/);
    await expect.poll(() => sent).toEqual(["/stats", "/keys/manage"]);
  });
});

test.describe("analytics AC-13 the site works without the tracker", () => {
  for (const script of ["404", "abort"] as const) {
    test(`analytics AC-13 script ${script === "404" ? "answers 404" : "is blocked"}: navigation works, no errors`, async ({
      page,
    }) => {
      const sent = await setup(page, { script });
      const problems: string[] = [];
      page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
      page.on("console", (m) => {
        // The browser's own line about the failed script request is not an error of the site.
        if (m.type() === "error" && !m.location().url.includes("/_s/")) problems.push(m.text());
      });
      await page.goto("/keys");
      await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
      await footerLink(page, "My keys").click();
      await expect(page).toHaveURL(/\/keys\/manage$/);
      await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
      await page.goBack();
      await expect(page).toHaveURL(/\/keys$/);
      expect(await page.evaluate(() => "umami" in window)).toBe(false);
      expect(sent).toEqual([]);
      expect(problems).toEqual([]);
    });
  }
});

test.describe("analytics AC-14 and privacy: no sends when the visitor opts out", () => {
  test("analytics AC-14 Do Not Track: the tracker is there, nothing is sent", async ({ page }) => {
    const sent = await setup(page);
    await page.addInitScript(() =>
      Object.defineProperty(navigator, "doNotTrack", { value: "1", configurable: true }),
    );
    await page.goto("/keys");
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
    await footerLink(page, "My keys").click();
    await expect(page).toHaveURL(/\/keys\/manage$/);
    await page.goBack();
    await expect(page).toHaveURL(/\/keys$/);
    expect(sent).toEqual([]);
  });

  test("analytics privacy: localStorage umami.disabled (the owner's browser) sends nothing", async ({
    page,
  }) => {
    const sent = await setup(page);
    await page.addInitScript(() => localStorage.setItem("umami.disabled", "1"));
    await page.goto("/keys");
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
    await footerLink(page, "My keys").click();
    await expect(page).toHaveURL(/\/keys\/manage$/);
    await page.goBack();
    await expect(page).toHaveURL(/\/keys$/);
    expect(sent).toEqual([]);
  });

  test("analytics privacy: control, the same flow without opting out does send", async ({
    page,
  }) => {
    const sent = await setup(page);
    await page.goto("/keys");
    await footerLink(page, "My keys").click();
    await expect.poll(() => sent.length).toBe(2);
  });

  test("analytics privacy: the footer says what is counted and what is not", async ({ page }) => {
    await setup(page);
    await page.goto("/keys");
    const footer = page.getByRole("contentinfo");
    await expect(footer).toBeVisible();
    await expect(footer).toContainText(/Umami/);
    await expect(footer).toContainText(/no cookies/i);
    await expect(footer).toContainText(/no IP addresses/i);
    await expect(footer).toContainText(/Do Not Track/i);
  });
});

test("analytics: the collection endpoint is never called with an absolute URL outside the mocks", async ({
  page,
}) => {
  // Safety net of the suite itself: every request to the tracker host must have been answered by a route.
  const sent = await setup(page);
  const leaked: string[] = [];
  page.on("requestfailed", (r) => {
    if (isSend(r.url())) leaked.push(r.url());
  });
  await page.goto("/keys");
  await expect.poll(() => sent.length).toBe(1);
  expect(leaked).toEqual([]);
});

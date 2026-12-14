import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { horizontalOverflow, settle } from "./helpers";
import { challengeIssuer, invalidChallenge, jsonRoute, POW_DIFFICULTY } from "./pow";

// Stage 20 (signup protection) AC-26: /keys and /keys/delete in a real browser, with the real Web
// Worker solving a difficulty-8 challenge. The API is mocked in the browser (page.route); no mail is
// sent. The mock checks the solution like the server does and spends each challenge once.

const EMAIL = "user@example.org";

interface Seen {
  path: string;
  body: { email?: string; pow?: { challenge?: string; nonce?: string } } | null;
  accepted: boolean | null;
}

async function mockApi(page: Page) {
  const issuer = challengeIssuer(POW_DIFFICULTY);
  const seen: Seen[] = [];
  await page.route("**/api/v2/**", async (route) => {
    const req = route.request();
    const { pathname } = new URL(req.url());
    const at = `${req.method()} ${pathname}`;
    if (pathname === "/api/v2/rovers") return jsonRoute(route, 200, { items: [] });
    if (at === "GET /api/v2/keys/challenge") return jsonRoute(route, 200, issuer.issue());
    if (at === "POST /api/v2/keys/requests" || at === "POST /api/v2/account/deletion-requests") {
      const raw = req.postData();
      const body = raw ? JSON.parse(raw) : null;
      const ok = issuer.spend(body?.pow);
      seen.push({ path: pathname, body, accepted: ok });
      if (!ok) return invalidChallenge(route);
      return jsonRoute(route, 202, { status: "accepted", mail_delayed: false });
    }
    return jsonRoute(route, 404, {
      error: { code: "not_found", message: "no mock", details: null },
    });
  });
  return { issuer, seen };
}

const SCREENS = [
  { path: "/keys", button: /email me a link/i },
  { path: "/keys/delete", button: /email me a deletion link/i },
] as const;

test.use({ viewport: { width: 360, height: 800 }, colorScheme: "dark" });

for (const s of SCREENS) {
  test(`AC-26 ${s.path}: type, solve in a Worker, 202, "Check your mail" (360 px, dark)`, async ({
    page,
  }) => {
    const { issuer, seen } = await mockApi(page);
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    let workers = 0;
    page.on("worker", () => workers++);

    await page.goto(s.path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await page.getByLabel(/^email address$/i).fill(EMAIL);
    await page.getByRole("button", { name: s.button }).click();

    await expect(page.getByText(/check your mail/i)).toBeVisible();
    expect(seen).toHaveLength(1);
    expect(seen[0]!.accepted).toBe(true);
    expect(seen[0]!.body?.email).toBe(EMAIL);
    expect(issuer.all).toHaveLength(1);
    expect(seen[0]!.body?.pow?.challenge).toBe(issuer.all[0]!.challenge);
    // The search ran off the main thread.
    expect(workers).toBeGreaterThanOrEqual(1);

    // Focus moved to the message, not left on a button that is gone.
    await expect(page.locator(":focus")).toContainText(/check your mail/i);

    await settle(page);
    const o = await horizontalOverflow(page);
    expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);

    const axe = await new AxeBuilder({ page }).analyze();
    const bad = axe.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    expect(bad.map((v) => `${v.impact} ${v.id}: ${v.help}`)).toEqual([]);
    expect(errors).toEqual([]);
  });
}

test("AC-26 /keys: the form and the preparing state fit 360 px without horizontal scroll", async ({
  page,
}) => {
  await mockApi(page);
  await page.goto("/keys");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await settle(page);
  let o = await horizontalOverflow(page);
  expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
  await page.getByLabel(/^email address$/i).fill(EMAIL);
  o = await horizontalOverflow(page);
  expect(o.scrollWidth).toBeLessThanOrEqual(o.innerWidth);
});

test("AC-26 /keys: a refused challenge is replaced once, without the person noticing", async ({
  page,
}) => {
  const issuer = challengeIssuer(POW_DIFFICULTY);
  let posts = 0;
  await page.route("**/api/v2/**", async (route) => {
    const req = route.request();
    const { pathname } = new URL(req.url());
    if (pathname === "/api/v2/rovers") return jsonRoute(route, 200, { items: [] });
    if (pathname === "/api/v2/keys/challenge") return jsonRoute(route, 200, issuer.issue());
    if (pathname === "/api/v2/keys/requests") {
      posts++;
      if (posts === 1) return invalidChallenge(route);
      return issuer.spend(JSON.parse(req.postData() ?? "{}").pow)
        ? jsonRoute(route, 202, { status: "accepted", mail_delayed: false })
        : invalidChallenge(route);
    }
    return jsonRoute(route, 404, {
      error: { code: "not_found", message: "no mock", details: null },
    });
  });
  await page.goto("/keys");
  await page.getByLabel(/^email address$/i).fill(EMAIL);
  await page.getByRole("button", { name: /email me a link/i }).click();
  await expect(page.getByText(/check your mail/i)).toBeVisible();
  expect(posts).toBe(2);
  expect(issuer.all).toHaveLength(2);
});

// Stage 20 (signup protection, docs/proposals/stage-20-signup-protection.md), screens `/keys` and
// `/keys/delete`: AC-22 (prepare while typing), AC-23 (retry and 429), AC-24 (deletion form),
// AC-25 (slow devices, no JavaScript). Written against the spec and docs/API.md
// ("GET /api/v2/keys/challenge"), not against the implementation. The Web Worker is replaced by
// the solver of tests/pow-stub.ts (see tests/setup.ts).
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import {
  accepted,
  CHALLENGE_ROUTE,
  challengeRoute,
  EMAIL,
  invalidChallenge,
  mockKeysApi,
  powIsSolved,
  type Call,
  type PowBody,
} from "./keys-helpers";
import { apiError } from "./helpers";
import { powStub, solveSync } from "./pow-stub";

const REQUESTS = "/api/v2/keys/requests";
const DELETION = "/api/v2/account/deletion-requests";
const CHALLENGE = "/api/v2/keys/challenge";
const DIFFICULTY = 4;

type Routes = Parameters<typeof mockKeysApi>[0];

function open(path: string, routes: Routes = {}) {
  const m = mockKeysApi(routes);
  window.history.replaceState(null, "", path);
  render(<App />);
  return m;
}

function type(el: HTMLElement, value: string) {
  fireEvent.input(el, { target: { value } });
  fireEvent.change(el, { target: { value } });
}

const emailField = () => screen.getByLabelText(/^email address$/i) as HTMLInputElement;
const form = () => emailField().closest("form") as HTMLFormElement;
const submitButton = () => form().querySelector('button[type="submit"]') as HTMLButtonElement;
const powOf = (c: Call) => (c.body as PowBody).pow;

const SCREENS = [
  {
    ac: "AC-22",
    path: "/keys",
    endpoint: REQUESTS,
    button: /email me a link/i,
    heading: /get an api key/i,
  },
  {
    ac: "AC-24",
    path: "/keys/delete",
    endpoint: DELETION,
    button: /email me a deletion link/i,
    heading: /delete my data/i,
  },
] as const;

for (const s of SCREENS) {
  describe(`${s.ac} ${s.path}: proof of work before the request`, () => {
    it(`${s.ac} asks for no challenge before the first input and solves one after it`, async () => {
      const ch = challengeRoute({ difficulty: DIFFICULTY });
      const m = open(s.path, { [CHALLENGE_ROUTE]: ch.handler });
      await screen.findByRole("heading", { level: 1, name: s.heading });
      expect(m.to("GET", CHALLENGE)).toHaveLength(0);

      type(emailField(), "u");
      await waitFor(() => expect(m.to("GET", CHALLENGE)).toHaveLength(1));
      // The solver gets the challenge and the difficulty exactly as the server issued them.
      await waitFor(() => expect(powStub.calls).toHaveLength(1));
      expect(powStub.calls[0]).toMatchObject({
        challenge: ch.issued[0]!.challenge,
        difficulty: DIFFICULTY,
      });
      // More typing does not take a second challenge.
      type(emailField(), "user@example.org");
      expect(m.to("GET", CHALLENGE)).toHaveLength(1);
    });

    it(`${s.ac} sends the request with the solved pow and ends in "Check your mail"`, async () => {
      const ch = challengeRoute({ difficulty: DIFFICULTY });
      const m = open(s.path, {
        [CHALLENGE_ROUTE]: ch.handler,
        [`POST ${s.endpoint}`]: accepted(),
      });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      await waitFor(() => expect(powStub.calls).toHaveLength(1));
      fireEvent.click(screen.getByRole("button", { name: s.button }));

      expect(await screen.findByText(/check your mail/i)).toBeTruthy();
      const post = m.one("POST", s.endpoint);
      expect((post.body as PowBody).email).toBe(EMAIL);
      expect(powOf(post)?.challenge).toBe(ch.issued[0]!.challenge);
      expect(powOf(post)?.nonce).toMatch(/^[0-9]{1,20}$/);
      expect(powIsSolved(post, DIFFICULTY)).toBe(true);
      expect(m.to("POST", s.endpoint)).toHaveLength(1);
    });

    it(`${s.ac} pressing the button before the solution is ready waits, then sends by itself`, async () => {
      powStub.mode = "manual";
      const m = open(s.path, { [`POST ${s.endpoint}`]: accepted() });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      await waitFor(() => expect(powStub.pending).toHaveLength(1));
      fireEvent.submit(form());

      const status = await screen.findByRole("status");
      expect(status.textContent).toMatch(/preparing your request/i);
      expect(submitButton().disabled).toBe(true);
      expect(m.to("POST", s.endpoint)).toHaveLength(0);

      powStub.finish();
      expect(await screen.findByText(/check your mail/i)).toBeTruthy();
      expect(m.to("POST", s.endpoint)).toHaveLength(1);
      expect(powIsSolved(m.one("POST", s.endpoint), DIFFICULTY)).toBe(true);
    });

    it(`${s.ac} a second press while preparing does not send a second request`, async () => {
      powStub.mode = "manual";
      const m = open(s.path, { [`POST ${s.endpoint}`]: accepted() });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      await waitFor(() => expect(powStub.pending).toHaveLength(1));
      fireEvent.submit(form());
      await screen.findByText(/preparing your request/i);
      fireEvent.submit(form());
      fireEvent.click(submitButton());
      powStub.finish();
      await screen.findByText(/check your mail/i);
      expect(m.to("POST", s.endpoint)).toHaveLength(1);
    });

    it(`${s.ac} a request that was not submitted spends nothing: no POST without a press`, async () => {
      const m = open(s.path, {});
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      await waitFor(() => expect(powStub.calls).toHaveLength(1));
      expect(m.to("POST", s.endpoint)).toHaveLength(0);
    });
  });

  describe(`${s.ac.replace("22", "23").replace("24", "24/23")} ${s.path}: invalid_challenge and 429`, () => {
    it(`AC-23 ${s.path} invalid_challenge once: one automatic retry with a new challenge`, async () => {
      const ch = challengeRoute({ difficulty: DIFFICULTY });
      let posts = 0;
      const m = open(s.path, {
        [CHALLENGE_ROUTE]: ch.handler,
        [`POST ${s.endpoint}`]: () => (++posts === 1 ? invalidChallenge() : accepted()),
      });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      await waitFor(() => expect(powStub.calls).toHaveLength(1));
      fireEvent.click(screen.getByRole("button", { name: s.button }));

      expect(await screen.findByText(/check your mail/i)).toBeTruthy();
      expect(m.to("POST", s.endpoint)).toHaveLength(2);
      expect(m.to("GET", CHALLENGE)).toHaveLength(2);
      const [first, second] = [m.one("POST", s.endpoint, 0), m.one("POST", s.endpoint, 1)];
      expect(powOf(first)?.challenge).toBe(ch.issued[0]!.challenge);
      expect(powOf(second)?.challenge).toBe(ch.issued[1]!.challenge);
      expect(powIsSolved(second, DIFFICULTY)).toBe(true);
      // The person was not asked to do anything in between.
      expect(screen.queryByRole("alert")).toBeNull();
    });

    it(`AC-23 ${s.path} invalid_challenge twice: an error with "Try again", no third automatic send`, async () => {
      const ch = challengeRoute({ difficulty: DIFFICULTY });
      let posts = 0;
      const m = open(s.path, {
        [CHALLENGE_ROUTE]: ch.handler,
        [`POST ${s.endpoint}`]: () => (++posts <= 2 ? invalidChallenge() : accepted()),
      });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      await waitFor(() => expect(powStub.calls).toHaveLength(1));
      fireEvent.click(screen.getByRole("button", { name: s.button }));

      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toMatch(/your request could not be checked/i);
      const again = await screen.findByRole("button", { name: /try again/i });
      expect(m.to("POST", s.endpoint)).toHaveLength(2);
      expect(screen.queryByText(/check your mail/i)).toBeNull();

      // The button starts over with a fresh challenge and this time it goes through.
      fireEvent.click(again);
      expect(await screen.findByText(/check your mail/i)).toBeTruthy();
      expect(m.to("POST", s.endpoint)).toHaveLength(3);
      expect(powOf(m.one("POST", s.endpoint, 2))?.challenge).toBe(ch.issued.at(-1)!.challenge);
      expect(powOf(m.one("POST", s.endpoint, 2))?.challenge).not.toBe(
        powOf(m.one("POST", s.endpoint, 1))?.challenge,
      );
    });

    it(`AC-23 ${s.path} a challenge that expired before the press is replaced without the person noticing`, async () => {
      vi.useFakeTimers({ toFake: ["Date"] });
      vi.setSystemTime(new Date("2026-12-14T10:00:00Z"));
      const ch = challengeRoute({ difficulty: DIFFICULTY, ttlSeconds: 600 });
      // Like the server: the first (expired) challenge is refused, whether or not the page tries it.
      const m = open(s.path, {
        [CHALLENGE_ROUTE]: ch.handler,
        [`POST ${s.endpoint}`]: (call) =>
          powOf(call)?.challenge === ch.issued[0]?.challenge ? invalidChallenge() : accepted(),
      });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      await waitFor(() => expect(powStub.calls).toHaveLength(1));

      vi.setSystemTime(new Date("2026-12-14T10:11:00Z")); // past expires_at (10:10:00)
      fireEvent.click(screen.getByRole("button", { name: s.button }));

      expect(await screen.findByText(/check your mail/i)).toBeTruthy();
      expect(ch.issued).toHaveLength(2);
      const last = m.to("POST", s.endpoint).at(-1)!;
      expect(powOf(last)?.challenge).toBe(ch.issued[1]!.challenge);
      expect(screen.queryByRole("alert")).toBeNull();
    });

    it(`AC-23 ${s.path} 429 names the time to try again and is not retried`, async () => {
      vi.useFakeTimers({ toFake: ["Date"] });
      vi.setSystemTime(new Date(2026, 11, 14, 10, 0, 0)); // local 10:00
      const m = open(s.path, {
        [`POST ${s.endpoint}`]: apiError(429, "rate_limited", "Rate limit exceeded", null, {
          "Retry-After": "5400", // 90 minutes
        }),
      });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      await waitFor(() => expect(powStub.calls).toHaveLength(1));
      fireEvent.click(screen.getByRole("button", { name: s.button }));

      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toMatch(/too many requests from your network/i);
      expect(alert.textContent).toMatch(/try again after 11:30\./i);
      expect(m.to("POST", s.endpoint)).toHaveLength(1);
      expect(m.to("GET", CHALLENGE)).toHaveLength(1);
    });
  });
}

describe("AC-25 /keys: a slow solution", () => {
  /** Lets fetch mocks and Preact settle without waiting on real timers. */
  const flush = async () => {
    for (let i = 0; i < 5; i++) await vi.advanceTimersByTimeAsync(0);
  };

  async function startSlow() {
    powStub.mode = "manual";
    const m = open("/keys", { [`POST ${REQUESTS}`]: accepted() });
    await screen.findByRole("heading", { level: 1 });
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
    type(emailField(), EMAIL);
    await flush();
    expect(powStub.pending).toHaveLength(1);
    fireEvent.submit(form());
    await flush();
    return m;
  }

  it("AC-25 after 10 s of solving: a hint under the status and a Cancel button", async () => {
    await startSlow();
    expect(screen.getByRole("status").textContent).toMatch(/preparing your request/i);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(screen.queryByText(/still working/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /^cancel$/i })).toBeNull();

    await vi.advanceTimersByTimeAsync(5_500);
    expect(screen.getByRole("status").textContent).toMatch(
      /still working, this can take a little longer on slow devices/i,
    );
    expect(screen.getByRole("button", { name: /^cancel$/i })).toBeTruthy();
  });

  it("AC-25 Cancel brings the form back, and a solution that arrives later sends nothing", async () => {
    const m = await startSlow();
    await vi.advanceTimersByTimeAsync(10_500);
    fireEvent.click(screen.getByRole("button", { name: /^cancel$/i }));
    await flush();

    expect(screen.queryByText(/still working/i)).toBeNull();
    expect(screen.queryByText(/preparing your request/i)).toBeNull();
    expect(emailField().value).toBe(EMAIL);
    expect(emailField().disabled).toBe(false);
    expect(submitButton().disabled).toBe(false);
    expect(screen.queryByRole("alert")).toBeNull();
    // The button that had the focus is gone: the focus goes to the e-mail field.
    expect(document.activeElement).toBe(emailField());

    // The person cancelled: finishing the work in the background must not send a request.
    for (const p of [...powStub.pending]) p.resolve(solveSync(p.call.challenge, p.call.difficulty));
    await flush();
    expect(m.to("POST", REQUESTS)).toHaveLength(0);
    expect(screen.queryByText(/check your mail/i)).toBeNull();
  });

  it("AC-25 a solution that arrives after 10 s still sends the request", async () => {
    const m = await startSlow();
    await vi.advanceTimersByTimeAsync(10_500);
    powStub.finish();
    await flush();
    expect(m.to("POST", REQUESTS)).toHaveLength(1);
    expect(screen.getByText(/check your mail/i)).toBeTruthy();
    expect(screen.queryByText(/still working/i)).toBeNull();
  });

  it("AC-25 without JavaScript /keys says so and points to /developers (lead text, review round 1)", async () => {
    open("/keys");
    await screen.findByRole("heading", { level: 1 });
    // The text may live in the component or in the SPA shell (index.html); either serves /keys.
    const html = readFileSync(resolve(__dirname, "../index.html"), "utf8");
    const plain = (h: string) => h.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
    const blocks = [
      ...Array.from(document.querySelectorAll("noscript")).map((n) => n.innerHTML),
      ...Array.from(html.matchAll(/<noscript>([\s\S]*?)<\/noscript>/gi)).map((m) => m[1]!),
    ];
    const hit = blocks.find((b) => /sol index needs javascript/i.test(plain(b)));
    expect(hit, "a <noscript> text 'Sol Index needs JavaScript. To get an API key…'").toBeTruthy();
    expect(plain(hit!)).toMatch(/to get an api key without it, use the api/i);
    expect(plain(hit!)).toMatch(/developer page/i);
    expect(hit).toMatch(/<a\s[^>]*href="[^"]*\/developers"/i);
  });
});

describe("stage 20 review round 1: next-day time, kept and dropped challenges", () => {
  for (const s of SCREENS) {
    it(`AC-23 ${s.path} 429 on the next local day says "tomorrow"`, async () => {
      vi.useFakeTimers({ toFake: ["Date"] });
      vi.setSystemTime(new Date(2026, 11, 14, 23, 30, 0)); // local 23:30
      open(s.path, {
        [`POST ${s.endpoint}`]: apiError(429, "rate_limited", "Rate limit exceeded", null, {
          "Retry-After": "3600", // 00:30 the next day
        }),
      });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      await waitFor(() => expect(powStub.calls).toHaveLength(1));
      fireEvent.click(screen.getByRole("button", { name: s.button }));
      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toMatch(/try again after 00:30 tomorrow\./i);
    });

    it(`${s.path} after 429 the challenge is kept: the next press reuses it, no new GET`, async () => {
      const ch = challengeRoute({ difficulty: DIFFICULTY });
      let posts = 0;
      const m = open(s.path, {
        [CHALLENGE_ROUTE]: ch.handler,
        [`POST ${s.endpoint}`]: () =>
          ++posts === 1
            ? apiError(429, "rate_limited", "Rate limit exceeded", null, { "Retry-After": "60" })
            : accepted(),
      });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      await waitFor(() => expect(powStub.calls).toHaveLength(1));
      fireEvent.click(screen.getByRole("button", { name: s.button }));
      await screen.findByRole("alert");

      fireEvent.click(screen.getByRole("button", { name: s.button }));
      expect(await screen.findByText(/check your mail/i)).toBeTruthy();
      expect(ch.issued).toHaveLength(1);
      expect(m.to("GET", CHALLENGE)).toHaveLength(1);
      expect(powOf(m.one("POST", s.endpoint, 1))?.challenge).toBe(ch.issued[0]!.challenge);
    });
  }

  it("/keys after 422 the challenge is dropped: the next press takes a new one", async () => {
    const ch = challengeRoute({ difficulty: DIFFICULTY });
    let posts = 0;
    const m = open("/keys", {
      [CHALLENGE_ROUTE]: ch.handler,
      [`POST ${REQUESTS}`]: () =>
        ++posts === 1
          ? apiError(422, "validation_error", "Request validation failed", [
              { field: "email", message: "value is not a valid email address" },
            ])
          : accepted(),
    });
    await screen.findByRole("heading", { level: 1 });
    type(emailField(), "someone@blocked.example");
    await waitFor(() => expect(powStub.calls).toHaveLength(1));
    fireEvent.click(screen.getByRole("button", { name: /email me a link/i }));
    await waitFor(() => expect(emailField().getAttribute("aria-invalid")).toBe("true"));

    type(emailField(), EMAIL);
    fireEvent.click(screen.getByRole("button", { name: /email me a link/i }));
    expect(await screen.findByText(/check your mail/i)).toBeTruthy();
    expect(ch.issued).toHaveLength(2);
    expect(powOf(m.one("POST", REQUESTS, 1))?.challenge).toBe(ch.issued[1]!.challenge);
    expect(powIsSolved(m.one("POST", REQUESTS, 1), DIFFICULTY)).toBe(true);
  });
});

describe("stage 20 review round 1: difficulty 0 and a failing GET /keys/challenge", () => {
  for (const s of SCREENS) {
    it(`${s.path} difficulty 0: pow is still sent, with nonce "0"`, async () => {
      const ch = challengeRoute({ difficulty: 0 });
      const m = open(s.path, {
        [CHALLENGE_ROUTE]: ch.handler,
        [`POST ${s.endpoint}`]: accepted(),
      });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      await waitFor(() => expect(m.to("GET", CHALLENGE)).toHaveLength(1));
      fireEvent.click(screen.getByRole("button", { name: s.button }));
      expect(await screen.findByText(/check your mail/i)).toBeTruthy();
      expect(powOf(m.one("POST", s.endpoint))).toEqual({
        challenge: ch.issued[0]!.challenge,
        nonce: "0",
      });
    });

    it(`${s.path} challenge 429: a "too many requests" message with a clock time, form stays usable`, async () => {
      open(s.path, {
        [CHALLENGE_ROUTE]: apiError(429, "rate_limited", "Rate limit exceeded", null, {
          "Retry-After": "120",
        }),
      });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      fireEvent.click(screen.getByRole("button", { name: s.button }));
      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toMatch(/too many requests from your network/i);
      expect(alert.textContent).toMatch(/try again after \d{2}:\d{2}/i);
      expect(submitButton().disabled).toBe(false);
    });

    it(`${s.path} challenge network error: a "can't reach the server" message, form stays usable`, async () => {
      open(s.path, {
        [CHALLENGE_ROUTE]: () => {
          throw new TypeError("Failed to fetch");
        },
      });
      await screen.findByRole("heading", { level: 1 });
      type(emailField(), EMAIL);
      fireEvent.click(screen.getByRole("button", { name: s.button }));
      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toMatch(/can.t reach the server/i);
      expect(submitButton().disabled).toBe(false);
    });
  }

  it("/keys challenge 404 (signup off): the same closed state as a 404 on the request", async () => {
    const m = open("/keys", { [CHALLENGE_ROUTE]: apiError(404, "not_found", "Not found") });
    await screen.findByRole("heading", { level: 1 });
    type(emailField(), EMAIL);
    fireEvent.click(screen.getByRole("button", { name: /email me a link/i }));
    expect(await screen.findByText(/not open yet/i)).toBeTruthy();
    expect(m.to("POST", REQUESTS)).toHaveLength(0);
  });

  it("/keys/delete challenge 404 (signup off): 'Not available right now', no request sent", async () => {
    const m = open("/keys/delete", { [CHALLENGE_ROUTE]: apiError(404, "not_found", "Not found") });
    await screen.findByRole("heading", { level: 1 });
    type(emailField(), EMAIL);
    fireEvent.click(screen.getByRole("button", { name: /email me a deletion link/i }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/not available right now/i);
    expect(m.to("POST", DELETION)).toHaveLength(0);
  });
});

// owner-2-7: owner decisions of 2026-11-30, questions 2-7 (docs/proposals/frontend-owner-decisions-2-7.md).
// Component level: AC-1 (tiles), AC-2 (radiation scale), AC-3 (one "API" hint), AC-7/AC-8 (deletion preview).
// AC-4 (no side stripes) needs real CSS: see e2e/owner-decisions.spec.ts. AC-5/AC-6: tests/routes-json.test.ts.
// Written against the spec, docs/API.md (deletion-preview) and the mockups, not against the implementation.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { App } from "../src/App";
import type { Flight, Sample } from "../src/api/types";
import { Thumb } from "../src/components/Thumb";
import curiosityLocation from "./fixtures/curiosity-location.json";
import curiosityTraverse from "./fixtures/curiosity-traverse.json";
import perseveranceLocation from "./fixtures/perseverance-location.json";
import perseveranceTraverse from "./fixtures/perseverance-traverse.json";
import { RAD_SOURCE_MAX, radLong } from "./fixtures/range";
import {
  apiError,
  curiosity,
  detail,
  ingenuity,
  json,
  manifest,
  mockApi,
  page,
  perseverance,
  photo,
  samplesResponse,
  spirit,
} from "./helpers";
import { mockKeysApi, noContent, TOKEN, deferred } from "./keys-helpers";
import { openWeather } from "./weather-helpers";
import { axisNumbers, chartByName, openRadiationRange, readyTable } from "./range-helpers";

// ---------------------------------------------------------------------------------------------------------------
// shared mocks
// ---------------------------------------------------------------------------------------------------------------

const flights = (
  JSON.parse(readFileSync("tests/fixtures/ingenuity-flights.json", "utf-8")) as { items: Flight[] }
).items;
const samples = (
  JSON.parse(readFileSync("tests/fixtures/samples.json", "utf-8")) as { items: Sample[] }
).items;

const PERSEVERANCE_PHOTOS = [
  photo(10, { width: 2000, height: 1000 }), // wide frame
  photo(9, { width: 1000, height: 2000 }), // tall frame
  photo(8, { width: 1648, height: 1200 }),
];
const CURIOSITY_PHOTOS = [201, 202, 203].map((id) =>
  photo(id, { rover: "curiosity", sol: 344, width: null, height: null }),
);
const cams = {
  items: [
    { code: "NAVCAM_LEFT", name: "Left Navcam", total_photos: 30 },
    { code: "SUPERCAM_RMI", name: "SuperCam RMI", total_photos: 22 },
  ],
};
const unavailable = (rover: string) => ({
  rover,
  available: false,
  updated_at: null,
  source_max_sol: null,
  items: [],
});
const statsGroup = (rover: string, total: number) => ({
  rover,
  camera: null,
  period: null,
  total_photos: total,
  sols_with_photos: 10,
  first_sol: 1,
  last_sol: 100,
  first_date: "2021-01-01",
  last_date: "2021-12-31",
});

/** Every route the screens of this file ask for; extra routes are harmless (an unmatched request fails). */
function routes(over: Record<string, unknown> = {}) {
  return mockApi({
    "/api/v2/rovers": { items: [perseverance, curiosity, spirit, ingenuity] },
    "/api/v2/rovers/perseverance": perseverance,
    "/api/v2/rovers/curiosity": curiosity,
    "/api/v2/rovers/perseverance/cameras": cams,
    "/api/v2/rovers/curiosity/cameras": cams,
    "/api/v2/rovers/spirit/cameras": cams,
    "/api/v2/rovers/ingenuity/cameras": cams,
    "/api/v2/rovers/perseverance/photos": page(PERSEVERANCE_PHOTOS, 3),
    "/api/v2/rovers/curiosity/photos": page(CURIOSITY_PHOTOS, 3),
    "/api/v2/photos": page(PERSEVERANCE_PHOTOS, 3),
    "/api/v2/photos/stats": {
      group_by: "rover",
      total_photos: 1764048,
      sols_with_photos: 20,
      first_date: "2012-08-06",
      last_date: "2026-11-07",
      groups: [statsGroup("perseverance", 579518), statsGroup("curiosity", 1184530)],
    },
    "/api/v2/photos/10": detail(10),
    "/api/v2/rovers/perseverance/manifest": manifest(perseverance, [
      { sol: 2031, earth_date: "2026-11-06", total_photos: 52, cameras: ["NAVCAM_LEFT"] },
      { sol: 2030, earth_date: "2026-11-05", total_photos: 40, cameras: ["NAVCAM_LEFT"] },
    ]),
    "/api/v2/rovers/ingenuity/flights": { items: flights },
    "/api/v2/rovers/perseverance/samples": samplesResponse(samples),
    "/api/v2/rovers/perseverance/traverse": perseveranceTraverse,
    "/api/v2/rovers/perseverance/location": perseveranceLocation,
    "/api/v2/rovers/curiosity/traverse": curiosityTraverse,
    "/api/v2/rovers/curiosity/location": curiosityLocation,
    "/api/v2/rovers/ingenuity/traverse": {
      type: "FeatureCollection",
      features: [],
      ...unavailable("ingenuity"),
    },
    "/api/v2/rovers/ingenuity/location": unavailable("ingenuity"),
    ...over,
  });
}

function open(path: string, over: Record<string, unknown> = {}) {
  const m = routes(over);
  window.history.replaceState(null, "", path);
  render(<App />);
  return m;
}

const ownText = (el: Element) =>
  [...el.childNodes]
    .filter((n) => n.nodeType === Node.TEXT_NODE)
    .map((n) => n.textContent ?? "")
    .join("");

/** Elements that print a request line ("GET /api/v2/...") outside an API hint. */
function strayApiLines(): Element[] {
  return [...document.querySelectorAll("*")].filter(
    (el) => !el.closest("details.api-hint") && /\b(GET|POST|DELETE) \/api\/v2/.test(ownText(el)),
  );
}
const hints = () => [...document.querySelectorAll<HTMLDetailsElement>("details.api-hint")];

// ---------------------------------------------------------------------------------------------------------------
// AC-1 tiles
// ---------------------------------------------------------------------------------------------------------------

describe("owner-2-7 AC-1 uniform 4:3 tiles", () => {
  const tileBoxes = () => [...document.querySelectorAll<HTMLElement>(".thumb")];

  it("owner-2-7 AC-1 Perseverance tiles with explicit width/height get no per-frame ratio", async () => {
    open("/rovers/perseverance?sol=2031");
    await screen.findAllByRole("img", { name: /SuperCam|frame|sol 2031/i });
    const boxes = tileBoxes();
    expect(boxes).toHaveLength(3);
    for (const b of boxes) {
      expect(b.style.aspectRatio, "no inline ratio from the frame").toBe("");
      expect(b.classList.contains("thumb-whole")).toBe(false);
      const img = b.querySelector("img")!;
      expect(img.getAttribute("width")).toBe("320");
      expect(img.getAttribute("height")).toBe("240");
    }
  });

  it("owner-2-7 AC-1 Curiosity tiles with null sizes have the same box and attributes", async () => {
    open("/rovers/curiosity?sol=344");
    await waitFor(() => expect(tileBoxes()).toHaveLength(3));
    for (const b of tileBoxes()) {
      expect(b.style.aspectRatio).toBe("");
      const img = b.querySelector("img")!;
      expect([img.getAttribute("width"), img.getAttribute("height")]).toEqual(["320", "240"]);
    }
  });

  it("owner-2-7 AC-1 an image of other proportions does not change the tile box", () => {
    render(<Thumb sources={["https://img.example/c/1_thumb.jpg"]} alt="portrait" />);
    const img = screen.getByAltText("portrait");
    Object.defineProperty(img, "naturalWidth", { value: 80, configurable: true });
    Object.defineProperty(img, "naturalHeight", { value: 112, configurable: true });
    fireEvent.load(img);
    const box = img.parentElement!;
    expect(box.classList.contains("thumb")).toBe(true);
    expect(box.classList.contains("thumb-whole")).toBe(false);
    expect(box.style.aspectRatio).toBe("");
  });

  it("owner-2-7 AC-1 Search tiles use the same box", async () => {
    open("/search");
    await waitFor(() => expect(tileBoxes().length).toBeGreaterThan(0));
    for (const b of tileBoxes()) expect(b.style.aspectRatio).toBe("");
  });

  it("owner-2-7 AC-1 the photo page keeps the frame's own proportions", async () => {
    open("/photos/10", {
      "/api/v2/photos/10": detail(10, { width: 1648, height: 1200 }),
      "/api/v2/rovers/perseverance/photos": page(PERSEVERANCE_PHOTOS, 3),
    });
    await screen.findByAltText(/frame from Perseverance/);
    fireEvent.click(screen.getByLabelText("Full")); // the size the frame is shown at in its own proportions
    await waitFor(() =>
      expect(screen.getByAltText(/frame from Perseverance/).getAttribute("width")).toBe("1648"),
    );
    expect(screen.getByAltText(/frame from Perseverance/).getAttribute("height")).toBe("1200");
  });
});

// ---------------------------------------------------------------------------------------------------------------
// AC-2 radiation scale
// ---------------------------------------------------------------------------------------------------------------

describe("owner-2-7 AC-2 radiation: 'Fit to the range' by default", () => {
  const select = () => screen.getByLabelText(/vertical scale/i) as HTMLSelectElement;
  const choose = (name: RegExp) => {
    const o = [...select().options].find((x) => name.test(x.textContent ?? ""));
    expect(o, `option ${name}`).toBeTruthy();
    fireEvent.change(select(), { target: { value: o!.value } });
  };
  const dose = () => chartByName(/dose/i)!;

  async function openRad() {
    openRadiationRange(radLong);
    await readyTable();
    await waitFor(() => expect(dose()).toBeTruthy());
  }

  it("owner-2-7 AC-2 the first visit shows 'Fit to the range' and says the scale is fitted", async () => {
    await openRad();
    expect(select().selectedOptions[0]?.textContent).toMatch(/fit to the range/i);
    expect(screen.getAllByText(/scale fitted to the range/i).length).toBeGreaterThan(0);
    expect(screen.queryByText(/^scale from 0$/)).toBeNull();
    // fitted, on the default long range (669 sols): the axis does not start at zero
    expect(Math.min(...axisNumbers(dose()))).toBeGreaterThan(0);
  });

  it("owner-2-7 AC-2 'Auto' and 'From zero' are still offered and work", async () => {
    await openRad();
    const labels = [...select().options].map((o) => o.textContent ?? "");
    expect(labels.some((l) => /^auto/i.test(l))).toBe(true);
    expect(labels.some((l) => /from zero/i.test(l))).toBe(true);
    choose(/from zero/i);
    await waitFor(() => expect(Math.min(...axisNumbers(dose()))).toBe(0));
    expect(select().selectedOptions[0]?.textContent).toMatch(/from zero/i);
    expect(screen.getAllByText(/scale from 0/i).length).toBeGreaterThan(0);
    choose(/^auto/i); // a long range under Auto starts at zero
    await waitFor(() => expect(Math.min(...axisNumbers(dose()))).toBe(0));
    expect(select().selectedOptions[0]?.textContent).toMatch(/^auto/i);
  });

  it("owner-2-7 AC-2 an explicit choice stays when the range changes", async () => {
    await openRad();
    choose(/from zero/i);
    fireEvent.click(screen.getByRole("button", { name: /last 120 sols/i }));
    await waitFor(() =>
      expect(screen.getByLabelText("From sol")).toHaveProperty(
        "value",
        String(RAD_SOURCE_MAX - 119),
      ),
    );
    expect(select().selectedOptions[0]?.textContent).toMatch(/from zero/i);
    expect(Math.min(...axisNumbers(dose()))).toBe(0);
  });
});

// ---------------------------------------------------------------------------------------------------------------
// AC-3 one API hint
// ---------------------------------------------------------------------------------------------------------------

describe("owner-2-7 AC-3 one collapsed 'API' hint per data screen", () => {
  interface Screen {
    name: string;
    path: string;
    ready: () => Promise<unknown>;
    over?: Record<string, unknown>;
    /** A request line the screen had before (it must be inside the hint now). */
    line: RegExp;
  }
  const screens: Screen[] = [
    {
      name: "Photos (Perseverance)",
      path: "/rovers/perseverance?sol=2031",
      ready: () => screen.findAllByRole("img"),
      line: /GET \/api\/v2\/rovers\/perseverance\/photos\?.*sol=2031/,
    },
    {
      name: "Photos (Curiosity sol 344)",
      path: "/rovers/curiosity?sol=344",
      ready: () => screen.findAllByRole("img"),
      line: /GET \/api\/v2\/rovers\/curiosity\/photos\?.*sol=344/,
    },
    {
      name: "Timeline",
      path: "/rovers/perseverance/timeline",
      ready: () => screen.findByRole("heading", { level: 1 }),
      line: /GET \/api\/v2\/rovers\/perseverance\/manifest/,
    },
    {
      name: "Flights",
      path: "/rovers/ingenuity/flights",
      ready: () => screen.findByRole("table"),
      line: /GET \/api\/v2\/rovers\/ingenuity\/flights/,
    },
    {
      name: "Samples",
      path: "/rovers/perseverance/samples",
      ready: () => screen.findByRole("table"),
      line: /GET \/api\/v2\/rovers\/perseverance\/samples/,
    },
    {
      name: "Search",
      path: "/search",
      ready: () => screen.findAllByRole("img"),
      line: /GET \/api\/v2\/photos/,
    },
    {
      name: "Stats",
      path: "/stats",
      ready: () => screen.findByRole("button", { name: "Show stats" }),
      line: /GET \/api\/v2\/photos\/stats/,
    },
    {
      name: "Photo page",
      path: "/photos/10",
      ready: () => screen.findByAltText(/frame from Perseverance/),
      line: /GET \/api\/v2\/photos\/10/,
    },
    {
      name: "Route map",
      path: "/rovers/perseverance/map",
      ready: () => screen.findByRole("heading", { name: "Perseverance route map" }),
      line: /GET \/api\/v2\/rovers\/perseverance\/(traverse|location)/,
    },
    {
      name: "Photos near a point",
      path: "/rovers/curiosity/map?near=-4.7331,137.3985&radius_km=2",
      ready: () => screen.findByRole("heading", { level: 1 }),
      line: /GET \/api\/v2\/photos/,
    },
  ];

  for (const s of screens) {
    it(`owner-2-7 AC-3 ${s.name}: exactly one closed hint "API" with the request address, no loose lines`, async () => {
      open(s.path, s.over);
      await s.ready();
      await waitFor(() => expect(hints().length).toBeGreaterThan(0));
      expect(hints()).toHaveLength(1);
      const hint = hints()[0]!;
      expect(hint.open).toBe(false);
      expect(hint.querySelector("summary")?.textContent?.trim()).toBe("API");
      expect(hint.textContent ?? "").toMatch(s.line);
      expect(document.querySelectorAll(".api-line")).toHaveLength(0);
      expect(strayApiLines().map((e) => e.outerHTML)).toEqual([]);
    });
  }

  it("owner-2-7 AC-3 the hint opens from the keyboard (a summary is focusable)", async () => {
    open("/rovers/perseverance?sol=2031");
    await screen.findAllByRole("img");
    const summary = await waitFor(() => {
      const el = hints()[0]?.querySelector("summary");
      expect(el).toBeTruthy();
      return el!;
    });
    expect(summary.tabIndex).not.toBe(-1);
    expect(screen.getByText("API", { selector: "summary" })).toBe(summary);
  });

  it("owner-2-7 AC-3 the Photos hint keeps the current parameters", async () => {
    open("/rovers/perseverance?sol=2030");
    await screen.findAllByRole("img");
    await waitFor(() => expect(hints()).toHaveLength(1));
    expect(hints()[0]!.textContent).toMatch(/sol=2030/);
  });

  it("owner-2-7 AC-3 the map card of the latest position has no loose address", async () => {
    open("/rovers/perseverance/map", {
      "/api/v2/rovers/perseverance/location": (url: URL) =>
        url.searchParams.get("latest") === "true"
          ? { ...perseveranceLocation, items: perseveranceLocation.items.slice(-1) }
          : perseveranceLocation,
    });
    await screen.findByRole("heading", { name: "Perseverance route map" });
    await screen.findByLabelText("Latest position");
    expect(document.querySelectorAll(".latest-pos .api, span.api")).toHaveLength(0);
    expect(strayApiLines()).toEqual([]);
    expect(hints().length).toBeLessThanOrEqual(1);
  });

  it("owner-2-7 AC-3 an empty Photos state shows no address line", async () => {
    open("/rovers/perseverance?sol=2031", {
      "/api/v2/rovers/perseverance/photos": page([], 0),
    });
    await screen.findByText(/no photos/i);
    expect(document.querySelectorAll(".api-line")).toHaveLength(0);
    expect(strayApiLines()).toEqual([]);
    for (const el of document.querySelectorAll(".empty, [role=status], [role=alert]")) {
      expect(el.textContent ?? "").not.toMatch(/\/api\/v2/);
    }
  });

  it("owner-2-7 AC-3 an error state shows no address line", async () => {
    open("/rovers/perseverance?sol=2031", {
      "/api/v2/rovers/perseverance/photos": () => apiError(500, "internal_error", "Internal error"),
    });
    await screen.findByRole("alert");
    expect(document.querySelectorAll(".api-line")).toHaveLength(0);
    expect(strayApiLines()).toEqual([]);
    expect(screen.getByRole("alert").textContent ?? "").not.toMatch(/\/api\/v2/);
  });

  const keysPages: [string, string][] = [
    ["/keys", "heading"],
    ["/keys/confirm#token=" + TOKEN, "heading"],
    ["/keys/manage", "heading"],
    ["/keys/delete", "heading"],
    ["/keys/delete#token=" + TOKEN, "heading"],
  ];
  for (const [path] of keysPages) {
    it(`owner-2-7 AC-3 ${path.split("#")[0]} (${path.includes("#") ? "with a token" : "form"}): no address lines, no hint`, async () => {
      mockKeysApi({
        "POST /api/v2/account/deletion-preview": json({ email_masked: "u***@example.org" }),
      });
      window.history.replaceState(null, "", path);
      render(<App />);
      await screen.findByRole("heading", { level: 1 });
      await waitFor(() => expect(screen.getAllByRole("button").length).toBeGreaterThan(0));
      expect(document.querySelectorAll(".api-line")).toHaveLength(0);
      expect(hints()).toHaveLength(0);
      expect(strayApiLines()).toEqual([]);
      expect(document.body.textContent ?? "").not.toMatch(/\bAPI: (GET|POST)/);
    });
  }

  it("owner-2-7 AC-3 /keys/manage after signing in shows no address line", async () => {
    const KEY = "si_EXAMPLEEXAMPLEEXAMPLEEXAMPLE0000";
    mockKeysApi({
      "GET /api/v2/account": json({
        email: "user@example.org",
        status: "active",
        created_at: "2026-12-01T10:00:00Z",
        keys: [],
        usage: { today: 3, last_30_days: 40 },
        limits: { per_minute: 120, per_hour: 10000, concurrent: 8 },
      }),
    });
    window.history.replaceState(null, "", "/keys/manage");
    render(<App />);
    const field = await screen.findByLabelText(/^api key$/i);
    fireEvent.input(field, { target: { value: KEY } });
    fireEvent.change(field, { target: { value: KEY } });
    fireEvent.click(screen.getByRole("button", { name: /show my account/i }));
    await screen.findByText(/user@example\.org/);
    expect(document.querySelectorAll(".api-line")).toHaveLength(0);
    expect(strayApiLines()).toEqual([]);
    expect(hints()).toHaveLength(0);
  });

  for (const set of ["radiation", "weather", "samples"]) {
    it(`owner-2-7 AC-3 /data/${set} keeps its API block in "About this data" and gets no separate hint`, async () => {
      if (set === "radiation") openRadiationRange(radLong);
      else if (set === "weather") openWeather();
      else open(`/data/${set}`);
      const about = await screen.findByRole("heading", { name: /about (this|the) data/i });
      const card = about.closest("section")!;
      expect(within(card).getAllByText(/\/api\/v2\//, { selector: "code" }).length).toBeGreaterThan(
        0,
      );
      expect(hints()).toHaveLength(0);
      expect(document.querySelectorAll(".api-line")).toHaveLength(0);
    });
  }

  it("owner-2-7 AC-3 the home page keeps its 'For developers' block with examples", async () => {
    open("/", {
      "/api/v2/rovers/perseverance/photos/latest": { sol: 2031, ...page([], 0) },
    });
    const h = await screen.findByRole("heading", { name: /for developers/i });
    expect(h.closest("section")!.textContent).toMatch(/\/api\/v2\//);
    expect(hints()).toHaveLength(0);
  });
});

// ---------------------------------------------------------------------------------------------------------------
// AC-7 / AC-8 deletion preview
// ---------------------------------------------------------------------------------------------------------------

/** The delete button once the link check is over (while it runs the button is absent or disabled). */
const enabledDelete = () =>
  waitFor(() => {
    const b = screen.getByRole("button", { name: /yes, delete my data/i }) as HTMLButtonElement;
    expect(b.disabled).toBe(false);
    return b;
  });

describe("owner-2-7 AC-7 /keys/delete#token shows the masked address before the button", () => {
  const PREVIEW = "/api/v2/account/deletion-preview";
  const CONFIRM = "/api/v2/account/deletion-confirm";
  const MASK = "u***@example.org";
  const PREVIEW_URL = `POST ${PREVIEW}`;
  const CONFIRM_URL = `POST ${CONFIRM}`;

  function openDelete(routes: Parameters<typeof mockKeysApi>[0]) {
    const m = mockKeysApi(routes);
    window.history.replaceState(null, "", `/keys/delete#token=${TOKEN}`);
    render(<App />);
    return m;
  }

  it("owner-2-7 AC-7 posts {token} to deletion-preview, shows the mask next to the button, deletes only on the press", async () => {
    const m = openDelete({
      [PREVIEW_URL]: json({ email_masked: MASK }),
      [CONFIRM_URL]: noContent(),
    });
    const mask = await screen.findByTestId("deletion-mask");
    const button = await enabledDelete();
    expect(mask.textContent).toContain(MASK);
    expect(mask.textContent).toMatch(/this link will delete the account/i);
    // the mask is in the same card as the button
    expect(mask.closest("section")).toBe(button.closest("section"));

    const calls = m.to("POST", PREVIEW);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.body).toEqual({ token: TOKEN });
    expect(calls[0]!.url.search).toBe("");
    expect(calls[0]!.url.toString()).not.toContain(TOKEN);
    expect(m.to("POST", CONFIRM)).toHaveLength(0); // nothing is deleted before the press

    fireEvent.click(button);
    await screen.findByText(/your data has been deleted/i);
    expect(m.to("POST", CONFIRM)).toHaveLength(1);
    expect(m.one("POST", CONFIRM).body).toEqual({ token: TOKEN });
    expect(m.to("POST", PREVIEW)).toHaveLength(1);
  });

  it("owner-2-7 AC-7 the token is in no address, no storage and the request goes with the same safeguards as confirm", async () => {
    const m = openDelete({ [PREVIEW_URL]: json({ email_masked: MASK }) });
    await screen.findByTestId("deletion-mask");
    expect(window.location.href).not.toContain(TOKEN);
    expect(window.location.hash).toBe("");
    expect(JSON.stringify({ ...sessionStorage, ...localStorage })).not.toContain(TOKEN);
    expect(document.querySelectorAll(`a[href*="${TOKEN}"]`)).toHaveLength(0);
    for (const c of m.calls) expect(c.url.toString()).not.toContain(TOKEN);
    const init = m.fn.mock.calls.find(([u]) =>
      String(u).includes("deletion-preview"),
    )![1] as RequestInit;
    expect(init.referrerPolicy).toBe("no-referrer");
    expect(init.credentials).toBe("omit");
    expect(init.method).toBe("POST");
    expect(document.querySelector('meta[name="referrer"]')?.getAttribute("content")).toBe(
      "no-referrer",
    );
  });

  it("owner-2-7 AC-7 the mask is printed as text, never as markup", async () => {
    openDelete({ [PREVIEW_URL]: json({ email_masked: "<i id='x'>u</i>***@example.org" }) });
    const mask = await screen.findByTestId("deletion-mask");
    expect(mask.textContent).toContain("<i id='x'>u</i>***@example.org");
    expect(document.getElementById("x")).toBeNull();
  });

  it("owner-2-7 AC-7 no preview request without a token (the request form)", async () => {
    const m = mockKeysApi({});
    window.history.replaceState(null, "", "/keys/delete");
    render(<App />);
    await screen.findByLabelText(/^email address$/i);
    expect(m.to("POST", PREVIEW)).toHaveLength(0);
    expect(screen.queryByTestId("deletion-mask")).toBeNull();
  });

  it("owner-2-7 AC-7 the page does not show the confirm button while the check runs", async () => {
    const gate = deferred<Response>();
    openDelete({ [PREVIEW_URL]: () => gate.promise });
    await screen.findByRole("heading", { level: 1 });
    // loading state: a status, and the button is absent or disabled
    await waitFor(() => {
      const b = screen.queryByRole("button", {
        name: /yes, delete my data/i,
      }) as HTMLButtonElement | null;
      expect(b === null || b.disabled).toBe(true);
    });
    expect(screen.getByRole("status").textContent ?? "").not.toBe("");
    expect(screen.queryByTestId("deletion-mask")).toBeNull();
    gate.resolve(json({ email_masked: MASK }));
    expect((await enabledDelete()).disabled).toBe(false);
    expect((await screen.findByTestId("deletion-mask")).textContent).toContain(MASK);
  });
});

describe("owner-2-7 AC-8 deletion-preview failures", () => {
  const PREVIEW = "/api/v2/account/deletion-preview";
  const CONFIRM = "/api/v2/account/deletion-confirm";
  const PREVIEW_URL = `POST ${PREVIEW}`;
  const NOTE = /couldn.t check the address for this link/i;

  function openDelete(routes: Parameters<typeof mockKeysApi>[0]) {
    const m = mockKeysApi({ [`POST ${CONFIRM}`]: noContent(), ...routes });
    window.history.replaceState(null, "", `/keys/delete#token=${TOKEN}`);
    render(<App />);
    return m;
  }

  it("owner-2-7 AC-8 422: the same stale-link state, no delete button", async () => {
    const m = openDelete({
      [PREVIEW_URL]: apiError(422, "validation_error", "Invalid", [
        { field: "token", message: "bad" },
      ]),
    });
    expect(await screen.findByText(/expired or was already used/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /yes, delete my data/i })).toBeNull();
    expect(screen.queryByTestId("deletion-mask")).toBeNull();
    expect(m.to("POST", CONFIRM)).toHaveLength(0);
  });

  it("owner-2-7 AC-8 400 invalid_token: the stale-link state, no delete button, no confirm request", async () => {
    const m = openDelete({
      [PREVIEW_URL]: apiError(400, "invalid_token", "Token is invalid or expired"),
    });
    expect(await screen.findByText(/expired or was already used/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /yes, delete my data/i })).toBeNull();
    expect(screen.queryByTestId("deletion-mask")).toBeNull();
    expect(screen.getByRole("button", { name: /request a new link/i })).toBeTruthy();
    expect(m.to("POST", CONFIRM)).toHaveLength(0);
  });

  const soft: [string, () => Response][] = [
    ["500", () => apiError(500, "internal_error", "Internal error")],
    ["503", () => apiError(503, "service_unavailable", "Unavailable")],
    ["413", () => apiError(413, "payload_too_large", "Too large")],
    ["415", () => apiError(415, "unsupported_media_type", "Unsupported")],
    [
      "network error",
      () => {
        throw new TypeError("Failed to fetch");
      },
    ],
  ];
  for (const [label, failure] of soft) {
    it(`owner-2-7 AC-8 ${label}: the button works, no mask, a short note without the error code`, async () => {
      const m = openDelete({ [PREVIEW_URL]: failure });
      const button = await enabledDelete();
      expect(screen.queryByTestId("deletion-mask")).toBeNull();
      expect(await screen.findByText(NOTE)).toBeTruthy();
      const text = document.body.textContent ?? "";
      expect(text).not.toMatch(
        /internal_error|service_unavailable|payload_too_large|unsupported_media_type|validation_error|\b(413|415|422|500|503)\b/,
      );
      expect(text).not.toMatch(/This link will delete the account/i);
      expect(m.to("POST", CONFIRM)).toHaveLength(0);
      // the user can still delete
      fireEvent.click(button);
      await screen.findByText(/your data has been deleted/i);
      expect(m.to("POST", CONFIRM)).toHaveLength(1);
    });
  }

  it("owner-2-7 AC-8 a successful preview shows no 'couldn't check' note", async () => {
    openDelete({ [PREVIEW_URL]: json({ email_masked: "u***@example.org" }) });
    await screen.findByTestId("deletion-mask");
    expect(screen.queryByText(NOTE)).toBeNull();
  });

  it("owner-2-7 AC-8 while the request runs: loading state, delete button unavailable", async () => {
    const gate = deferred<Response>();
    const m = openDelete({ [PREVIEW_URL]: () => gate.promise });
    await waitFor(() => expect(m.to("POST", PREVIEW)).toHaveLength(1));
    const b = screen.queryByRole("button", {
      name: /yes, delete my data/i,
    }) as HTMLButtonElement | null;
    expect(b === null || b.disabled).toBe(true);
    if (b) fireEvent.click(b);
    expect(m.to("POST", CONFIRM)).toHaveLength(0);
    gate.resolve(apiError(500, "internal_error", "Internal error"));
    await screen.findByText(NOTE);
    expect(m.to("POST", CONFIRM)).toHaveLength(0);
  });

  it("owner-2-7 AC-8 after a failed preview a 400 on confirm still ends in the stale-link state", async () => {
    openDelete({
      [PREVIEW_URL]: apiError(500, "internal_error", "Internal error"),
      [`POST ${CONFIRM}`]: apiError(400, "invalid_token", "Token is invalid or expired"),
    });
    fireEvent.click(await enabledDelete());
    expect(await screen.findByText(/expired or was already used/i)).toBeTruthy();
  });
});

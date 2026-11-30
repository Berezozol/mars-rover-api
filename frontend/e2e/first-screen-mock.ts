import AxeBuilder from "@axe-core/playwright";
import { test, type Locator, type Page, type Route } from "@playwright/test";

// Shared mocks of the first-screen and map-polish specs: the whole v2 API is intercepted (page.route) with
// volumes like the live site (Curiosity sol 344: 10 cameras, 226 photos, width/height null; Perseverance stops
// with sealed samples). Moved here from first-screen.spec.ts so that map-polish.spec.ts can use them.

export const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

export const rover = (id: string, name: string, max: number, status = "active") => ({
  id,
  name,
  mission: id === "curiosity" ? "msl" : "mars2020",
  launch_date: "2020-07-30",
  landing_date: "2021-02-18",
  end_date: null,
  status,
  max_sol: max,
  max_date: "2026-11-06",
  total_photos: 1000,
  cameras_count: 3,
  last_synced_at: "2026-11-17T06:00:12Z",
  data_source: "sync",
});
export const ROVERS = [
  rover("perseverance", "Perseverance", 2031),
  rover("curiosity", "Curiosity", 5066),
  rover("ingenuity", "Ingenuity", 1069, "complete"),
  rover("spirit", "Spirit", 2208, "complete"),
];

/** Photo 102 has a vertical frame; every other one a horizontal frame. */
export const SIZE = (id: number) => (id === 102 ? { w: 1200, h: 1600 } : { w: 1600, h: 1200 });
export const svg = (w: number, h: number) =>
  `<svg xmlns='http://www.w3.org/2000/svg' width='${w}' height='${h}' viewBox='0 0 ${w} ${h}'><rect width='${w}' height='${h}' fill='#888'/></svg>`;

export const photo = (id: number, roverId = "curiosity", sol = 344) => ({
  id,
  rover: roverId,
  sol,
  earth_date: "2026-11-06",
  taken_at: "2026-11-06T12:16:25Z",
  camera: { code: "NAVCAM_LEFT", name: "Navigation Camera - Left" },
  sample_type: "full",
  title: `Photo ${id}`,
  img_src: `https://img.example/${id}.png`,
  images: {
    small: `https://img.example/${id}_320.jpg`,
    medium: `https://img.example/${id}_800.jpg`,
    large: `https://img.example/${id}_1200.jpg`,
    full: `https://img.example/${id}.png`,
  },
  credit: "NASA/JPL-Caltech",
  source: { id: `SRC_${id}`, link: `https://source.example/${id}` },
  // Curiosity photos of a sol have no known frame size in the API (null), tiles use the default proportions;
  // the photo page cases (#100..#104) carry sizes.
  width: id >= 200 ? null : SIZE(id).w,
  height: id >= 200 ? null : SIZE(id).h,
});

/** Photos 100..104 are one sol: 100 is the newest (no Newer), 104 the oldest (no Older). */
export const detail = (id: number) => ({
  ...photo(id),
  caption: null,
  received_at: "2026-11-07T03:41:09Z",
  site: null,
  drive: null,
  extra: {},
  location: null,
  local_time: null,
  in_sol: {
    position: id - 99,
    total: 5,
    newer_id: id > 100 ? id - 1 : null,
    older_id: id < 104 ? id + 1 : null,
  },
});

export const list = (items: unknown[], total: number, pageNo: number, per: number) => ({
  items,
  page: pageNo,
  per_page: per,
  total,
  nearest_sols: null,
});
export const tiles = (url: URL, roverId: string) => {
  const per = Number(url.searchParams.get("per_page") ?? 24);
  const n = Math.min(per, 226);
  return list(
    Array.from({ length: n }, (_, i) => photo(200 + i, roverId)),
    226,
    Number(url.searchParams.get("page") ?? 1),
    per,
  );
};

export const STOPS = [10, 20, 30, 40, 50, 60].map((sol, i) => ({
  sol,
  site: i + 1,
  drive: i * 4,
  lon: 77.0 + i * 0.002,
  lat: 18.0 + i * 0.001,
  elev_geoid: -2489.7,
  easting: null,
  northing: null,
  roll: null,
  pitch: null,
  yaw: null,
  tilt: null,
  dist_m: 112.4,
  dist_total_m: 1000,
}));

export const statsGroup = (id: string, total: number) => ({
  rover: id,
  camera: null,
  period: null,
  total_photos: total,
  sols_with_photos: 10,
  first_sol: 1,
  last_sol: 2031,
  first_date: "2021-02-19",
  last_date: "2026-11-06",
});

/** Requests for glTF models; the model must not be fetched before its button is pressed. */
export async function mockApi(page: Page, glb: string[] = []) {
  // Every host but our own is an image host: answer with a picture of the size the photo says it has.
  await page.route(
    (url) => url.hostname !== "127.0.0.1" && url.hostname !== "localhost",
    (r) => {
      const id = Number(new URL(r.request().url()).pathname.match(/\/(\d+)[._]/)?.[1]);
      const { w, h } = Number.isFinite(id) ? SIZE(id) : { w: 4, h: 3 };
      return r.fulfill({ status: 200, contentType: "image/svg+xml", body: svg(w, h) });
    },
  );
  page.on("request", (req) => {
    if (new URL(req.url()).pathname.endsWith(".glb")) glb.push(req.url());
  });
  await page.route("**/health/sync", (r) => json(r, { status: "ok", rovers: [] }));
  await page.route("**/api/v2/**", (route) => {
    const url = new URL(route.request().url());
    const p = url.pathname.replace("/api/v2", "");
    let m: RegExpMatchArray | null;
    if (p === "/rovers") return json(route, { items: ROVERS });
    if (p === "/photos") return json(route, tiles(url, "curiosity"));
    if (p === "/photos/stats") {
      return json(route, {
        group_by: url.searchParams.get("group_by") ?? "rover",
        total_photos: 1764048,
        sols_with_photos: 20,
        first_date: "2012-08-06",
        last_date: "2026-11-07",
        groups: [statsGroup("perseverance", 579518), statsGroup("curiosity", 1184530)],
      });
    }
    if ((m = p.match(/^\/photos\/(\d+)$/))) return json(route, detail(Number(m[1])));
    if ((m = p.match(/^\/rovers\/(\w+)\/photos$/))) return json(route, tiles(url, m[1]!));
    if (/^\/rovers\/\w+\/cameras$/.test(p)) {
      // As on the live site for Curiosity sol 344: 10 cameras with photos (226 in all) and 12 without.
      const withPhotos: [string, number][] = [
        ["FHAZ_LEFT_B", 3],
        ["FHAZ_RIGHT_B", 3],
        ["MAHLI", 1],
        ["MARDI", 1],
        ["MAST_LEFT", 68],
        ["MAST_RIGHT", 5],
        ["NAV_LEFT_B", 68],
        ["NAV_RIGHT_B", 69],
        ["RHAZ_LEFT_B", 4],
        ["RHAZ_RIGHT_B", 4],
      ];
      const without = [
        "CHEMCAM_RMI",
        "FHAZ_LEFT_A",
        "FHAZ_RIGHT_A",
        "MAST",
        "NAV_LEFT_A",
        "NAV_RIGHT_A",
        "RHAZ_LEFT_A",
        "RHAZ_RIGHT_A",
        "CHEMCAM",
        "MARDI_2",
        "MAHLI_2",
        "MAST_2",
      ];
      const all: [string, number][] = [
        ...withPhotos,
        ...without.map((c): [string, number] => [c, 0]),
      ];
      return json(route, {
        items: all.map(([code, n]) => ({
          code,
          name: code.replaceAll("_", " "),
          total_photos: n,
        })),
      });
    }
    if ((m = p.match(/^\/rovers\/(\w+)$/))) {
      const r = ROVERS.find((x) => x.id === m![1]);
      return r
        ? json(route, r)
        : json(
            route,
            { error: { code: "not_found", message: "no such rover", details: null } },
            404,
          );
    }
    if ((m = p.match(/^\/rovers\/(curiosity|perseverance)\/traverse$/))) {
      return json(route, {
        type: "FeatureCollection",
        rover: m[1],
        available: true,
        updated_at: "2026-10-28T15:05:03Z",
        source_max_sol: 60,
        features: STOPS.slice(1).map((s, i) => ({
          type: "Feature",
          geometry: {
            type: "LineString",
            coordinates: [
              [STOPS[i]!.lon, STOPS[i]!.lat],
              [s.lon, s.lat],
            ],
          },
          properties: { sol: s.sol, length_m: 20 },
        })),
      });
    }
    if ((m = p.match(/^\/rovers\/(curiosity|perseverance)\/location$/))) {
      return json(route, {
        rover: m[1],
        available: true,
        updated_at: "2026-10-28T15:05:06Z",
        // the positions end before the photos do: the note under the map is shown
        source_max_sol: 60,
        items: url.searchParams.get("latest") === "true" ? [STOPS.at(-1)] : STOPS,
      });
    }
    if (p === "/rovers/perseverance/samples") {
      return json(route, {
        rover: "perseverance",
        source_url: "https://science.nasa.gov/mission/mars-2020-perseverance/mars-rock-samples/",
        source_updated_at: null,
        updated_at: null,
        // the legend of the map then shows "Sample sealed here" (it is what made it wrap on the live site)
        items: [20, 40].map((sol, i) => ({
          number: i + 1,
          name: `Sample ${i + 1}`,
          feature_name: null,
          sampling_location: "Jezero",
          status: "on_rover",
          current_location: "On the rover",
          sample_type: "rock_core",
          sample_type_label: "Rock core",
          rock_type: null,
          sealed_on: "2021-08-06",
          sol,
          height_cm: null,
          height_note: null,
          dossier_url: null,
          total_photos: 5,
          location: {
            sol,
            site: i + 2,
            drive: i * 4 + 4,
            lat: 18.001,
            lon: 77.002,
            elev_geoid: -2500,
            match: "by_sol",
          },
        })),
      });
    }
    return json(
      route,
      { error: { code: "not_found", message: `no mock for ${p}`, details: null } },
      404,
    );
  });
}

export type MockStop = (typeof STOPS)[number];

/** One stop of a route with its numbers spelled out. */
export const stopAt = (
  sol: number,
  site: number,
  drive: number,
  lon: number,
  lat: number,
): MockStop => ({ ...STOPS[0]!, sol, site, drive, lon, lat });

/**
 * Replaces the route of one rover (traverse and location answers) with the given stops, and empties the sample list
 * of Perseverance so that no sample markers get in the way. Call it after `mockApi`: the later route wins.
 */
export async function mockRoute(page: Page, roverId: string, stops: MockStop[]) {
  const last = stops.at(-1)!;
  await page.route(
    (url) => url.pathname === `/api/v2/rovers/${roverId}/traverse`,
    (r) =>
      json(r, {
        type: "FeatureCollection",
        rover: roverId,
        available: true,
        updated_at: "2026-10-28T15:05:03Z",
        source_max_sol: last.sol,
        features: stops.slice(1).map((s, i) => ({
          type: "Feature",
          geometry: {
            type: "LineString",
            coordinates: [
              [stops[i]!.lon, stops[i]!.lat],
              [s.lon, s.lat],
            ],
          },
          properties: { sol: s.sol, length_m: 20 },
        })),
      }),
  );
  await page.route(
    (url) => url.pathname === `/api/v2/rovers/${roverId}/location`,
    (r) =>
      json(r, {
        rover: roverId,
        available: true,
        updated_at: "2026-10-28T15:05:06Z",
        source_max_sol: last.sol,
        items: new URL(r.request().url()).searchParams.get("latest") === "true" ? [last] : stops,
      }),
  );
  await page.route(
    (url) => url.pathname === "/api/v2/rovers/perseverance/samples",
    (r) =>
      json(r, {
        rover: "perseverance",
        source_url: "https://science.nasa.gov/mission/mars-2020-perseverance/mars-rock-samples/",
        source_updated_at: null,
        updated_at: null,
        items: [],
      }),
  );
}

export const isMobile = () => test.info().project.name === "mobile";
export const serious = async (page: Page) => {
  const res = await new AxeBuilder({ page }).analyze();
  return res.violations
    .filter((v) => v.impact === "serious" || v.impact === "critical")
    .map(
      (v) =>
        `${v.impact} ${v.id}: ${v.help} [${v.nodes.map((n) => n.target.join(" ")).join("; ")}]`,
    );
};

export const rectOf = (el: Locator) =>
  el.evaluate((n) => {
    const b = n.getBoundingClientRect();
    return { top: b.top, bottom: b.bottom, left: b.left, right: b.right, height: b.height };
  });
export const topOf = async (el: Locator) => (await rectOf(el)).top;
/** Bottom edge of the sticky header: what scrolled-to elements must not hide behind. */
export const headerBottom = (page: Page) =>
  page.locator(".site-header").evaluate((n) => n.getBoundingClientRect().bottom);
/** Two animation frames: whatever a click or a key press was going to do on this page has been done. */
export const settleFrames = (page: Page) =>
  page.evaluate(
    () => new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))),
  );

export const pickerButton = (page: Page, prefix: "search" | "stats") =>
  page.locator(`button[aria-controls="${prefix}-cameras"]`);

/** Opens the folded filter panel of a phone, if it is folded. */
export async function openFilters(page: Page, formId: string) {
  const toggle = page
    .getByTestId(formId)
    .getByRole("button", { name: /filters/i })
    .first();
  // a wide screen shows the form unfolded and may have no toggle at all
  if (!(await toggle.count())) return;
  if ((await toggle.getAttribute("aria-expanded")) === "false") await toggle.click();
}

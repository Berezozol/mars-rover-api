// The `rovers` rule, unknown rovers, a sol without anything, and the links of /mars.
import { render, screen, waitFor } from "@testing-library/preact";
import { describe, expect, it } from "vitest";
import { App } from "../src/App";
import { resolveHead } from "../src/seo/head";
import { PAGES } from "../src/seo/pages";
import { apiError, mockApi, page, photo } from "./helpers";
import { radiationResponse } from "./fixtures/radiation";
import { openReport, RAD, RADH, reportPath, WXD } from "./solreport-helpers";
import { currentHead, roverPageRoutes, serverHead, SITE } from "./seo-helpers";

const MAP_LEAD = /has driven on Mars/;

function open(path: string) {
  mockApi(roverPageRoutes());
  window.history.replaceState(null, "", path);
  serverHead({ title: "Sol Index", siteBase: true });
  render(<App />);
}

const oneH1 = () => {
  const headings = screen.getAllByRole("heading", { level: 1 });
  expect(headings).toHaveLength(1);
  return headings[0]!.textContent;
};

describe("a page a rover has nothing for", () => {
  it("the Opportunity route map is noindex, without canonical and lead", async () => {
    open("/rovers/opportunity/map");
    await waitFor(() =>
      expect(currentHead()).toMatchObject({
        title: "Opportunity route map on Mars — Sol Index",
        canonical: null,
        robots: "noindex, follow",
      }),
    );
    await waitFor(() => expect(screen.queryByRole("status", { name: /loading/i })).toBeNull());
    oneH1();
    expect(screen.queryByText(MAP_LEAD)).toBeNull();
  });

  it("the Curiosity route map is indexable and has its lead", async () => {
    open("/rovers/curiosity/map");
    await waitFor(() =>
      expect(currentHead()).toMatchObject({
        title: "Curiosity route map on Mars — Sol Index",
        canonical: `${SITE}/rovers/curiosity/map`,
        robots: null,
      }),
    );
    expect(await screen.findByText(MAP_LEAD)).toBeTruthy();
    oneH1();
  });

  it("/rovers/foo is not found: noindex, no canonical, one h1", async () => {
    open("/rovers/foo");
    await screen.findByRole("heading", { level: 1, name: "Rover not found" });
    oneH1();
    await waitFor(() =>
      expect(currentHead()).toMatchObject({
        title: "Page not found — Sol Index",
        canonical: null,
        robots: "noindex, follow",
      }),
    );
  });
});

describe("sol conditions", () => {
  const PHOTOS = "/api/v2/rovers/curiosity/photos";
  const path = reportPath("curiosity", 2);

  function openSol2(total: number) {
    serverHead({ title: "Sol Index", siteBase: true });
    openReport(path, {
      [WXD("curiosity", 2)]: apiError(404, "sol_not_found", "No weather data for sol 2"),
      [RADH(2)]: apiError(404, "sol_not_found", "No radiation data for sol 2"),
      [RAD]: radiationResponse([]),
      [PHOTOS]: page(total ? [photo(1, { rover: "curiosity", sol: 2 })] : [], total, 1, 1),
    });
  }

  it("a sol with neither weather nor photos is noindex, without canonical", async () => {
    openSol2(0);
    await waitFor(() =>
      expect(currentHead()).toMatchObject({
        title: "Curiosity weather on Mars, sol 2 — Sol Index",
        canonical: null,
        robots: "noindex, follow",
      }),
    );
    oneH1();
  });

  it("a sol without weather but with photos is indexable", async () => {
    openSol2(4);
    await waitFor(() =>
      expect(currentHead()).toMatchObject({
        canonical: `${SITE}${path}`,
        robots: null,
      }),
    );
    oneH1();
  });
});

describe("the links of /mars", () => {
  it("lead to the route maps of Curiosity and Perseverance only", () => {
    const head = resolveHead({ pages: PAGES }, "/mars", "", {}, SITE);
    expect(head.links?.map((l) => l.href)).toEqual([
      "/rovers/curiosity/map",
      "/rovers/perseverance/map",
      "/",
    ]);
  });
});

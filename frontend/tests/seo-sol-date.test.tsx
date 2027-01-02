// AC-14, AC-16: a sol that spans two Earth dates keeps the date of the server's HTML (the first one),
// although the photos are listed newest first.
import { render, screen, waitFor } from "@testing-library/preact";
import { describe, expect, it } from "vitest";
import { App } from "../src/App";
import { captureServerPage } from "../src/seo/head";
import { curiosity, manifest, mockApi, page, photo } from "./helpers";
import { currentHead, roverPageRoutes, serverBlock, serverHead, SITE } from "./seo-helpers";

const TITLE = "Curiosity photos, sol 5056 (2026-10-26) — Sol Index";
const DESCRIPTION = "2 raw photos taken by Curiosity on Martian day 5056, 2026-10-26 on Earth.";
const CANONICAL = `${SITE}/rovers/curiosity?sol=5056`;
const PHOTOS = [
  photo(2, { rover: "curiosity", sol: 5056, earth_date: "2026-10-27" }),
  photo(1, { rover: "curiosity", sol: 5056, earth_date: "2026-10-26" }),
];
const ENTRY = { sol: 5056, earth_date: "2026-10-26", total_photos: 2, cameras: [] };

function open(items: typeof PHOTOS, manifestAnswer: unknown) {
  mockApi({
    ...roverPageRoutes(),
    "/api/v2/rovers/curiosity/photos": page(items, 2),
    "/api/v2/rovers/curiosity/manifest": manifestAnswer as object,
  });
  serverHead({ title: TITLE, description: DESCRIPTION, canonical: CANONICAL, siteBase: true });
  const root = serverBlock("Curiosity photos, sol 5056", [DESCRIPTION]);
  captureServerPage(root);
  root.textContent = "";
  window.history.replaceState(null, "", "/rovers/curiosity?sol=5056");
  const titles: string[] = [];
  const seen = new MutationObserver(() => titles.push(document.title));
  seen.observe(document.head, { childList: true, subtree: true, characterData: true });
  render(<App />, { container: root });
  return titles;
}

/** Both dates are decided only when the results line names one. */
const settled = () =>
  waitFor(() => expect(document.getElementById("result-sub")?.textContent).toMatch(/2026-/));

describe("the date of a sol with two Earth dates", () => {
  it("is the first one in the title, description, lead and results line", async () => {
    // Only the newer photo is on this page of the list, so the list cannot tell the date.
    const titles = open([PHOTOS[0]!], manifest(curiosity, [ENTRY]));
    await settled();
    expect(currentHead()).toMatchObject({ title: TITLE, description: DESCRIPTION });
    expect(screen.getByText(DESCRIPTION)).toBeTruthy();
    expect(document.getElementById("result-sub")!.textContent).toContain("2026-10-26");
    expect(titles.filter((t) => t.includes("2026-10-27"))).toEqual([]);
  });

  it("falls back to the oldest listed photo when the manifest does not answer", async () => {
    open(PHOTOS, () => new Response("{}", { status: 503 }));
    await settled();
    expect(screen.getByText(DESCRIPTION)).toBeTruthy();
    expect(document.getElementById("result-sub")!.textContent).toContain("2026-10-26");
    expect(currentHead()).toMatchObject({ title: TITLE, description: DESCRIPTION });
  });
});

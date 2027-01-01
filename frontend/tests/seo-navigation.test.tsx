// AC-16: in-app navigation `/` -> rover -> sol -> photo -> Back keeps title, description, canonical
// and robots right for the current address. The first page is `/`, with the server's head and block.
import { fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { describe, expect, it } from "vitest";
import { App } from "../src/App";
import { captureServerPage } from "../src/seo/head";
import {
  curiosity,
  detail,
  ingenuity,
  mockApi,
  page,
  perseverance,
  photo,
  spirit,
} from "./helpers";
import { currentHead, serverHead, SITE } from "./seo-helpers";

const ROVERS = [perseverance, curiosity, spirit, ingenuity];
const TOTAL_DESCRIPTION =
  "Browse more than 1.9 million unprocessed photos from Mars taken by Curiosity, Perseverance, " +
  "Opportunity, Spirit and the Ingenuity helicopter. Pick a Martian day, an Earth date or a camera. " +
  "Free and unofficial.";

const HOME = {
  title: "Mars photos: raw images from the Mars rovers — Sol Index",
  description: TOTAL_DESCRIPTION,
  canonical: `${SITE}/`,
  robots: null,
};
const ROVER = {
  title: "Curiosity photos from Mars — Sol Index",
  description:
    "1,184,530 raw photos taken by Curiosity on Mars, up to sol 5066. Landed on 2012-08-06.",
  canonical: `${SITE}/rovers/curiosity`,
  robots: null,
};
const SOL = {
  title: "Curiosity photos, sol 5065 (2026-11-06) — Sol Index",
  description: "1 raw photos taken by Curiosity on Martian day 5065, 2026-11-06 on Earth.",
  canonical: `${SITE}/rovers/curiosity?sol=5065`,
  robots: null,
};
const PHOTO = {
  title: "Curiosity, SuperCam Remote Micro Imager, sol 5065 — photo 7 — Sol Index",
  description:
    "Mars photo taken by Curiosity with SuperCam Remote Micro Imager on sol 5065, 2026-11-06. " +
    "Credit: NASA/JPL-Caltech/LANL/CNES/IRAP.",
  canonical: `${SITE}/photos/7`,
  robots: null,
};

const onCuriosity = (sol: number) => photo(sol === 5065 ? 7 : 8, { rover: "curiosity", sol });

function routes() {
  mockApi({
    "/api/v2/rovers": { items: ROVERS },
    "/api/v2/rovers/ingenuity/flights": { items: [] },
    "/api/v2/rovers/perseverance/photos/latest": {
      sol: 2031,
      items: [],
      page: 1,
      per_page: 6,
      total: 0,
    },
    "/api/v2/rovers/curiosity/photos": (url: URL) =>
      page([onCuriosity(Number(url.searchParams.get("sol") ?? 5066))], 1),
    "/api/v2/rovers/curiosity/cameras": { items: [] },
    "/api/v2/rovers/curiosity/manifest": { rover: curiosity, sols: [] },
    "/api/v2/photos/7": detail(7, { rover: "curiosity", sol: 5065 }),
  });
}

const expectHead = (expected: typeof HOME) =>
  waitFor(() => expect(currentHead()).toEqual(expected));
const at = (address: string) =>
  waitFor(() => expect(window.location.pathname + window.location.search).toContain(address));

describe("AC-16 the head follows in-app navigation", () => {
  it("AC-16 / -> rover -> sol -> photo -> Back, Back, Back", async () => {
    routes();
    serverHead({ ...HOME, robots: undefined });
    const root = document.body.appendChild(document.createElement("div"));
    root.innerHTML = `<div class="page-lead"><h1>Mars photos</h1><p>${TOTAL_DESCRIPTION}</p></div>`;
    captureServerPage(root);
    root.textContent = "";
    render(<App />, { container: root });

    await expectHead(HOME);

    fireEvent.click(await screen.findByRole("link", { name: "Latest sol 5066" }));
    await at("/rovers/curiosity");
    await screen.findByRole("link", { name: "Previous sol" });
    await expectHead(ROVER);

    fireEvent.click(screen.getAllByRole("link", { name: "Previous sol" })[0]!);
    await at("/rovers/curiosity?sol=5065");
    await expectHead(SOL);

    const tile = await waitFor(() => {
      const a = root.querySelector('a[href^="/photos/7"]');
      expect(a).toBeTruthy();
      return a!;
    });
    fireEvent.click(tile);
    await at("/photos/7");
    await expectHead(PHOTO);

    window.history.back();
    await at("/rovers/curiosity?sol=5065");
    await expectHead(SOL);

    window.history.back();
    await waitFor(() => expect(window.location.search).toBe(""));
    await expectHead(ROVER);

    window.history.back();
    await waitFor(() => expect(window.location.pathname).toBe("/"));
    await expectHead(HOME);
    root.remove();
  });
});

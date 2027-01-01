// AC-16 when the first page opened is noindex (`/status`): there is no canonical to take the site
// address from, so it comes from `<meta name="site-base">`. A file of its own: `head.ts` keeps the
// address in module state.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { describe, expect, it } from "vitest";
import { App } from "../src/App";
import { curiosity, ingenuity, mockApi, perseverance, spirit } from "./helpers";
import { currentHead, serverHead, SITE } from "./seo-helpers";

describe("AC-16 the head after a noindex first page", () => {
  it("AC-16 /status -> / -> Back: canonical comes from site-base, noindex is dropped and restored", async () => {
    mockApi({
      "/api/v2/rovers": { items: [perseverance, curiosity, spirit, ingenuity] },
      "/api/v2/rovers/ingenuity/flights": { items: [] },
      "/api/v2/rovers/perseverance/photos/latest": {
        sol: 2031,
        items: [],
        page: 1,
        per_page: 6,
        total: 0,
      },
      "/health/sync": { status: "ok", rovers: [] },
    });
    window.history.replaceState(null, "", "/status");
    serverHead({ title: "Status — Sol Index", robots: "noindex, follow", siteBase: true });
    render(<App />);

    await screen.findByRole("heading", { level: 1, name: "Status" });
    expect(currentHead().canonical).toBeNull();
    expect(currentHead().robots).toBe("noindex, follow");

    const banner = screen.getByRole("banner");
    fireEvent.click(within(banner).getAllByRole("link", { name: /Sol Index/ })[0]!);
    await waitFor(() => expect(window.location.pathname).toBe("/"));
    await waitFor(() =>
      expect(currentHead()).toMatchObject({
        title: "Mars photos: raw images from the Mars rovers — Sol Index",
        canonical: `${SITE}/`,
        robots: null,
      }),
    );

    window.history.back();
    await waitFor(() => expect(window.location.pathname).toBe("/status"));
    await waitFor(() =>
      expect(currentHead()).toMatchObject({
        title: "Status — Sol Index",
        canonical: null,
        robots: "noindex, follow",
      }),
    );
  });
});

// Stage 25, P2-5 of docs/reviews/2026-12-17-mars-mockup.md (the rover maps, wave 3 of the plan): a rover map without
// stops sends "Whole Mars" to /mars centred on the landing site of that rover. Depends on part 3.1 (frontend-dev).
import { render, screen } from "@testing-library/preact";
import { describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { LANDING_SITES } from "../src/lib/landingSites";
import { mockApi, perseverance, spirit } from "./helpers";

vi.mock("@google/model-viewer", () => ({}));

describe("mars P2-5: 'Whole Mars' from a rover map without stops", () => {
  it("Spirit (no location data) -> /mars centred on the landing site of Spirit", async () => {
    mockApi({
      "/api/v2/rovers": { items: [perseverance, spirit] },
      "/api/v2/rovers/spirit/traverse": {
        type: "FeatureCollection",
        rover: "spirit",
        available: false,
        updated_at: null,
        source_max_sol: null,
        features: [],
      },
      "/api/v2/rovers/spirit/location": {
        rover: "spirit",
        available: false,
        updated_at: null,
        source_max_sol: null,
        items: [],
      },
    });
    window.history.replaceState(null, "", "/rovers/spirit/map");
    render(<App />);
    const link = await screen.findByRole("link", { name: /whole mars/i });
    const url = new URL(link.getAttribute("href") ?? "", "http://localhost");
    const site = LANDING_SITES.find((s) => s.rover === "spirit")!;
    expect(url.pathname).toBe("/mars");
    expect(Number(url.searchParams.get("lat"))).toBeCloseTo(site.lat, 1);
    expect(Number(url.searchParams.get("lon"))).toBeCloseTo(site.lon, 1);
  });
});

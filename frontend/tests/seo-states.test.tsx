// Exactly one `h1` in the loading, loaded and error states of /status, the timeline and the flights.
import { render, screen, waitFor } from "@testing-library/preact";
import { describe, expect, it } from "vitest";
import { App } from "../src/App";
import { apiError, mockApi } from "./helpers";
import { roverPageRoutes } from "./seo-helpers";

const down = () => apiError(503, "db_unavailable", "Database is unavailable");
const HEALTH = { status: "ok", rovers: [] };

interface Case {
  path: string;
  h1: string;
  /** The call that is held while loading and fails in the error state. */
  call: string;
  ok: object;
  /** Something only the loaded page shows. */
  loaded: () => Promise<unknown>;
}

const CASES: Case[] = [
  {
    path: "/status",
    h1: "Status",
    call: "/health/sync",
    ok: HEALTH,
    loaded: () => screen.findByTestId("status-overall"),
  },
  {
    path: "/rovers/curiosity/timeline",
    h1: "Curiosity mission timeline",
    call: "/api/v2/rovers",
    ok: roverPageRoutes()["/api/v2/rovers"]!,
    loaded: () => waitFor(() => expect(screen.queryByRole("status")).toBeNull()),
  },
  {
    path: "/rovers/ingenuity/flights",
    h1: "Ingenuity flights",
    call: "/api/v2/rovers/ingenuity/flights",
    ok: { items: [] },
    loaded: () => waitFor(() => expect(screen.queryByRole("status")).toBeNull()),
  },
];

function open(c: Case, answer: object | (() => Response | Promise<Response>)) {
  mockApi({ ...roverPageRoutes(), "/health/sync": HEALTH, [c.call]: answer });
  window.history.replaceState(null, "", c.path);
  render(<App />);
}

const expectOneH1 = (name: string) => {
  const headings = screen.getAllByRole("heading", { level: 1 });
  expect(headings.map((h) => h.textContent?.trim())).toEqual([name]);
};

describe.each(CASES)("one h1 on $path", (c) => {
  it("while loading", async () => {
    open(c, () => new Promise<Response>(() => {}));
    await screen.findByRole("status");
    expectOneH1(c.h1);
  });

  it("loaded", async () => {
    open(c, c.ok);
    await c.loaded();
    expectOneH1(c.h1);
  });

  it("failed", async () => {
    // `/health/sync` reads the body at any status: only an unreadable answer is an error there.
    open(c, c.path === "/status" ? () => new Response("down", { status: 502 }) : down);
    await screen.findByRole("alert");
    expectOneH1(c.h1);
  });
});

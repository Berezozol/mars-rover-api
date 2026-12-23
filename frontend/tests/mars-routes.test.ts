// Stage 25, AC-13 (vitest part): `/mars` is in the table of interface routes and so in `dist/routes.json`, which the
// server reads to answer 200 or a real 404 (mechanism of docs/proposals/site-404.md). The server side is an api test.
import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { matchRoute } from "../src/router";
import { ROUTE_TABLE, routesJson } from "../src/routeTable";

interface Doc {
  routes: string[];
}
const doc = JSON.parse(
  existsSync("dist/routes.json") ? readFileSync("dist/routes.json", "utf-8") : routesJson(),
) as Doc;

describe("mars AC-13: routes", () => {
  it("ROUTE_TABLE has /mars", () => {
    expect(ROUTE_TABLE.map((r) => r.template)).toContain("/mars");
  });

  it("the routes document lists /mars", () => {
    expect(doc.routes).toContain("/mars");
    expect(JSON.parse(routesJson()).routes).toContain("/mars");
  });

  it("/mars is a known route, with or without a query", () => {
    expect(matchRoute("/mars").name).not.toBe("notfound");
    // the query is not part of the path: the router sees the same path
    expect(matchRoute(new URL("http://x/mars?lat=1").pathname).name).toBe(matchRoute("/mars").name);
  });

  it("/mars/x is not a route (the server answers 404)", () => {
    expect(matchRoute("/mars/x").name).toBe("notfound");
    expect(doc.routes.some((t) => t.startsWith("/mars/"))).toBe(false);
  });
});

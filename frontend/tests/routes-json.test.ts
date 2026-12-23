// owner-2-7 AC-5 / AC-6 (docs/proposals/frontend-owner-decisions-2-7.md; format and matching rules:
// docs/proposals/site-404.md section 6). The server reads `dist/routes.json`; here the file (after a build) or, when
// there is none, the same document built by the module the Vite plugin uses (`src/routeTable.ts`) is checked
// against the section-6 rules, which are implemented below independently of `matchRoute`.
import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { matchRoute } from "../src/router";
import { routesJson } from "../src/routeTable";

interface Param {
  kind?: string;
  pattern?: string;
  max?: number;
  enum?: string[];
}
interface Doc {
  version: number;
  routes: string[];
  params: Record<string, Param>;
}

const DIST = "dist/routes.json";
const fromBuild = existsSync(DIST);
const raw = fromBuild ? readFileSync(DIST, "utf-8") : routesJson();
const doc = JSON.parse(raw) as Doc;

/** Section 6, the frontend side: `kind: rover` accepts any value (the page shows "Rover not found" itself). */
function decide(path: string, d: Doc = doc): boolean {
  const decode = (s: string) => {
    try {
      return decodeURIComponent(s);
    } catch {
      return s;
    }
  };
  const parts = path
    .split("/")
    .filter((p) => p !== "")
    .map(decode);
  return d.routes.some((template) => {
    const want = template.split("/").filter((p) => p !== "");
    if (want.length !== parts.length) return false;
    return want.every((w, i) => {
      const got = parts[i]!;
      if (!(w.startsWith("{") && w.endsWith("}"))) return w === got; // literal: exact, case-sensitive
      const spec = d.params[w.slice(1, -1)];
      if (!spec) return false;
      if (spec.kind === "rover") return got.length > 0;
      if (spec.enum) return spec.enum.includes(got);
      if (spec.pattern) {
        if (!new RegExp(spec.pattern).test(got)) return false;
        return spec.max === undefined || Number(got) <= spec.max;
      }
      return false;
    });
  });
}

const TEMPLATES = [
  "/",
  "/rovers/{rover}",
  "/rovers/{rover}/timeline",
  "/rovers/{rover}/map",
  "/rovers/{rover}/flights",
  "/rovers/{rover}/samples",
  "/rovers/{rover}/sols/{sol}/conditions",
  "/photos/{photo_id}",
  "/data",
  "/data/{data_set}",
  "/search",
  "/stats",
  "/status",
  "/keys",
  "/keys/confirm",
  "/keys/manage",
  "/keys/delete",
  "/mars",
];

describe(`owner-2-7 AC-5 routes.json (${fromBuild ? "dist/routes.json" : "built from src/routeTable.ts"})`, () => {
  it("owner-2-7 AC-5 has version 1 and exactly the three top-level keys", () => {
    expect(doc.version).toBe(1);
    expect(Object.keys(doc).sort()).toEqual(["params", "routes", "version"]);
  });

  it("owner-2-7 AC-5 lists the 17 templates of site-404.md section 6 and /mars (stage 25, AC-13)", () => {
    expect(doc.routes).toHaveLength(18);
    expect([...doc.routes].sort()).toEqual([...TEMPLATES].sort());
  });

  it("owner-2-7 AC-5 params: rover kind, sol pattern and max, photo_id pattern, data_set enum", () => {
    expect(doc.params).toEqual({
      rover: { kind: "rover" },
      sol: { pattern: "^(0|[1-9][0-9]{0,9})$", max: 2147483647 },
      photo_id: { pattern: "^[1-9][0-9]{0,9}$" },
      data_set: { enum: ["samples", "radiation", "weather"] },
    });
  });

  it("owner-2-7 AC-5 every placeholder of a template has a parameter rule", () => {
    for (const t of doc.routes) {
      for (const m of t.matchAll(/\{(\w+)\}/g))
        expect(doc.params[m[1]!], `${t} ${m[1]}`).toBeTruthy();
    }
  });

  it("owner-2-7 AC-5 a built file is the document of the module the plugin uses (not a separate list)", () => {
    expect(doc).toEqual(JSON.parse(routesJson()));
  });
});

const OK = [
  "/",
  "/rovers/curiosity",
  "/rovers/curiosity/timeline",
  "/rovers/curiosity/map",
  "/rovers/curiosity/flights",
  "/rovers/curiosity/samples",
  "/rovers/curiosity/sols/1000/conditions",
  "/rovers/curiosity/sols/0/conditions",
  "/rovers/curiosity/sols/2147483647/conditions",
  "/photos/1",
  "/photos/9999999999",
  "/data",
  "/data/weather",
  "/data/radiation",
  "/data/samples",
  "/search",
  "/stats",
  "/status",
  "/keys",
  "/keys/confirm",
  "/keys/manage",
  "/keys/delete",
  "/search/",
  "//search",
  "/rovers/%63uriosity",
  "/rovers/Curiosity",
  "/rovers/%E0%A4%A", // a malformed escape stays as it is; the rover is any value for the frontend
];
const NOT_FOUND = [
  "/nope",
  "/rovers",
  "/rovers/curiosity/nope",
  "/photos/abc",
  "/photos/0",
  "/photos/01",
  "/photos/12345678901",
  "/rovers/curiosity/sols/-1/conditions",
  "/rovers/curiosity/sols/2147483648/conditions",
  "/rovers/curiosity/sols/01/conditions",
  "/rovers/curiosity/sols/1000",
  "/data/nope",
  "/data/Weather",
  "/keys/nope",
  "/search/extra",
  "/Search",
  "/rovers/curiosity/Timeline",
];

describe("owner-2-7 AC-6 routes.json decision equals matchRoute", () => {
  for (const path of OK) {
    it(`owner-2-7 AC-6 ${path} -> 200`, () => {
      expect(decide(path)).toBe(true);
      expect(matchRoute(path).name).not.toBe("notfound");
    });
  }
  for (const path of NOT_FOUND) {
    it(`owner-2-7 AC-6 ${path} -> notfound`, () => {
      expect(decide(path)).toBe(false);
      expect(matchRoute(path).name).toBe("notfound");
    });
  }

  it("owner-2-7 AC-6 the two agree on every path of both sets", () => {
    for (const path of [...OK, ...NOT_FOUND]) {
      expect(decide(path), path).toBe(matchRoute(path).name !== "notfound");
    }
  });

  it("owner-2-7 AC-6 matchRoute keeps its output: rover lower-cased, sol a number, id a string", () => {
    expect(matchRoute("/rovers/Curiosity")).toEqual({ name: "photos", rover: "curiosity" });
    expect(matchRoute("/rovers/%63uriosity/map")).toEqual({ name: "map", rover: "curiosity" });
    expect(matchRoute("/rovers/curiosity/sols/1000/conditions")).toEqual({
      name: "solReport",
      rover: "curiosity",
      sol: 1000,
    });
    expect(matchRoute("/photos/42")).toEqual({ name: "photo", id: "42" });
    expect(matchRoute("/data/radiation")).toEqual({ name: "dataSet", set: "radiation" });
    expect(matchRoute("/")).toEqual({ name: "home" });
    expect(matchRoute("/keys/delete")).toEqual({ name: "keysDelete" });
  });

  it("owner-2-7 AC-6 the test-side matcher itself rejects a wrong table (guards the guard)", () => {
    const broken: Doc = { ...doc, routes: doc.routes.filter((r) => r !== "/status") };
    expect(decide("/status", broken)).toBe(false);
    expect(decide("/status")).toBe(true);
  });
});

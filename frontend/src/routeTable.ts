// The one table of interface routes. `matchRoute` (router.tsx) parses paths by it and the build
// emits it as `dist/routes.json` (vite.config.ts), which the server reads to answer a real 404
// (docs/proposals/site-404.md, section 6). No DOM and no runtime imports: the Vite config loads it.
import type { RouteMatch } from "./router";

export type DataSet = "samples" | "radiation" | "weather";
export const DATA_SETS: DataSet[] = ["samples", "radiation", "weather"];

export interface RouteParam {
  /** `rover`: any known rover, case-insensitive (the server checks its registry; the page itself
   *  shows "Rover not found" for an unknown one). */
  kind?: "rover";
  pattern?: string;
  max?: number;
  enum?: string[];
}

export const ROUTE_PARAMS: Record<string, RouteParam> = {
  rover: { kind: "rover" },
  sol: { pattern: "^(0|[1-9][0-9]{0,9})$", max: 2147483647 },
  photo_id: { pattern: "^[1-9][0-9]{0,9}$" },
  data_set: { enum: [...DATA_SETS] },
};

type Params = Record<string, string>;

export const ROUTE_TABLE: { template: string; build: (p: Params) => RouteMatch }[] = [
  { template: "/", build: () => ({ name: "home" }) },
  { template: "/rovers/{rover}", build: (p) => ({ name: "photos", rover: p.rover! }) },
  { template: "/rovers/{rover}/timeline", build: (p) => ({ name: "timeline", rover: p.rover! }) },
  { template: "/rovers/{rover}/map", build: (p) => ({ name: "map", rover: p.rover! }) },
  { template: "/rovers/{rover}/flights", build: (p) => ({ name: "flights", rover: p.rover! }) },
  { template: "/rovers/{rover}/samples", build: (p) => ({ name: "samples", rover: p.rover! }) },
  {
    template: "/rovers/{rover}/sols/{sol}/conditions",
    build: (p) => ({ name: "solReport", rover: p.rover!, sol: Number(p.sol) }),
  },
  { template: "/photos/{photo_id}", build: (p) => ({ name: "photo", id: p.photo_id! }) },
  { template: "/data", build: () => ({ name: "data" }) },
  {
    template: "/data/{data_set}",
    build: (p) => ({ name: "dataSet", set: p.data_set as DataSet }),
  },
  { template: "/search", build: () => ({ name: "search" }) },
  { template: "/mars", build: () => ({ name: "mars" }) },
  { template: "/stats", build: () => ({ name: "stats" }) },
  { template: "/status", build: () => ({ name: "status" }) },
  { template: "/keys", build: () => ({ name: "keys" }) },
  { template: "/keys/confirm", build: () => ({ name: "keysConfirm" }) },
  { template: "/keys/manage", build: () => ({ name: "keysManage" }) },
  { template: "/keys/delete", build: () => ({ name: "keysDelete" }) },
];

const COMPILED = ROUTE_TABLE.map((r) => ({
  template: r.template,
  parts: r.template.split("/").filter(Boolean),
  build: r.build,
}));

// Patterns must be ^...$-anchored: the server matches them with Python `fullmatch`, here `test`.
const PATTERNS = new Map(
  Object.entries(ROUTE_PARAMS).flatMap(([name, spec]) =>
    spec.pattern ? [[name, new RegExp(spec.pattern)] as const] : [],
  ),
);

function accepts(name: string, value: string): boolean {
  const spec = ROUTE_PARAMS[name];
  if (!spec) return false;
  if (spec.kind === "rover") return value.length > 0;
  if (spec.enum) return spec.enum.includes(value);
  if (spec.pattern && !PATTERNS.get(name)!.test(value)) return false;
  return spec.max === undefined || Number(value) <= spec.max;
}

/** The template that fits already split and decoded path parts, with its parameters. */
export function matchTemplate(parts: string[]): { template: string; params: Params } | null {
  for (const route of COMPILED) {
    if (route.parts.length !== parts.length) continue;
    const params: Params = {};
    let ok = true;
    for (let i = 0; i < parts.length && ok; i++) {
      const expected = route.parts[i]!;
      const actual = parts[i]!;
      if (expected.startsWith("{")) {
        const name = expected.slice(1, -1);
        ok = accepts(name, actual);
        params[name] = name === "rover" ? actual.toLowerCase() : actual;
      } else {
        ok = expected === actual;
      }
    }
    if (ok) return { template: route.template, params };
  }
  return null;
}

/** Match already split and decoded path parts against the table; `null` if none fits. */
export function matchParts(parts: string[]): RouteMatch | null {
  const found = matchTemplate(parts);
  if (!found) return null;
  return ROUTE_TABLE.find((r) => r.template === found.template)!.build(found.params);
}

/** The `routes.json` document (`version` 1). */
export function routesJson(): string {
  const routes = ROUTE_TABLE.map((r) => r.template);
  return `${JSON.stringify({ version: 1, routes, params: ROUTE_PARAMS }, null, 2)}\n`;
}

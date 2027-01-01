// AC-17: `resolveHead` against the examples shared with the server (tests/fixtures/seo/cases.json).
// Each case compares only the keys present in `expect`; `lead: null` means the same as an empty list.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { resolveHead, type Facts, type Head, type Seo } from "../src/seo/head";

interface Case {
  name: string;
  path: string;
  query: string;
  facts: Facts;
  expect: Partial<Head>;
}

const shared = JSON.parse(
  readFileSync(resolve(__dirname, "../../tests/fixtures/seo/cases.json"), "utf8"),
) as { seo: Seo; base: string; cases: Case[] };

describe("AC-17 resolveHead and the shared examples", () => {
  it("AC-17 has the shared examples", () => {
    expect(shared.cases.length).toBeGreaterThanOrEqual(32);
  });

  it.each(shared.cases)("AC-17 $name", (c) => {
    const head = resolveHead(shared.seo, c.path, c.query, c.facts, shared.base);
    const keys = Object.keys(c.expect) as (keyof Head)[];
    const pick = (h: Partial<Head>) =>
      Object.fromEntries(keys.map((k) => [k, k === "lead" ? (h[k] ?? []) : h[k]]));
    expect(pick(head)).toEqual(pick(c.expect));
  });
});

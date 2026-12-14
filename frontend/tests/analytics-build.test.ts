import { afterEach, describe, expect, it } from "vitest";
import { build, createServer, type Rollup } from "vite";

// Stage 23 part A, AC-11: the script tag is in index.html of a production build with VITE_UMAMI_WEBSITE_ID,
// and in no other case (build without it, dev server). The build runs in memory (write: false).

const ID = "0b8c6f1e-4d7a-4a52-9c1e-5f3b2a7d9e10";
const ORIGINAL = process.env.VITE_UMAMI_WEBSITE_ID;

afterEach(() => {
  if (ORIGINAL === undefined) delete process.env.VITE_UMAMI_WEBSITE_ID;
  else process.env.VITE_UMAMI_WEBSITE_ID = ORIGINAL;
});

async function builtIndexHtml(): Promise<string> {
  const out = (await build({
    logLevel: "silent",
    build: { write: false },
  })) as Rollup.RollupOutput | Rollup.RollupOutput[];
  const outputs = Array.isArray(out) ? out.flatMap((o) => o.output) : out.output;
  const html = outputs.find((o) => o.fileName === "index.html");
  if (!html || html.type !== "asset") throw new Error("no index.html in the build output");
  return String(html.source);
}

const scriptTags = (html: string) => html.match(/<script\b[^>]*data-website-id[^>]*>/g) ?? [];

describe("analytics tag (AC-11)", () => {
  it(
    "AC-11 a build with VITE_UMAMI_WEBSITE_ID has exactly one tracker tag with the agreed attributes",
    { timeout: 180_000 },
    async () => {
      process.env.VITE_UMAMI_WEBSITE_ID = ID;
      const tags = scriptTags(await builtIndexHtml());
      expect(tags).toHaveLength(1);
      const tag = tags[0]!;
      expect(tag).toMatch(/\bdefer\b/);
      expect(tag).toContain('src="/_s/s.js"');
      expect(tag).toContain(`data-website-id="${ID}"`);
      expect(tag).toContain('data-host-url="https://solindex.net/_s"');
      expect(tag).toContain('data-auto-track="false"');
      expect(tag).toContain('data-do-not-track="true"');
      expect(tag).toContain('data-domains="solindex.net"');
      expect(tag).toContain('data-exclude-search="true"');
    },
  );

  it("AC-11 a build without the variable has no tracker tag", { timeout: 180_000 }, async () => {
    delete process.env.VITE_UMAMI_WEBSITE_ID;
    const html = await builtIndexHtml();
    expect(scriptTags(html)).toEqual([]);
    expect(html).not.toContain("/_s/s.js");
  });

  it("AC-11 the dev server never adds the tag, even with the variable set", async () => {
    process.env.VITE_UMAMI_WEBSITE_ID = ID;
    const server = await createServer({
      logLevel: "silent",
      server: { middlewareMode: true, hmr: false, watch: null },
      appType: "custom",
    });
    try {
      const html = await server.transformIndexHtml(
        "/",
        "<!doctype html><html><head><title>x</title></head><body></body></html>",
      );
      expect(html).not.toContain("/_s/s.js");
      expect(html).not.toContain("data-website-id");
    } finally {
      await server.close();
    }
  });
});

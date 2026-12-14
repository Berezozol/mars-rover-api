// AC-2 (csp-enforce): scripts/check-csp.mjs compares inline <script> hashes in dist with the
// script-src of the (web_csp) policy in a Caddyfile. Runs the script as a child process on temp files.
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

const SCRIPT = resolve(__dirname, "..", "scripts", "check-csp.mjs");

const sha = (code: string) =>
  `'sha256-${createHash("sha256").update(code, "utf8").digest("base64")}'`;

function caddyfile(header: string, hashes: string[], snippet = "web_csp"): string {
  const policy = `default-src 'self'; script-src 'self' ${hashes.join(" ")} 'wasm-unsafe-eval'; object-src 'none'`;
  return `(${snippet}) {\n\theader {args[0]} ?${header} "${policy}"\n}\n`;
}

let dir: string;
let dist: string;
let caddy: string;

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "check-csp-"));
  dist = join(dir, "dist");
  mkdirSync(dist);
  caddy = join(dir, "Caddyfile");
});

afterEach(() => {
  rmSync(dir, { recursive: true, force: true });
});

function put(rel: string, content: string) {
  const p = join(dist, rel);
  mkdirSync(dirname(p), { recursive: true });
  writeFileSync(p, content);
}

function run() {
  const r = spawnSync(process.execPath, [SCRIPT, "--caddyfile", caddy, "--dist", dist], {
    encoding: "utf8",
  });
  return { code: r.status, out: `${r.stdout}\n${r.stderr}` };
}

const page = (body: string) => `<!doctype html><html><head>${body}</head><body></body></html>`;

describe("check-csp", () => {
  it("AC-2: exits 0 when the inline script hash is in script-src", () => {
    const code = "document.documentElement.dataset.theme='dark'";
    put("index.html", page(`<script>${code}</script>`));
    writeFileSync(caddy, caddyfile("Content-Security-Policy", [sha(code)]));
    expect(run().code).toBe(0);
  });

  it("AC-2: exits 1 and names the file and the new hash when the script changed by one character", () => {
    const old = "document.documentElement.dataset.theme='dark'";
    const changed = "document.documentElement.dataset.theme='darK'";
    put("index.html", page(`<script>${changed}</script>`));
    writeFileSync(caddy, caddyfile("Content-Security-Policy", [sha(old)]));
    const { code, out } = run();
    expect(code).toBe(1);
    expect(out).toContain("index.html");
    expect(out).toContain(sha(changed));
  });

  it("AC-2: ignores <script src=...>", () => {
    const code = "window.a=1";
    put(
      "index.html",
      page(`<script type="module" src="/assets/app.js"></script><script>${code}</script>`),
    );
    writeFileSync(caddy, caddyfile("Content-Security-Policy", [sha(code)]));
    expect(run().code).toBe(0);
  });

  it("AC-2: checks html files in subfolders", () => {
    const ok = "window.a=1";
    const bad = "window.b=2";
    put("index.html", page(`<script>${ok}</script>`));
    put("nested/deep/page.html", page(`<script>${bad}</script>`));
    writeFileSync(caddy, caddyfile("Content-Security-Policy", [sha(ok)]));
    const { code, out } = run();
    expect(code).toBe(1);
    expect(out).toContain("page.html");
    expect(out).toContain(sha(bad));
  });

  it("AC-2: exits 2 when the Caddyfile has no web_csp snippet", () => {
    put("index.html", page("<script>window.a=1</script>"));
    writeFileSync(
      caddy,
      caddyfile("Content-Security-Policy", [sha("window.a=1")], "other_snippet"),
    );
    expect(run().code).toBe(2);
  });

  it("AC-2: reads the policy from the enforced Content-Security-Policy header", () => {
    const code = "window.a=1";
    put("index.html", page(`<script>${code}</script>`));
    writeFileSync(caddy, caddyfile("Content-Security-Policy", [sha(code)]));
    expect(run().code).toBe(0);
  });

  it("AC-2: a snippet with only Report-Only is not a policy (exit 2)", () => {
    const code = "window.a=1";
    put("index.html", page(`<script>${code}</script>`));
    writeFileSync(caddy, caddyfile("Content-Security-Policy-Report-Only", [sha(code)]));
    expect(run().code).toBe(2);
  });

  it("AC-2: finds the full policy after a header with only frame-ancestors", () => {
    const code = "window.a=1";
    put("index.html", page(`<script>${code}</script>`));
    writeFileSync(
      caddy,
      `(web_csp) {\n\theader {args[0]} ?Content-Security-Policy "frame-ancestors 'none'"\n` +
        `\theader {args[0]} ?Content-Security-Policy "default-src 'self'; script-src 'self' ${sha(code)}"\n}\n`,
    );
    expect(run().code).toBe(0);
  });

  it("AC-2: ignores commented header lines in the snippet", () => {
    const code = "window.a=1";
    put("index.html", page(`<script>${code}</script>`));
    writeFileSync(
      caddy,
      `(web_csp) {\n\t# header {args[0]} ?Content-Security-Policy "script-src 'self' ${sha(code)}"\n` +
        `\theader {args[0]} ?Content-Security-Policy "script-src 'self'"\n}\n`,
    );
    const { code: exit, out } = run();
    expect(exit).toBe(1);
    expect(out).toContain(sha(code));
  });

  it("AC-2: a commented-only policy is not found (exit 2)", () => {
    writeFileSync(
      caddy,
      `(web_csp) {\n\t# header {args[0]} ?Content-Security-Policy "script-src 'self'"\n}\n`,
    );
    put("index.html", page("<script>window.a=1</script>"));
    expect(run().code).toBe(2);
  });

  it("AC-2: checks <SCRIPT type=module defer> case-insensitively with attributes", () => {
    const bad = "window.m=1";
    put("index.html", page(`<SCRIPT type="module" defer>${bad}</SCRIPT>`));
    writeFileSync(caddy, caddyfile("Content-Security-Policy", []));
    const { code, out } = run();
    expect(code).toBe(1);
    expect(out).toContain(sha(bad));
  });

  it("AC-2: skips non-executable blocks (JSON, ld+json, template)", () => {
    put(
      "index.html",
      page(
        `<script type="application/json">{"a":1}</script>` +
          `<script type="application/ld+json">{"@context":"x"}</script>` +
          `<script type="text/template"><p>x</p></script>`,
      ),
    );
    writeFileSync(caddy, caddyfile("Content-Security-Policy", []));
    expect(run().code).toBe(0);
  });

  it("AC-2: speculationrules and importmap blocks need a hash", () => {
    const rules = '{"prerender":[]}';
    put("index.html", page(`<script type="speculationrules">${rules}</script>`));
    writeFileSync(caddy, caddyfile("Content-Security-Policy", []));
    const r = run();
    expect(r.code).toBe(1);
    expect(r.out).toContain(sha(rules));
    writeFileSync(caddy, caddyfile("Content-Security-Policy", [sha(rules)]));
    expect(run().code).toBe(0);
  });

  it("AC-2: CRLF and CR bodies hash like LF", () => {
    const lf = "var a=1;\nvar b=2;\n";
    put("index.html", page(`<script>${lf.replace(/\n/g, "\r\n")}</script>`));
    put("old.html", page(`<script>${lf.replace(/\n/g, "\r")}</script>`));
    writeFileSync(caddy, caddyfile("Content-Security-Policy", [sha(lf)]));
    expect(run().code).toBe(0);
  });

  it("AC-2: exits 2 when dist has no html files", () => {
    writeFileSync(caddy, caddyfile("Content-Security-Policy", []));
    expect(run().code).toBe(2);
  });

  it("AC-2: exits 2 when the snippet has no script-src", () => {
    put("index.html", page("<script>window.a=1</script>"));
    writeFileSync(
      caddy,
      `(web_csp) {\n\theader {args[0]} ?Content-Security-Policy "default-src 'self'"\n}\n`,
    );
    expect(run().code).toBe(2);
  });
});

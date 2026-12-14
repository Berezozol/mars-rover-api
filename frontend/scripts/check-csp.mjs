// Checks that every inline <script> in the built HTML has its 'sha256-...' source in the
// script-src of the (web_csp) policy in deploy/vps/Caddyfile.
// Usage: node scripts/check-csp.mjs [--caddyfile <path>] [--dist <dir>]
// Exit codes: 0 OK, 1 missing hashes, 2 policy (or input) not found.
import { createHash } from "node:crypto";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, "..", "..");

function parseArgs(argv) {
  const opts = {
    caddyfile: join(repoRoot, "deploy", "vps", "Caddyfile"),
    dist: join(repoRoot, "frontend", "dist"),
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--caddyfile" || arg === "--dist") {
      const value = argv[i + 1];
      if (value === undefined) fail(2, `Missing value for ${arg}`);
      opts[arg.slice(2)] = resolve(value);
      i += 1;
    } else {
      fail(2, `Unknown argument: ${arg}`);
    }
  }
  return opts;
}

function fail(code, message) {
  console.error(message);
  process.exit(code);
}

/** Returns the script-src directive tokens of the enforced (web_csp) policy, or null. */
function findScriptSrc(text) {
  const lines = text.split(/\r?\n/);
  const start = lines.findIndex((line) => /^\(web_csp\)\s*\{/.test(line));
  if (start === -1) return null;
  let end = lines.length;
  for (let i = start + 1; i < lines.length; i += 1) {
    if (/^\}/.test(lines[i])) {
      end = i;
      break;
    }
  }
  const block = lines
    .slice(start, end)
    .filter((line) => !/^\s*#/.test(line))
    .join("\n");
  // Only the enforced header counts; Report-Only must not satisfy the check.
  const header = /Content-Security-Policy\s+"([^"]*)"/g;
  for (const match of block.matchAll(header)) {
    const directive = match[1]
      .split(";")
      .map((part) => part.trim())
      .find((part) => /^script-src(\s|$)/.test(part));
    if (directive) return directive.split(/\s+/).slice(1);
  }
  return null;
}

function listHtml(dir) {
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...listHtml(full));
    else if (entry.name.endsWith(".html")) out.push(full);
  }
  return out;
}

const JS_TYPE =
  /^(?:(?:application|text)\/(?:x-)?(?:javascript|ecmascript|jscript|livescript)|module|importmap|speculationrules)$/;

function inlineScripts(html) {
  const scripts = [];
  for (const match of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gi)) {
    const attrs = match[1];
    if (/(^|\s)src\s*=/i.test(attrs)) continue;
    const typeMatch = /(?:^|\s)type\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i.exec(attrs);
    const type = (typeMatch?.[1] ?? typeMatch?.[2] ?? typeMatch?.[3])?.trim().toLowerCase();
    // Untyped scripts are JS; any non-JS type is a data block that CSP does not hash.
    if (type && !JS_TYPE.test(type.split(";")[0].trim())) continue;
    if (match[2] === "") continue;
    // Browsers hash the newline-normalized text.
    scripts.push(match[2].replace(/\r\n?/g, "\n"));
  }
  return scripts;
}

const { caddyfile, dist } = parseArgs(process.argv.slice(2));

if (!existsSync(caddyfile)) fail(2, `Caddyfile not found: ${caddyfile}`);
if (!existsSync(dist)) fail(2, `Build output not found: ${dist} (run npm run build first)`);

const sources = findScriptSrc(readFileSync(caddyfile, "utf8"));
if (sources === null) fail(2, `No script-src found in the (web_csp) policy of ${caddyfile}`);

const allowed = new Set(sources.filter((token) => /^'sha256-[^']+'$/.test(token)));
const files = listHtml(dist);
if (files.length === 0) fail(2, `No .html files found in ${dist}`);
let checked = 0;
let missing = 0;

for (const file of files) {
  for (const body of inlineScripts(readFileSync(file, "utf8"))) {
    checked += 1;
    const source = `'sha256-${createHash("sha256").update(body, "utf8").digest("base64")}'`;
    if (!allowed.has(source)) {
      missing += 1;
      console.error(
        `${relative(process.cwd(), file) || file}: inline script is not allowed by script-src; expected ${source}`,
      );
    }
  }
}

if (missing > 0) {
  console.error(
    `CSP check failed: ${missing} of ${checked} inline script(s) missing from ${caddyfile}`,
  );
  process.exit(1);
}
console.log(
  `CSP check OK: ${checked} inline script(s) in ${files.length} HTML file(s) match script-src hashes`,
);

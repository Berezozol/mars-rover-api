/// <reference types="vitest/config" />
import { createReadStream, existsSync, statSync } from "node:fs";
import { resolve } from "node:path";
import preact from "@preact/preset-vite";
import { defineConfig, loadEnv, type Plugin } from "vite";
import { umamiTag } from "./src/analyticsTag";
import { routesJson } from "./src/routeTable";
import { seoJson } from "./src/seo/seoJson";

// Dev server proxies the API and the server-rendered pages to the backend: the local one by
// default, or another (e.g. the public deployment) via SOL_INDEX_BACKEND.
const backend = process.env.SOL_INDEX_BACKEND || "http://127.0.0.1:8000";
// Emits dist/routes.json from the same table `matchRoute` uses (the server answers 404 by it).
const routesFile = (): Plugin => ({
  name: "sol-index-routes-json",
  generateBundle() {
    this.emitFile({ type: "asset", fileName: "routes.json", source: routesJson() });
  },
});

// Emits dist/seo.json, the page texts the server puts into the HTML.
const seoFile = (): Plugin => ({
  name: "sol-index-seo-json",
  generateBundle() {
    this.emitFile({ type: "asset", fileName: "seo.json", source: seoJson() });
  },
});

// Dev only: serves /tiles/* from the locally built basemaps when they exist (else 404): the rover
// layers and, as a second root, the global layer `mars`.
const tileRoots = [
  // Another tree to look at first, e.g. a new version before it is published.
  ...(process.env.SOL_INDEX_TILES ? [resolve(process.env.SOL_INDEX_TILES)] : []),
  resolve(__dirname, "../data/basemap/out/tiles"),
  resolve(__dirname, "../data/basemap/global/out/tiles"),
];
const devTiles = (): Plugin => ({
  name: "sol-index-dev-tiles",
  apply: "serve",
  configureServer(server) {
    server.middlewares.use("/tiles", (req, res, next) => {
      if (req.method !== "GET" && req.method !== "HEAD") return next();
      let rel: string;
      try {
        rel = decodeURIComponent((req.url ?? "").split("?")[0]!).replace(/^\/+/, "");
      } catch {
        res.statusCode = 400;
        return res.end();
      }
      const file = rel
        ? tileRoots
            .map((root) => ({ root, file: resolve(root, rel) }))
            .find(
              (c) =>
                (c.file.startsWith(c.root + "\\") || c.file.startsWith(c.root + "/")) &&
                existsSync(c.file) &&
                statSync(c.file).isFile(),
            )?.file
        : undefined;
      if (!file) {
        res.statusCode = 404;
        return res.end();
      }
      res.setHeader("Content-Type", file.endsWith(".json") ? "application/json" : "image/webp");
      res.setHeader("Cache-Control", "no-cache");
      createReadStream(file).pipe(res);
    });
  },
});

const https = backend.startsWith("https://");

// Production build only, and only with VITE_UMAMI_WEBSITE_ID: adds the Umami tag to index.html.
const umami = (id: string | undefined): Plugin => ({
  name: "sol-index-umami",
  apply: "build",
  transformIndexHtml: {
    order: "post",
    handler: (html) => {
      const tag = umamiTag(id);
      return tag ? html.replace("</head>", `    ${tag}\n  </head>`) : html;
    },
  },
});

export default defineConfig(({ mode }) => ({
  base: "/",
  plugins: [
    preact(),
    routesFile(),
    seoFile(),
    devTiles(),
    umami(
      process.env.VITE_UMAMI_WEBSITE_ID ?? loadEnv(mode, __dirname, "VITE_").VITE_UMAMI_WEBSITE_ID,
    ),
  ],
  server: {
    proxy: Object.fromEntries(
      ["/api", "/health", "/docs", "/openapi.json", "/developers"].map((p) => [
        p,
        // An https target needs its own Host header and certificate checks.
        { target: backend, changeOrigin: https, secure: https },
      ]),
    ),
  },
  build: { outDir: "dist", emptyOutDir: true, sourcemap: false },
  test: {
    environment: "jsdom",
    globals: false,
    setupFiles: ["tests/setup.ts"],
    include: ["tests/**/*.test.{ts,tsx}"],
  },
}));

import { defineConfig } from "@playwright/test";
import base from "../playwright.config";

// Stage 23 part A: runs analytics.spec.ts against a separate production build made WITH a Umami website id
// (the regular `dist` has no tracker tag). Nothing leaves the machine: the build goes to a cache folder, the
// preview listens on 127.0.0.1:4174 and the specs intercept /_s/s.js and /_s/api/send.
// `npx playwright test -c e2e/analytics.config.ts`
export const TEST_WEBSITE_ID = "0b8c6f1e-4d7a-4a52-9c1e-5f3b2a7d9e10";
const OUT = "node_modules/.cache/analytics-dist";

export default defineConfig({
  ...base,
  testDir: ".",
  testMatch: ["analytics.spec.ts"],
  use: { ...base.use, baseURL: "http://127.0.0.1:4174" },
  webServer: {
    command: `npx vite build --outDir ${OUT} --emptyOutDir && npx vite preview --outDir ${OUT} --port 4174 --strictPort --host 127.0.0.1`,
    url: "http://127.0.0.1:4174",
    reuseExistingServer: false,
    timeout: 240_000,
    cwd: "..",
    env: { VITE_UMAMI_WEBSITE_ID: TEST_WEBSITE_ID },
  },
});

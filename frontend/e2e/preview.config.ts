import { defineConfig } from "@playwright/test";
import base from "../playwright.config";

// Local run without the backend: serves `dist` with `vite preview` (build first: `npm run build`) and runs the
// specs whose API is fully intercepted (the stage 22 sol report and sol range, the small fixes of 2026-11-26, the url-state package). `npx playwright test -c e2e/preview.config.ts`.
export default defineConfig({
  ...base,
  testDir: ".",
  testMatch: [
    "sol-report.spec.ts",
    "sol-report-polish.spec.ts",
    "sol-range.spec.ts",
    "small-fixes.spec.ts",
    "data-texts.spec.ts",
    "keys-flow.spec.ts",
    "ac32-keys.spec.ts",
    "keys-pow.spec.ts",
    "url-state.spec.ts",
    "shell-nav.spec.ts",
    "first-screen.spec.ts",
    "map-polish.spec.ts",
    "map-p2.spec.ts",
    "owner-decisions.spec.ts",
    "basemap.spec.ts",
    "near-basemap.spec.ts",
    "global-basemap.spec.ts",
    "route-map-zoom.spec.ts",
    "mars.spec.ts",
    "inline-units.spec.ts",
  ],
  use: { ...base.use, baseURL: "http://127.0.0.1:4173" },
  webServer: {
    command: "npm run preview -- --port 4173 --strictPort --host 127.0.0.1",
    url: "http://127.0.0.1:4173",
    reuseExistingServer: true,
    cwd: "..",
  },
});

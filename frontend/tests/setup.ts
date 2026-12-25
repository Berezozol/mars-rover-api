import { act, cleanup } from "@testing-library/preact";
import { afterAll, afterEach, beforeEach, expect, vi } from "vitest";
import { clearApiCache } from "../src/api/client";
import { unmatched } from "./helpers";
import { resetPowStub } from "./pow-stub";

// Stage 20 (signup protection): jsdom has no Web Worker, so every screen gets a synchronous solver.
// Only `solvePow` is replaced; `sha256` and the rest of src/lib/pow.ts stay real.
vi.mock("../src/lib/pow", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  const { stubbedSolvePow } = await import("./pow-stub");
  return { ...actual, solvePow: stubbedSolvePow };
});

beforeEach(() => {
  unmatched.length = 0;
  resetPowStub();
  clearApiCache();
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
  document.documentElement.removeAttribute("data-theme");
  window.scrollTo = vi.fn() as unknown as typeof window.scrollTo;
  Element.prototype.scrollIntoView = vi.fn();
  // jsdom implements pointer capture but knows no active pointer behind a synthetic event and
  // throws NotFoundError; in a browser the pointer is active. Plain functions, so that
  // restoreAllMocks leaves them alone; a test that asserts on the calls installs its own vi.fn.
  Element.prototype.setPointerCapture = () => {};
  Element.prototype.releasePointerCapture = () => {};
  Element.prototype.hasPointerCapture = () => false;
});

afterEach(() => {
  // Preact defers the effect cleanups of an unmount to "after paint" (rAF or a 35 ms timer);
  // act() runs them now, while the test's environment is still there.
  act(() => {
    cleanup();
  });
  vi.useRealTimers();
  expect(unmatched, "requests without a mock").toEqual([]);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

// An after-paint flush scheduled during a test keeps its timer even when the work is already done,
// and fires into a removed jsdom ("window / cancelAnimationFrame is not defined"). Preact starts it
// at the latest after its 35 ms fallback timer (RAF_TIMEOUT), which then queues one setTimeout:
// a longer timer and one more macrotask come after all of them. Not requestAnimationFrame: jsdom's
// frame loop stops for good when its first frame was requested under fake timers.
afterAll(async () => {
  await new Promise((resolve) => setTimeout(resolve, 50));
  await new Promise((resolve) => setTimeout(resolve, 0));
});

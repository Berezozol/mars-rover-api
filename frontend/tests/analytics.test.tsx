import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mockApi, perseverance } from "./helpers";

// Stage 23 part A (docs/proposals/stage-23-analytics.md), AC-12, AC-13 and the privacy line. Written from the
// specification: `window.umami` is a stub, nothing goes to the network. Modules are loaded afresh in every test
// (router state, analytics listeners), and the window listeners they add are removed again afterwards.

type TrackArg = unknown;
interface Umami {
  track: ReturnType<typeof vi.fn<(arg?: TrackArg) => void>>;
}

/** The path one `umami.track(...)` call reports: the spec passes `props => ({...props, url: path})`. */
function pathOf(arg: TrackArg): string | undefined {
  const props = { website: "w", url: "/original?x=1#h", title: "t" };
  const out = typeof arg === "function" ? (arg as (p: typeof props) => unknown)(props) : arg;
  if (typeof out === "string") return out;
  return (out as { url?: string } | undefined)?.url;
}

const added: [string, EventListenerOrEventListenerObject, unknown][] = [];
const realAdd = window.addEventListener.bind(window);
const realRemove = window.removeEventListener.bind(window);

beforeEach(() => {
  vi.spyOn(window, "addEventListener").mockImplementation((type, fn, opts) => {
    added.push([type, fn as EventListenerOrEventListenerObject, opts]);
    realAdd(type, fn as EventListenerOrEventListenerObject, opts as AddEventListenerOptions);
  });
  vi.resetModules();
});

afterEach(() => {
  for (const [type, fn, opts] of added.splice(0)) {
    realRemove(type, fn, opts as AddEventListenerOptions);
  }
  delete (window as unknown as { umami?: Umami }).umami;
  delete (navigator as unknown as { doNotTrack?: string }).doNotTrack;
  localStorage.clear();
  document.head.querySelectorAll("script[data-website-id]").forEach((s) => s.remove());
});

function stubUmami(): Umami {
  const umami: Umami = { track: vi.fn() };
  (window as unknown as { umami: Umami }).umami = umami;
  return umami;
}

async function boot(startAt = "/keys") {
  window.history.replaceState(null, "", startAt);
  mockApi({ "/api/v2/rovers": { items: [perseverance] } });
  const { render, screen, fireEvent, cleanup, within } = await import("@testing-library/preact");
  const { initAnalytics } = await import("../src/analytics");
  const { App } = await import("../src/App");
  const { navigate } = await import("../src/router");
  initAnalytics();
  render(<App />);
  const myKeys = () =>
    within(screen.getByRole("contentinfo")).getByRole("link", { name: "My keys" });
  return { screen, fireEvent, navigate, cleanup, myKeys };
}

const paths = (u: Umami) => u.track.mock.calls.map(([a]) => pathOf(a));

describe("analytics: page views (AC-12)", () => {
  it("AC-12 a page load records exactly one view, with the path and no query or hash", async () => {
    const umami = stubUmami();
    const { screen, cleanup } = await boot("/keys?utm=x&lat=1.5#top");
    await screen.findByRole("heading", { level: 1 });
    expect(paths(umami)).toEqual(["/keys"]);
    cleanup();
  });

  it("AC-12 a link and navigate() each record one more view, without the query", async () => {
    const umami = stubUmami();
    const { screen, fireEvent, navigate, cleanup, myKeys } = await boot("/keys");
    await screen.findByRole("heading", { level: 1 });
    fireEvent.click(myKeys());
    expect(window.location.pathname).toBe("/keys/manage");
    expect(paths(umami)).toEqual(["/keys", "/keys/manage"]);
    navigate("/keys/delete?email=a%40b.c&q=secret");
    expect(window.location.search).toContain("secret");
    expect(paths(umami)).toEqual(["/keys", "/keys/manage", "/keys/delete"]);
    cleanup();
  });

  it("AC-12 Back records one more view", async () => {
    const umami = stubUmami();
    const { screen, fireEvent, cleanup, myKeys } = await boot("/keys");
    await screen.findByRole("heading", { level: 1 });
    fireEvent.click(myKeys());
    expect(paths(umami)).toHaveLength(2);
    // What the browser does on Back: the address returns, then `popstate` fires.
    window.history.replaceState(null, "", "/keys?back=1");
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(paths(umami)).toEqual(["/keys", "/keys/manage", "/keys"]);
    cleanup();
  });

  it("AC-12 navigate(..., {replace: true}) (filters) and scroll saving record nothing", async () => {
    const umami = stubUmami();
    const { screen, navigate, cleanup } = await boot("/keys");
    await screen.findByRole("heading", { level: 1 });
    expect(paths(umami)).toHaveLength(1);
    navigate("/keys?filter=a", { replace: true });
    navigate("/keys?filter=b", { replace: true });
    expect(window.location.search).toBe("?filter=b");
    // The router saves the scroll position into history.state with replaceState (a push does it before leaving).
    const { writeHistoryState } = await import("../src/router");
    writeHistoryState("scroll", 120);
    window.history.replaceState(window.history.state, "");
    expect(paths(umami)).toEqual(["/keys"]);
    cleanup();
  });
});

describe("analytics: no tracker, Do Not Track, self-exclusion (AC-13, AC-14, privacy)", () => {
  it("AC-13 without window.umami (blocked script, dev) navigation works and the console stays quiet", async () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const warns = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { screen, fireEvent, navigate, cleanup, myKeys } = await boot("/keys");
    await screen.findByRole("heading", { level: 1 });
    fireEvent.click(myKeys());
    expect(window.location.pathname).toBe("/keys/manage");
    await screen.findByRole("heading", { level: 1 });
    navigate("/keys/manage?x=1", { replace: true });
    window.history.replaceState(null, "", "/keys");
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(window.location.pathname).toBe("/keys");
    expect(errors).not.toHaveBeenCalled();
    expect(warns).not.toHaveBeenCalled();
    cleanup();
  });

  it("AC-13 a script tag that never loaded (404) does not break navigation or the console", async () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const tag = document.createElement("script");
    tag.defer = true;
    tag.src = "/_s/s.js";
    tag.dataset.websiteId = "00000000-0000-4000-8000-000000000000";
    document.head.append(tag);
    const { screen, fireEvent, cleanup, myKeys } = await boot("/keys");
    await screen.findByRole("heading", { level: 1 });
    fireEvent.click(myKeys());
    expect(window.location.pathname).toBe("/keys/manage");
    tag.dispatchEvent(new Event("error"));
    expect(errors).not.toHaveBeenCalled();
    cleanup();
  });

  it("AC-14 with Do Not Track on, nothing is sent", async () => {
    Object.defineProperty(navigator, "doNotTrack", { value: "1", configurable: true });
    const umami = stubUmami();
    const { screen, fireEvent, cleanup, myKeys } = await boot("/keys");
    await screen.findByRole("heading", { level: 1 });
    fireEvent.click(myKeys());
    expect(window.location.pathname).toBe("/keys/manage");
    expect(umami.track).not.toHaveBeenCalled();
    cleanup();
  });

  it("privacy: with localStorage umami.disabled set (the owner's browsers), nothing is sent", async () => {
    localStorage.setItem("umami.disabled", "1");
    const umami = stubUmami();
    const { screen, fireEvent, cleanup, myKeys } = await boot("/keys");
    await screen.findByRole("heading", { level: 1 });
    fireEvent.click(myKeys());
    expect(umami.track).not.toHaveBeenCalled();
    cleanup();
  });

  it("privacy: the footer says what is counted and what is not", async () => {
    const { screen, cleanup } = await boot("/keys");
    await screen.findByRole("heading", { level: 1 });
    const footer = screen.getByRole("contentinfo");
    expect(footer.textContent).toMatch(/Umami/);
    expect(footer.textContent).toMatch(/no cookies/i);
    expect(footer.textContent).toMatch(/no IP addresses/i);
    expect(footer.textContent).toMatch(/Do Not Track/i);
    cleanup();
  });
});

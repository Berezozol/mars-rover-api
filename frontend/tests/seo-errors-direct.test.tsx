// The first API call answers 429 or 503 on the page that was loaded: the server's `h1` and lead stay
// above the error. No in-app navigation in this file: `head.ts` remembers one in module state.
import { render, screen } from "@testing-library/preact";
import { afterEach, describe, expect, it } from "vitest";
import { App } from "../src/App";
import { captureServerPage } from "../src/seo/head";
import { ERROR_PAGES, FAILURES } from "./seo-error-pages";
import { apiError, mockApi } from "./helpers";
import { serverBlock, serverHead, SITE } from "./seo-helpers";

let root: HTMLElement;
afterEach(() => root.remove());

const precedes = (a: Node, b: Node) =>
  !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);

describe.each(FAILURES)("the first API call answers $status (direct load)", (failure) => {
  it.each(ERROR_PAGES)("$name keeps h1 and lead above the error", async (p) => {
    const h1Text = p.serverH1 ?? p.h1;
    mockApi({
      [p.call]: () => apiError(failure.status, failure.code, "no", null, failure.headers),
    });
    window.history.replaceState(null, "", p.path);
    serverHead({ title: `${h1Text} — Sol Index`, canonical: `${SITE}${p.path}` });
    root = serverBlock(h1Text, [p.serverLead]);
    captureServerPage(root);
    root.textContent = "";
    render(<App />, { container: root });

    const alert = await screen.findByRole("alert");
    const headings = screen.getAllByRole("heading", { level: 1 });
    expect(headings).toHaveLength(1);
    expect(headings[0]!.textContent).toBe(h1Text);
    const lead = screen.getByText(p.serverLead);
    expect(precedes(headings[0]!, lead)).toBe(true);
    expect(precedes(lead, alert)).toBe(true);
  });
});

// The first API call answers 429 or 503 after in-app navigation: the page's own `h1` and lead stay
// above the error. A sentence that needs the missing data is left out.
import { render, screen, waitFor } from "@testing-library/preact";
import { describe, expect, it } from "vitest";
import { App } from "../src/App";
import { navigate } from "../src/router";
import { ERROR_PAGES, FAILURES } from "./seo-error-pages";
import { apiError, mockApi } from "./helpers";

const precedes = (a: Node, b: Node) =>
  !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);

describe.each(FAILURES)("the first API call answers $status (in-app navigation)", (failure) => {
  it.each(ERROR_PAGES)("$name keeps h1 and lead above the error", async (p) => {
    const fail = () => apiError(failure.status, failure.code, "no", null, failure.headers);
    mockApi({ "/api/v2/rovers": fail, [p.call]: fail });
    window.history.replaceState(null, "", "/no-such-page");
    render(<App />);
    await screen.findByRole("heading", { level: 1, name: "Page not found" });
    navigate(p.path);

    const alert = await screen.findByRole("alert");
    await waitFor(() => expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1));
    const h1 = screen.getByRole("heading", { level: 1 });
    expect(h1.textContent).toBe(p.h1);
    expect(precedes(h1, alert)).toBe(true);
    if (p.ownLead) {
      const lead = screen.getByText(p.ownLead);
      expect(precedes(h1, lead)).toBe(true);
      expect(precedes(lead, alert)).toBe(true);
    } else {
      expect(screen.queryByText(p.serverLead)).toBeNull();
      expect(document.querySelector("main")!.textContent).not.toMatch(/\{[a-z_]+\}/);
    }
  });
});

import { EmptyState } from "../components/States";
import { Link } from "../router";
import { useEffect } from "preact/hooks";
import { applyHead, NOT_FOUND } from "../seo/head";

export function NotFound() {
  useEffect(() => applyHead(NOT_FOUND), []);
  return (
    <EmptyState
      level={1}
      title="Page not found"
      actions={
        <Link class="btn btn-sm btn-primary" href="/">
          Go to the rovers
        </Link>
      }
    >
      There is nothing at this address.
    </EmptyState>
  );
}

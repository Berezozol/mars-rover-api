import { useEffect } from "preact/hooks";
import type { Rover } from "../api/types";
import type { Async } from "../lib/hooks";
import { applyHead, NOT_FOUND, useHead, type Facts, type Head } from "./head";

export const roverFacts = (r: Rover): Facts => ({
  rover: r.id,
  rover_name: r.name,
  photos: r.total_photos,
  max_sol: r.max_sol,
  landing_date: r.landing_date,
});

/** `useHead` for a page of a rover; a rover the API does not know is "not found", as on the server. */
export function useRoverHead(
  roverId: string,
  rovers: Async<Rover[]>,
  opts: { off?: boolean } = {},
): Head {
  const rover = rovers.status === "ok" ? rovers.data.find((r) => r.id === roverId) : undefined;
  const unknown = rovers.status === "ok" && !rover;
  const head = useHead(rover ? roverFacts(rover) : undefined, { off: unknown || opts.off });
  useEffect(() => {
    if (unknown) applyHead(NOT_FOUND);
  }, [unknown, roverId]);
  return head;
}

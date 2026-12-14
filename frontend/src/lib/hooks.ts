import type { Inputs } from "preact/hooks";
import { useCallback, useEffect, useRef, useState } from "preact/hooks";
import { ApiError, api, keysApi } from "../api/client";
import type { PowIn, Rover } from "../api/types";
import { solvePow } from "./pow";

export type Async<T> =
  { status: "loading" } | { status: "ok"; data: T } | { status: "error"; error: unknown };

/**
 * Run an async loader whenever `deps` change; stale results are ignored.
 * `reload` re-runs the same loader (for "Try again" buttons).
 */
export function useAsync<T>(
  load: (signal: AbortSignal) => Promise<T>,
  deps: Inputs,
): [Async<T>, () => void] {
  const [state, setState] = useState<Async<T>>({ status: "loading" });
  const [tick, setTick] = useState(0);
  const loadRef = useRef(load);
  loadRef.current = load;

  useEffect(() => {
    const ctrl = new AbortController();
    setState({ status: "loading" });
    loadRef
      .current(ctrl.signal)
      .then((data) => {
        if (!ctrl.signal.aborted) setState({ status: "ok", data });
      })
      .catch((error) => {
        if (!ctrl.signal.aborted) setState({ status: "error", error });
      });
    return () => ctrl.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  return [state, reload];
}

export function useTitle(title: string): void {
  useEffect(() => {
    document.title = title;
  }, [title]);
}

/**
 * Tab title of a rover page: `<prefix> — <Rover name> — Sol Index`. While the list loads the id
 * stands in; a rover missing from the loaded list gives "Rover not found — Sol Index".
 */
export function roverTitle(prefix: string, roverId: string, rovers: Async<Rover[]>): string {
  if (rovers.status === "ok") {
    const r = rovers.data.find((x) => x.id === roverId);
    return r ? `${prefix} — ${r.name} — Sol Index` : "Rover not found — Sol Index";
  }
  return `${prefix} — ${roverId} — Sol Index`;
}

/** All rovers (cached). */
export function useRovers(): [Async<Rover[]>, () => void] {
  return useAsync(() => api.rovers(), []);
}

/** True while the viewport matches the media query; `fallback` where `matchMedia` does not exist (tests). */
export function useMedia(query: string, fallback = true): boolean {
  const get = () =>
    typeof window !== "undefined" && typeof window.matchMedia === "function"
      ? window.matchMedia(query).matches
      : fallback;
  const [matches, setMatches] = useState(get);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(query);
    const on = () => setMatches(mq.matches);
    on();
    mq.addEventListener?.("change", on);
    return () => mq.removeEventListener?.("change", on);
  }, [query]);
  return matches;
}

/** Seconds of solving after which the page says the device is slow. */
const SLOW_AFTER_MS = 10_000;
/** A solved task is dropped this long before it expires, so a slow submit does not hit the limit. */
const EXPIRY_MARGIN_MS = 15_000;
const DEFAULT_TTL_MS = 600_000;

interface PowJob {
  promise: Promise<PowIn>;
  ctrl: AbortController;
  /** Local time after which the task is not used any more. */
  validUntil: number;
  solved: boolean;
}

export interface PowState {
  status: "idle" | "working" | "ready";
  /** Solving takes longer than 10 s. */
  slow: boolean;
}

export interface PowHandle {
  state: PowState;
  /** Starts getting and solving a task, unless one is already on its way or ready and still valid. */
  start(): void;
  /** The solved task: waits for the one in progress, starts one if there is none or it expired. */
  ready(): Promise<PowIn>;
  /** True when `ready()` would answer at once. */
  isReady(): boolean;
  /** Forgets the task (it was spent, or the server refused it). */
  discard(): void;
}

/**
 * Proof-of-work for the key forms (`GET /keys/challenge` + `solvePow` in a Web Worker). A task
 * works for one request; `start()` on the first keystroke makes it ready by the time of the press.
 */
export function usePow(): PowHandle {
  const [state, setState] = useState<PowState>({ status: "idle", slow: false });
  const cur = useRef<PowJob | null>(null);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      cur.current?.ctrl.abort();
      cur.current = null;
    };
  }, []);

  const begin = useCallback((): PowJob => {
    cur.current?.ctrl.abort();
    const ctrl = new AbortController();
    const job: PowJob = {
      ctrl,
      validUntil: Date.now() + DEFAULT_TTL_MS - EXPIRY_MARGIN_MS,
      solved: false,
      promise: Promise.resolve({ challenge: "", nonce: "" }),
    };
    job.promise = (async () => {
      const ch = await keysApi.challenge(ctrl.signal);
      // The server clock may differ: trust `expires_at` only when it gives a sane lifetime.
      const left = Date.parse(ch.expires_at) - Date.now();
      const ttl = left > EXPIRY_MARGIN_MS && left <= 3_600_000 ? left : DEFAULT_TTL_MS;
      job.validUntil = Date.now() + ttl - EXPIRY_MARGIN_MS;
      const nonce = await solvePow(ch.challenge, ch.difficulty, ctrl.signal);
      return { challenge: ch.challenge, nonce };
    })();
    cur.current = job;
    setState({ status: "working", slow: false });
    const timer = setTimeout(() => {
      if (cur.current === job && !job.solved) setState({ status: "working", slow: true });
    }, SLOW_AFTER_MS);
    job.promise.then(
      () => {
        clearTimeout(timer);
        job.solved = true;
        if (cur.current === job && alive.current) setState({ status: "ready", slow: false });
      },
      () => {
        clearTimeout(timer);
        if (cur.current === job) {
          cur.current = null;
          if (alive.current) setState({ status: "idle", slow: false });
        }
      },
    );
    return job;
  }, []);

  const usable = (job: PowJob | null): job is PowJob => job !== null && Date.now() < job.validUntil;

  const start = useCallback(() => {
    if (!usable(cur.current)) begin();
  }, [begin]);

  const ready = useCallback(() => (usable(cur.current) ? cur.current : begin()).promise, [begin]);

  const isReady = useCallback(() => usable(cur.current) && cur.current.solved, []);

  const discard = useCallback(() => {
    cur.current?.ctrl.abort();
    cur.current = null;
    if (alive.current) setState({ status: "idle", slow: false });
  }, []);

  return { state, start, ready, isReady, discard };
}

/** The visitor pressed "Cancel" while the page was waiting for the task. */
export class PowCancelled extends Error {
  constructor() {
    super("Cancelled");
    this.name = "PowCancelled";
  }
}

/**
 * Sends a mail request with a solved task. A task the server refuses (`invalid_challenge`, also one
 * that expired meanwhile) is replaced by a new one once, without the visitor. A task spent by the
 * request is dropped; one that got `429` stays valid and is kept.
 */
export async function sendWithPow<T>(
  pow: PowHandle,
  send: (p: PowIn) => Promise<T>,
  hooks: { live: () => boolean; onPreparing: () => void; onSending: () => void },
): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    if (!pow.isReady()) hooks.onPreparing();
    const solved = await pow.ready();
    if (!hooks.live()) throw new PowCancelled();
    hooks.onSending();
    try {
      const res = await send(solved);
      pow.discard();
      return res;
    } catch (e) {
      const keep = e instanceof ApiError && e.status === 429;
      if (!keep) pow.discard();
      if (e instanceof ApiError && e.code === "invalid_challenge" && attempt === 0) continue;
      throw e;
    }
  }
}

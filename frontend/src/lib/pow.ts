// Proof-of-work for the key forms: SHA-256 and `solvePow()`, which runs the search in a Web Worker.
import { createSolver } from "./powCore";

export { sha256 } from "./powCore";

function abortError(): Error {
  return new DOMException("The task was cancelled", "AbortError");
}

/** The search on the main thread in short slices: only when no Worker can be started. */
function solveInSlices(
  challenge: string,
  difficulty: number,
  cancelled: () => boolean,
  done: (nonce: string) => void,
  fail: (e: unknown) => void,
): void {
  let solver;
  try {
    solver = createSolver(challenge, difficulty);
  } catch (e) {
    fail(e);
    return;
  }
  const step = () => {
    if (cancelled()) return;
    try {
      const nonce = solver.run(20000);
      if (nonce !== null) done(nonce);
      else setTimeout(step, 0);
    } catch (e) {
      fail(e);
    }
  };
  step();
}

/**
 * Finds a `nonce` (decimal string) for which SHA-256 of `challenge + ":" + nonce` starts with
 * `difficulty` zero bits. Aborting `signal` rejects the promise and stops the Worker.
 */
export function solvePow(
  challenge: string,
  difficulty: number,
  signal?: AbortSignal,
): Promise<string> {
  return new Promise<string>((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortError());
      return;
    }
    if (difficulty <= 0) {
      resolve("0");
      return;
    }
    let settled = false;
    let worker: Worker | null = null;
    const finish = (run: () => void) => {
      if (settled) return;
      settled = true;
      signal?.removeEventListener("abort", onAbort);
      worker?.terminate();
      worker = null;
      run();
    };
    const onAbort = () => finish(() => reject(abortError()));
    signal?.addEventListener("abort", onAbort, { once: true });

    const inMainThread = () => {
      worker?.terminate();
      worker = null;
      solveInSlices(
        challenge,
        difficulty,
        () => settled,
        (nonce) => finish(() => resolve(nonce)),
        (e) => finish(() => reject(e)),
      );
    };

    if (typeof Worker === "undefined") {
      inMainThread();
      return;
    }
    try {
      worker = new Worker(new URL("./pow.worker.ts", import.meta.url), { type: "module" });
    } catch {
      inMainThread();
      return;
    }
    worker.onmessage = (e: MessageEvent<{ nonce?: string; error?: string }>) => {
      if (typeof e.data?.nonce === "string") {
        const nonce = e.data.nonce;
        finish(() => resolve(nonce));
      } else inMainThread();
    };
    // A Worker that cannot start (blocked by a policy, say) is replaced by slices on the page.
    worker.onerror = () => {
      if (!settled) inMainThread();
    };
    worker.postMessage({ challenge, difficulty });
  });
}

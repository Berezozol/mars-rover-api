// Web Worker: finds the nonce of a proof-of-work task off the main thread. The page cancels it
// with `worker.terminate()`, so the loop never has to look at messages.
import { createSolver } from "./powCore";

interface Scope {
  onmessage: ((e: MessageEvent<{ challenge: string; difficulty: number }>) => void) | null;
  postMessage(message: unknown): void;
  close(): void;
}
const scope = self as unknown as Scope;

scope.onmessage = (e) => {
  try {
    const solver = createSolver(e.data.challenge, e.data.difficulty);
    for (;;) {
      const nonce = solver.run(1 << 15);
      if (nonce !== null) {
        scope.postMessage({ nonce });
        break;
      }
    }
  } catch (err) {
    scope.postMessage({ error: err instanceof Error ? err.message : "failed" });
  }
  scope.close();
};

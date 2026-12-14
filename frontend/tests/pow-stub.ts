// Stage 20 (signup protection): a synchronous stand-in for the Web Worker solver, shared by the
// component tests of the key screens. jsdom has no Worker; the screens call `solvePow()` from
// src/lib/pow.ts, and tests/setup.ts replaces only that function with `stubbedSolvePow`.
// The contract it follows: docs/API.md "GET /api/v2/keys/challenge" (nonce = decimal string,
// SHA-256 of `challenge:nonce` starts with at least `difficulty` zero bits).
import { createHash } from "node:crypto";

export function leadingZeroBits(digest: Uint8Array): number {
  let bits = 0;
  for (const byte of digest) {
    if (byte === 0) {
      bits += 8;
      continue;
    }
    bits += Math.clz32(byte) - 24;
    break;
  }
  return bits;
}

export function digestOf(challenge: string, nonce: string): Uint8Array {
  return createHash("sha256").update(`${challenge}:${nonce}`, "ascii").digest();
}

/** True when `nonce` solves `challenge` at `difficulty` (the check the server makes). */
export function isSolved(challenge: string, nonce: string, difficulty: number): boolean {
  return /^[0-9]{1,20}$/.test(nonce) && leadingZeroBits(digestOf(challenge, nonce)) >= difficulty;
}

/** Reference solver: tries nonce = 0, 1, 2, ... */
export function solveSync(challenge: string, difficulty: number): string {
  for (let n = 0; ; n++) {
    if (leadingZeroBits(digestOf(challenge, String(n))) >= difficulty) return String(n);
  }
}

export interface SolveCall {
  challenge: string;
  difficulty: number;
  signal: AbortSignal | undefined;
}

interface Pending {
  call: SolveCall;
  resolve: (nonce: string) => void;
  reject: (reason: unknown) => void;
}

/**
 * `instant`: every call is solved at once. `manual`: calls wait in `pending` until the test calls
 * `finish()` (to look at the "Preparing your request…" and "Still working" states).
 */
export const powStub = {
  mode: "instant" as "instant" | "manual",
  calls: [] as SolveCall[],
  pending: [] as Pending[],
  /** Solve the n-th waiting call. */
  finish(n = 0) {
    const p = this.pending.splice(n, 1)[0];
    if (!p) throw new Error(`no pending solver call #${n}`);
    p.resolve(solveSync(p.call.challenge, p.call.difficulty));
  },
};

export function resetPowStub() {
  powStub.mode = "instant";
  powStub.calls.length = 0;
  powStub.pending.length = 0;
}

const aborted = () => new DOMException("The operation was aborted.", "AbortError");

export function stubbedSolvePow(
  challenge: string,
  difficulty: number,
  signal?: AbortSignal,
): Promise<string> {
  const call: SolveCall = { challenge, difficulty, signal };
  powStub.calls.push(call);
  return new Promise<string>((resolve, reject) => {
    if (signal?.aborted) return reject(aborted());
    const entry: Pending = { call, resolve, reject };
    signal?.addEventListener("abort", () => {
      const i = powStub.pending.indexOf(entry);
      if (i >= 0) powStub.pending.splice(i, 1);
      reject(aborted());
    });
    if (powStub.mode === "manual") powStub.pending.push(entry);
    else resolve(solveSync(challenge, difficulty));
  });
}

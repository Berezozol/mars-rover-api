// Stage 20 (signup protection), AC-21: `sha256()` and `solvePow()` of src/lib/pow.ts.
// Written against docs/API.md ("GET /api/v2/keys/challenge"): the nonce is a decimal string and
// SHA-256 of ASCII `challenge:nonce` starts with at least `difficulty` zero bits.
import { createHash } from "node:crypto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { isSolved } from "./pow-stub";

// tests/setup.ts replaces `solvePow` in every test; this file needs the real module.
type PowModule = typeof import("../src/lib/pow");
const loadPow = () => vi.importActual<PowModule>("../src/lib/pow");

const hex = (bytes: Uint8Array) => Buffer.from(bytes).toString("hex");
const enc = (text: string) => new TextEncoder().encode(text);
const ref = (bytes: Uint8Array) => createHash("sha256").update(bytes).digest("hex");

const CHALLENGE = "v1.1797242400.8.Zm9vYmFyYmF6cXV4MTIzNA.c2lnbmF0dXJlLWV4YW1wbA";

describe("AC-21 sha256()", () => {
  it("AC-21 matches the published digests of '', 'abc' and a two-block message", async () => {
    const { sha256 } = await loadPow();
    expect(hex(sha256(enc("")))).toBe(
      "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    );
    expect(hex(sha256(enc("abc")))).toBe(
      "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    );
    // FIPS 180-2 example: 56 bytes, so the padding spills into a second block.
    expect(hex(sha256(enc("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq")))).toBe(
      "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
    );
  });

  it("AC-21 agrees with the platform on lengths around the block borders and on long input", async () => {
    const { sha256 } = await loadPow();
    for (const n of [1, 54, 55, 56, 57, 63, 64, 65, 119, 120, 128, 1000, 100_000]) {
      const bytes = Uint8Array.from({ length: n }, (_, i) => (i * 31 + 7) & 0xff);
      expect(hex(sha256(bytes)), `${n} bytes`).toBe(ref(bytes));
    }
  });

  it("AC-21 returns 32 bytes and leaves its input untouched", async () => {
    const { sha256 } = await loadPow();
    const input = enc("abc");
    const copy = Uint8Array.from(input);
    expect(sha256(input)).toHaveLength(32);
    expect(Array.from(input)).toEqual(Array.from(copy));
  });
});

/** A Web Worker that never answers: to see what `solvePow` does to it on abort. */
class SilentWorker {
  static all: SilentWorker[] = [];
  terminated = false;
  onmessage: unknown = null;
  onerror: unknown = null;
  constructor() {
    SilentWorker.all.push(this);
  }
  postMessage() {}
  terminate() {
    this.terminated = true;
  }
  addEventListener() {}
  removeEventListener() {}
}

describe("AC-21 solvePow()", () => {
  afterEach(() => {
    SilentWorker.all.length = 0;
    vi.unstubAllGlobals();
  });

  it("AC-21 finds a nonce with at least 8 leading zero bits (no Worker: the page solves in slices)", async () => {
    vi.stubGlobal("Worker", undefined);
    const { solvePow } = await loadPow();
    const nonce = await solvePow(CHALLENGE, 8, new AbortController().signal);
    expect(nonce).toMatch(/^[0-9]{1,20}$/);
    expect(isSolved(CHALLENGE, nonce, 8)).toBe(true);
  });

  it("AC-21 solves through the real worker script (message bridge instead of a thread)", async () => {
    // Connects `new Worker()` to the worker module's own `self`, whatever the message shapes are.
    type Handler = ((e: { data: unknown }) => void) | null;
    const scope = {
      onmessage: null as Handler,
      peer: null as BridgeWorker | null,
      postMessage(data: unknown) {
        const w = this.peer;
        queueMicrotask(() => w?.onmessage?.({ data }));
      },
      close() {},
    };
    class BridgeWorker {
      static all: BridgeWorker[] = [];
      onmessage: Handler = null;
      onerror: unknown = null;
      terminated = false;
      constructor() {
        scope.peer = this;
        BridgeWorker.all.push(this);
      }
      postMessage(data: unknown) {
        queueMicrotask(() => scope.onmessage?.({ data }));
      }
      terminate() {
        this.terminated = true;
      }
    }
    vi.stubGlobal("self", scope);
    vi.resetModules();
    await import("../src/lib/pow.worker");
    vi.unstubAllGlobals();
    vi.stubGlobal("Worker", BridgeWorker);

    const { solvePow } = await loadPow();
    const nonce = await solvePow(CHALLENGE, 8);
    expect(isSolved(CHALLENGE, nonce, 8)).toBe(true);
    expect(BridgeWorker.all).toHaveLength(1);
  });

  it("AC-21 abort() rejects the promise and terminates the Worker", async () => {
    vi.stubGlobal("Worker", SilentWorker);
    const { solvePow } = await loadPow();
    const ctrl = new AbortController();
    const result = solvePow(CHALLENGE, 18, ctrl.signal);
    const settled = result.then(
      () => "resolved",
      () => "rejected",
    );
    expect(SilentWorker.all).toHaveLength(1);
    expect(SilentWorker.all[0]!.terminated).toBe(false);

    ctrl.abort();
    expect(await settled).toBe("rejected");
    expect(SilentWorker.all[0]!.terminated).toBe(true);
  });

  it("AC-21 an already aborted signal rejects at once and starts no useful work", async () => {
    vi.stubGlobal("Worker", SilentWorker);
    const { solvePow } = await loadPow();
    const ctrl = new AbortController();
    ctrl.abort();
    await expect(solvePow(CHALLENGE, 18, ctrl.signal)).rejects.toBeTruthy();
    expect(SilentWorker.all.every((w) => w.terminated)).toBe(true);
  });

  it("AC-21 abort() also stops the page-side fallback: the promise rejects", async () => {
    vi.stubGlobal("Worker", undefined);
    const { solvePow } = await loadPow();
    const ctrl = new AbortController();
    const result = solvePow(CHALLENGE, 28, ctrl.signal); // would take minutes
    ctrl.abort();
    await expect(result).rejects.toBeTruthy();
  });

  it("difficulty 0: resolves with nonce '0' and starts no Worker", async () => {
    vi.stubGlobal("Worker", SilentWorker);
    const { solvePow } = await loadPow();
    expect(await solvePow(CHALLENGE, 0)).toBe("0");
    expect(SilentWorker.all).toHaveLength(0);
  });
});

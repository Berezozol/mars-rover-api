// SHA-256 and the proof-of-work search (docs/API.md, "GET /api/v2/keys/challenge"). No dependencies.
// The search hashes `challenge + ":" + nonce` for nonce = 0, 1, 2, ... until the digest starts with
// `difficulty` zero bits. The part of the message before the nonce is hashed once; the loop then
// only changes the decimal digits at the end of the last block.

/** First 32 bits of the fractional parts of the cube roots (K) or square roots (IV) of the first primes. */
function fractions(count: number, root: (n: number) => number): Int32Array {
  const out = new Int32Array(count);
  let found = 0;
  for (let n = 2; found < count; n++) {
    let prime = true;
    for (let d = 2; d * d <= n; d++) {
      if (n % d === 0) {
        prime = false;
        break;
      }
    }
    if (!prime) continue;
    const r = root(n);
    out[found++] = Math.floor((r - Math.floor(r)) * 4294967296) | 0;
  }
  return out;
}

const K = fractions(64, Math.cbrt);
const IV = fractions(8, Math.sqrt);

/** One compression of the 64-byte block at `buf[off]` into the state `H`. `W` is scratch space. */
function compress(H: Int32Array, W: Int32Array, buf: Uint8Array, off: number): void {
  for (let i = 0; i < 16; i++) {
    const j = off + i * 4;
    W[i] = (buf[j]! << 24) | (buf[j + 1]! << 16) | (buf[j + 2]! << 8) | buf[j + 3]!;
  }
  for (let i = 16; i < 64; i++) {
    const a = W[i - 15]!;
    const b = W[i - 2]!;
    const s0 = ((a >>> 7) | (a << 25)) ^ ((a >>> 18) | (a << 14)) ^ (a >>> 3);
    const s1 = ((b >>> 17) | (b << 15)) ^ ((b >>> 19) | (b << 13)) ^ (b >>> 10);
    W[i] = (W[i - 16]! + s0 + W[i - 7]! + s1) | 0;
  }
  let a = H[0]!;
  let b = H[1]!;
  let c = H[2]!;
  let d = H[3]!;
  let e = H[4]!;
  let f = H[5]!;
  let g = H[6]!;
  let h = H[7]!;
  for (let i = 0; i < 64; i++) {
    const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
    const t1 = (h + S1 + ((e & f) ^ (~e & g)) + K[i]! + W[i]!) | 0;
    const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
    const t2 = (S0 + ((a & b) ^ (a & c) ^ (b & c))) | 0;
    h = g;
    g = f;
    f = e;
    e = (d + t1) | 0;
    d = c;
    c = b;
    b = a;
    a = (t1 + t2) | 0;
  }
  H[0] = (H[0]! + a) | 0;
  H[1] = (H[1]! + b) | 0;
  H[2] = (H[2]! + c) | 0;
  H[3] = (H[3]! + d) | 0;
  H[4] = (H[4]! + e) | 0;
  H[5] = (H[5]! + f) | 0;
  H[6] = (H[6]! + g) | 0;
  H[7] = (H[7]! + h) | 0;
}

/** SHA-256 of `bytes` (32 bytes out). */
export function sha256(bytes: Uint8Array): Uint8Array {
  const n = bytes.length;
  const total = ((n + 9 + 63) >> 6) << 6;
  const buf = new Uint8Array(total);
  buf.set(bytes);
  buf[n] = 0x80;
  const view = new DataView(buf.buffer);
  view.setUint32(total - 8, Math.floor(n / 0x20000000));
  view.setUint32(total - 4, (n << 3) >>> 0);
  const H = IV.slice();
  const W = new Int32Array(64);
  for (let off = 0; off < total; off += 64) compress(H, W, buf, off);
  const out = new Uint8Array(32);
  const outView = new DataView(out.buffer);
  for (let i = 0; i < 8; i++) outView.setInt32(i * 4, H[i]!);
  return out;
}

/** Number of leading zero bits of a digest. */
export function leadingZeroBits(digest: Uint8Array): number {
  let bits = 0;
  for (const byte of digest) {
    if (byte === 0) {
      bits += 8;
      continue;
    }
    return bits + Math.clz32(byte) - 24;
  }
  return bits;
}

export function asciiBytes(text: string): Uint8Array {
  const out = new Uint8Array(text.length);
  for (let i = 0; i < text.length; i++) out[i] = text.charCodeAt(i) & 0x7f;
  return out;
}

const MAX_DIGITS = 20;

export interface PowSolver {
  /** Tries up to `count` more nonces; returns the nonce (decimal string) that fits, or null. */
  run(count: number): string | null;
}

export function createSolver(challenge: string, difficulty: number): PowSolver {
  const prefix = asciiBytes(`${challenge}:`);
  const fullBlocks = prefix.length >> 6;
  const mid = IV.slice();
  const W = new Int32Array(64);
  for (let i = 0; i < fullBlocks; i++) compress(mid, W, prefix, i * 64);
  const rest = prefix.subarray(fullBlocks * 64);
  const p = rest.length;
  const buf = new Uint8Array(128);
  const view = new DataView(buf.buffer);
  const H = new Int32Array(8);
  let digits = 1;
  let blocks = 1;

  // Lays out the tail for a nonce of `digits` digits: prefix rest, digits, 0x80, zeros, bit length.
  const layout = () => {
    buf.fill(0);
    buf.set(rest);
    const len = p + digits;
    buf[len] = 0x80;
    blocks = (len + 9 + 63) >> 6;
    const bits = (fullBlocks * 64 + len) * 8;
    view.setUint32(blocks * 64 - 8, Math.floor(bits / 4294967296));
    view.setUint32(blocks * 64 - 4, bits >>> 0);
    buf[p] = 0x30;
  };
  layout();
  // Writes the first nonce of the current length ("0", then "10", "100", ...).
  const setDigits = (first: boolean) => {
    for (let i = 0; i < digits; i++) buf[p + i] = 0x30;
    if (!first) buf[p] = 0x31;
  };
  setDigits(true);

  const zeroWords = difficulty >> 5;
  const zeroRest = difficulty & 31;
  const fits = (): boolean => {
    for (let i = 0; i < zeroWords; i++) if (H[i] !== 0) return false;
    return zeroRest === 0 || H[zeroWords]! >>> (32 - zeroRest) === 0;
  };

  return {
    run(count: number): string | null {
      for (let c = 0; c < count; c++) {
        H.set(mid);
        compress(H, W, buf, 0);
        if (blocks === 2) compress(H, W, buf, 64);
        if (fits()) {
          let s = "";
          for (let i = 0; i < digits; i++) s += String.fromCharCode(buf[p + i]!);
          return s;
        }
        // Next nonce: increment the decimal digits in place.
        let i = digits - 1;
        while (i >= 0) {
          if (buf[p + i] === 0x39) {
            buf[p + i] = 0x30;
            i--;
          } else {
            buf[p + i] = buf[p + i]! + 1;
            break;
          }
        }
        if (i < 0) {
          digits++;
          if (digits > MAX_DIGITS) throw new Error("Nonce space exhausted");
          layout();
          setDigits(false);
        }
      }
      return null;
    },
  };
}

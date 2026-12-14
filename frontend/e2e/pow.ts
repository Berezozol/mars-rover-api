import { createHash, randomBytes } from "node:crypto";
import type { Route } from "@playwright/test";

// Stage 20 (signup protection): the mock side of `GET /api/v2/keys/challenge`, per docs/API.md.
// The browser runs the real Web Worker; the mock then checks the solution the way the server does.

export const POW_DIFFICULTY = 8;

export interface IssuedChallenge {
  challenge: string;
  difficulty: number;
}

export function leadingZeroBits(digest: Buffer): number {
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

/** Same rule as the server: SHA-256 of ASCII `challenge:nonce` has `difficulty` leading zero bits. */
export function isSolved(challenge: string, nonce: unknown, difficulty: number): boolean {
  if (typeof nonce !== "string" || !/^[0-9]{1,20}$/.test(nonce)) return false;
  const digest = createHash("sha256").update(`${challenge}:${nonce}`, "ascii").digest();
  return leadingZeroBits(digest) >= difficulty;
}

/** Hands out challenges and remembers them, so that each one is accepted once. */
export function challengeIssuer(difficulty = POW_DIFFICULTY) {
  const open = new Map<string, IssuedChallenge>();
  const all: IssuedChallenge[] = [];
  return {
    all,
    issue(): Record<string, unknown> {
      const now = Math.floor(Date.now() / 1000);
      const rand = randomBytes(12).toString("base64url");
      const item = { challenge: `v1.${now}.${difficulty}.${rand}.c2lnbmF0dXJl`, difficulty };
      open.set(item.challenge, item);
      all.push(item);
      return {
        ...item,
        algorithm: "sha256-leading-zero-bits",
        expires_at: new Date((now + 600) * 1000).toISOString().replace(".000Z", "Z"),
      };
    },
    /** True (and the challenge is spent) when `pow` is an open challenge with a real solution. */
    spend(pow: unknown): boolean {
      const p = pow as { challenge?: unknown; nonce?: unknown } | null | undefined;
      const item = typeof p?.challenge === "string" ? open.get(p.challenge) : undefined;
      if (!item || !isSolved(item.challenge, p?.nonce, item.difficulty)) return false;
      open.delete(item.challenge);
      return true;
    },
  };
}

export const jsonRoute = (
  route: Route,
  status: number,
  body: unknown,
  headers: Record<string, string> = {},
) =>
  route.fulfill({
    status,
    contentType: "application/json",
    headers: { "Cache-Control": "no-store", ...headers },
    body: JSON.stringify(body),
  });

export const invalidChallenge = (route: Route) =>
  jsonRoute(route, 400, {
    error: {
      code: "invalid_challenge",
      message: "The proof-of-work challenge is not valid",
      details: null,
    },
  });

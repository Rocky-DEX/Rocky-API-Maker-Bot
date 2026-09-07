/**
 * Request signing for the Rocky Spot API.
 *
 * The gateway verifies the exact bytes preceding the last `&signature=` in
 * the query string: build the query once, sign that string, append
 * `&signature=<value>` and send it untouched. Nothing goes in the body.
 *
 * - HMAC keys: lowercase hex HMAC-SHA256 with the shared secret.
 * - ED25519 keys: base64 of the 64-byte Ed25519 signature; Rocky only holds
 *   the public key.
 */
import { createHmac, createPrivateKey, createPublicKey, sign as cryptoSign, type KeyObject } from "node:crypto";
import { readFileSync } from "node:fs";

export interface Signer {
  sign(payload: string): string;
}

export class HmacSigner implements Signer {
  constructor(private readonly secret: string) {}
  sign(payload: string): string {
    return createHmac("sha256", this.secret).update(payload).digest("hex");
  }
}

/** PKCS#8 prefix for an Ed25519 private key (OID 1.3.101.112 + OCTET STRING wrapper). */
const PKCS8_ED25519_PREFIX = Buffer.from("302e020100300506032b657004220420", "hex");

export class Ed25519Signer implements Signer {
  private readonly key: KeyObject;
  /** base64 of the raw 32-byte public key — this is what you register with Rocky. */
  readonly publicKeyB64: string;

  constructor(seed: Uint8Array) {
    if (seed.length !== 32) throw new Error("Ed25519 seed must be exactly 32 bytes");
    this.key = createPrivateKey({
      key: Buffer.concat([PKCS8_ED25519_PREFIX, Buffer.from(seed)]),
      format: "der",
      type: "pkcs8",
    });
    const spki = createPublicKey(this.key).export({ type: "spki", format: "der" }) as Buffer;
    this.publicKeyB64 = spki.subarray(spki.length - 32).toString("base64");
  }

  /** Load a seed stored as raw 32 bytes, 64 hex chars, base64, or a PKCS#8 PEM. */
  static fromFile(path: string): Ed25519Signer {
    return new Ed25519Signer(parseSeed(readFileSync(path)));
  }

  sign(payload: string): string {
    return cryptoSign(null, Buffer.from(payload), this.key).toString("base64");
  }
}

export function parseSeed(raw: Uint8Array): Uint8Array {
  if (raw.length === 32) return raw;
  const text = Buffer.from(raw).toString("ascii").trim();
  if (text.startsWith("-----BEGIN")) {
    const body = text.split("\n").filter((l) => !l.startsWith("-----")).join("");
    const der = Buffer.from(body, "base64");
    if (!der.subarray(0, PKCS8_ED25519_PREFIX.length).equals(PKCS8_ED25519_PREFIX)) {
      throw new Error("PEM is not a PKCS#8 Ed25519 private key");
    }
    return der.subarray(PKCS8_ED25519_PREFIX.length, PKCS8_ED25519_PREFIX.length + 32);
  }
  if (/^[0-9a-fA-F]{64}$/.test(text)) return Buffer.from(text, "hex");
  const b64 = Buffer.from(text, "base64");
  if (b64.length === 32) return b64;
  throw new Error("seed is not raw-32 / hex-64 / base64-32 / PKCS#8 PEM");
}

export type Params = Record<string, string | number | boolean | null | undefined>;

/** Parameters in insertion order, null/undefined dropped, encoded like URLSearchParams. */
export function canonicalQuery(params: Params): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== null && v !== undefined) q.append(k, String(v));
  }
  return q.toString();
}

/** Canonical payload with `&signature=` appended last (signature percent-encoded). */
export function signedQuery(params: Params, signer: Signer): string {
  const payload = canonicalQuery(params);
  return `${payload}&signature=${encodeURIComponent(signer.sign(payload))}`;
}

// Published test vectors.
export const HMAC_VECTOR = {
  secret: "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j",
  payload:
    "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559",
  signature: "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71",
};

export const ED25519_VECTOR = {
  seed: new Uint8Array(32).fill(7),
  publicKey: "6kpsY+KcUgq+9VB7Ey7F+ZVHdq6+vnuSQh7qaRRG0iw=",
  payload: "symbol=CBTC-USDCB&side=BUY&type=LIMIT&quantity=0.001&price=50000&timestamp=1756600000000",
  signature: "chwbFjh1nJSjnj+i0fFMMmtTUigvPTjwk5maFhIFWrf24/xNQohyGlGAhXQS6ciKveL7pQQ7Gy4VfodWpB9fDQ==",
};

export function selfTest(): void {
  if (new HmacSigner(HMAC_VECTOR.secret).sign(HMAC_VECTOR.payload) !== HMAC_VECTOR.signature) {
    throw new Error("HMAC vector mismatch");
  }
  const ed = new Ed25519Signer(ED25519_VECTOR.seed);
  if (ed.publicKeyB64 !== ED25519_VECTOR.publicKey) throw new Error("Ed25519 public key mismatch");
  if (ed.sign(ED25519_VECTOR.payload) !== ED25519_VECTOR.signature) throw new Error("Ed25519 vector mismatch");
}

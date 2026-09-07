import assert from "node:assert/strict";
import { test } from "node:test";
import { ED25519_VECTOR, Ed25519Signer, HMAC_VECTOR, HmacSigner, parseSeed, signedQuery } from "../src/signing.js";

test("HMAC golden vector", () => {
  assert.equal(new HmacSigner(HMAC_VECTOR.secret).sign(HMAC_VECTOR.payload), HMAC_VECTOR.signature);
});

test("Ed25519 reference vector", () => {
  const ed = new Ed25519Signer(ED25519_VECTOR.seed);
  assert.equal(ed.publicKeyB64, ED25519_VECTOR.publicKey);
  assert.equal(ed.sign(ED25519_VECTOR.payload), ED25519_VECTOR.signature);
});

test("signature is last and null params are dropped", () => {
  const q = signedQuery({ symbol: "CBTC-USDCB", price: undefined, timestamp: 1 }, new HmacSigner("x"));
  assert.ok(q.startsWith("symbol=CBTC-USDCB&timestamp=1&signature="));
  assert.ok(!q.includes("price"));
});

test("Ed25519 signature survives percent-encoding round trip", () => {
  const ed = new Ed25519Signer(ED25519_VECTOR.seed);
  const q = signedQuery({ a: "1", timestamp: 1756600000000 }, ed);
  const sig = decodeURIComponent(q.split("&signature=")[1]);
  assert.equal(sig, ed.sign("a=1&timestamp=1756600000000"));
});

test("parseSeed accepts raw, hex, base64 and PKCS#8 PEM", () => {
  const seed = ED25519_VECTOR.seed;
  assert.deepEqual(Buffer.from(parseSeed(seed)), Buffer.from(seed));
  assert.deepEqual(Buffer.from(parseSeed(Buffer.from(Buffer.from(seed).toString("hex")))), Buffer.from(seed));
  assert.deepEqual(Buffer.from(parseSeed(Buffer.from(Buffer.from(seed).toString("base64")))), Buffer.from(seed));
  const der = Buffer.concat([Buffer.from("302e020100300506032b657004220420", "hex"), Buffer.from(seed)]);
  const pem = `-----BEGIN PRIVATE KEY-----\n${der.toString("base64")}\n-----END PRIVATE KEY-----\n`;
  assert.deepEqual(Buffer.from(parseSeed(Buffer.from(pem))), Buffer.from(seed));
});

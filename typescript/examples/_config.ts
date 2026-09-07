/** Shared config for the examples: reads variables from the environment
 * (copy `.env.example` at the repo root and export it). */
import { Ed25519Signer, HmacSigner, PRODUCTION, PRODUCTION_WS, SpotClient } from "../src/index.js";

export function env(name: string, fallback?: string): string {
  const v = process.env[name] ?? fallback;
  if (v === undefined) {
    console.error(`missing environment variable ${name}`);
    process.exit(1);
  }
  return v;
}

export async function makeClient(): Promise<SpotClient> {
  const signer =
    env("ROCKY_KEY_TYPE", "HMAC").toUpperCase() === "ED25519"
      ? Ed25519Signer.fromFile(env("ROCKY_ED25519_SEED_FILE"))
      : new HmacSigner(env("ROCKY_API_SECRET"));
  const client = new SpotClient(env("ROCKY_API_KEY"), signer, { base: env("ROCKY_REST_BASE", PRODUCTION) });
  await client.syncClock();
  return client;
}

export const WS_BASE = env("ROCKY_WS_BASE", PRODUCTION_WS);
export const SYMBOL = env("ROCKY_SYMBOL", "CBTC-USDCB");

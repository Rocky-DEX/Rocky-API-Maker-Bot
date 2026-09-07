"""Shared config for the examples: reads ``.env``-style variables from the
environment. Copy ``.env.example`` at the repo root and ``export`` it, or
set the variables in your process manager."""

import os

from rocky_spot import Ed25519Signer, HmacSigner, SpotClient
from rocky_spot.rest import PRODUCTION
from rocky_spot.ws import PRODUCTION_WS


def env(name: str, default: str | None = None) -> str:
    v = os.environ.get(name, default)
    if v is None:
        raise SystemExit(f"missing environment variable {name}")
    return v


def make_client() -> SpotClient:
    key_type = env("ROCKY_KEY_TYPE", "HMAC").upper()
    if key_type == "ED25519":
        signer = Ed25519Signer.from_file(env("ROCKY_ED25519_SEED_FILE"))
    else:
        signer = HmacSigner(env("ROCKY_API_SECRET"))
    client = SpotClient(env("ROCKY_API_KEY"), signer, base=env("ROCKY_REST_BASE", PRODUCTION))
    client.sync_clock()
    return client


REST_BASE = env("ROCKY_REST_BASE", PRODUCTION)
WS_BASE = env("ROCKY_WS_BASE", PRODUCTION_WS)
SYMBOL = env("ROCKY_SYMBOL", "CBTC-USDCB")

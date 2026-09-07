"""Minimal Rocky Spot API client for external market makers.

Three modules, no framework:

- :mod:`rocky_spot.signing` — HMAC-SHA256 and Ed25519 request signing,
  byte-for-byte what the gateway verifies, with the published test vectors.
- :mod:`rocky_spot.rest` — the ``/api/v3`` REST surface: public market data
  and the signed order / account / settlement endpoints.
- :mod:`rocky_spot.ws` — the public WebSocket streams with reconnect.
"""

from .rest import RockyError, SpotClient
from .signing import Ed25519Signer, HmacSigner, signed_query
from .ws import StreamClient

__all__ = [
    "Ed25519Signer",
    "HmacSigner",
    "RockyError",
    "SpotClient",
    "StreamClient",
    "signed_query",
]

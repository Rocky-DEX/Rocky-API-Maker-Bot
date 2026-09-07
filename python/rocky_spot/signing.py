"""Request signing for the Rocky Spot API.

The gateway verifies the **exact bytes** that precede the last ``&signature=``
in the query string. So the rule is: build the query once, sign that string,
append ``&signature=<value>`` and send it untouched. Nothing goes in the body.

Both schemes sign the same canonical payload; only the encoding of the
signature differs:

- ``HMAC`` keys: lowercase hex HMAC-SHA256 with the shared secret.
- ``ED25519`` keys: base64 of the 64-byte Ed25519 signature. Rocky only
  holds your public key; the seed never leaves your machine.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Mapping, Protocol
from urllib.parse import quote, urlencode


class Signer(Protocol):
    def sign(self, payload: str) -> str: ...


class HmacSigner:
    """HMAC-SHA256 over the canonical payload, lowercase hex."""

    def __init__(self, secret: str) -> None:
        self._secret = secret.encode()

    def sign(self, payload: str) -> str:
        return hmac.new(self._secret, payload.encode(), hashlib.sha256).hexdigest()


class Ed25519Signer:
    """Ed25519 over the canonical payload, base64. Requires ``pynacl``."""

    def __init__(self, seed: bytes) -> None:
        from nacl.signing import SigningKey  # imported lazily: HMAC users need no nacl

        if len(seed) != 32:
            raise ValueError("Ed25519 seed must be exactly 32 bytes")
        self._key = SigningKey(seed)
        self.public_key_b64 = base64.b64encode(bytes(self._key.verify_key)).decode()

    @classmethod
    def from_file(cls, path: str) -> "Ed25519Signer":
        """Load a seed stored as raw 32 bytes, 64 hex chars, base64, or a PKCS#8 PEM
        (``openssl genpkey -algorithm ed25519``)."""
        raw = open(path, "rb").read()
        return cls(parse_seed(raw))

    def sign(self, payload: str) -> str:
        return base64.b64encode(self._key.sign(payload.encode()).signature).decode()


# PKCS#8 prefix for an Ed25519 private key: SEQUENCE / version / AlgorithmIdentifier
# (OID 1.3.101.112) / OCTET STRING wrapping the 32-byte seed.
_PKCS8_ED25519_PREFIX = bytes.fromhex("302e020100300506032b657004220420")


def parse_seed(raw: bytes) -> bytes:
    """Return the 32-byte seed from any of the common on-disk formats."""
    if len(raw) == 32:
        return raw
    text = raw.decode("ascii", "ignore").strip()
    if text.startswith("-----BEGIN"):
        body = "".join(line for line in text.splitlines() if not line.startswith("-----"))
        der = base64.b64decode(body)
        if not der.startswith(_PKCS8_ED25519_PREFIX):
            raise ValueError("PEM is not a PKCS#8 Ed25519 private key")
        return der[len(_PKCS8_ED25519_PREFIX):][:32]
    if len(text) == 64:
        try:
            return bytes.fromhex(text)
        except ValueError:
            pass
    for decode in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            candidate = decode(text + "=" * (-len(text) % 4))
        except Exception:  # noqa: BLE001 - try the next alphabet
            continue
        if len(candidate) == 32:
            return candidate
    raise ValueError("seed is not raw-32 / hex-64 / base64-32 / PKCS#8 PEM")


def canonical_query(params: Mapping[str, object]) -> str:
    """Parameters in insertion order, ``None`` values dropped, urlencoded.

    ``urlencode`` leaves letters, digits, ``-``, ``_``, ``.`` and ``~`` alone,
    so the string on the wire is exactly the string that was signed.
    """
    return urlencode([(k, v) for k, v in params.items() if v is not None])


def signed_query(params: Mapping[str, object], signer: Signer) -> str:
    """Canonical payload with ``&signature=`` appended **last**."""
    payload = canonical_query(params)
    return f"{payload}&signature={quote(signer.sign(payload), safe='')}"


# Published test vectors — run ``python -m rocky_spot.signing`` to check a signer.
HMAC_VECTOR_SECRET = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
HMAC_VECTOR_PAYLOAD = (
    "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1"
    "&recvWindow=5000&timestamp=1499827319559"
)
HMAC_VECTOR_SIG = "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"

ED25519_VECTOR_SEED = bytes([7] * 32)
ED25519_VECTOR_PUBKEY = "6kpsY+KcUgq+9VB7Ey7F+ZVHdq6+vnuSQh7qaRRG0iw="
ED25519_VECTOR_PAYLOAD = (
    "symbol=CBTC-USDCB&side=BUY&type=LIMIT&quantity=0.001&price=50000&timestamp=1756600000000"
)
ED25519_VECTOR_SIG = (
    "chwbFjh1nJSjnj+i0fFMMmtTUigvPTjwk5maFhIFWrf24/xNQohyGlGAhXQS6ciKveL7pQQ7Gy4VfodWpB9fDQ=="
)


def self_test() -> None:
    assert HmacSigner(HMAC_VECTOR_SECRET).sign(HMAC_VECTOR_PAYLOAD) == HMAC_VECTOR_SIG
    ed = Ed25519Signer(ED25519_VECTOR_SEED)
    assert ed.public_key_b64 == ED25519_VECTOR_PUBKEY
    assert ed.sign(ED25519_VECTOR_PAYLOAD) == ED25519_VECTOR_SIG


if __name__ == "__main__":
    self_test()
    print("signing self-test OK (HMAC + Ed25519 vectors)")

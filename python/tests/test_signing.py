from rocky_spot import signing


def test_hmac_golden_vector():
    assert signing.HmacSigner(signing.HMAC_VECTOR_SECRET).sign(signing.HMAC_VECTOR_PAYLOAD) == signing.HMAC_VECTOR_SIG


def test_ed25519_reference_vector():
    ed = signing.Ed25519Signer(signing.ED25519_VECTOR_SEED)
    assert ed.public_key_b64 == signing.ED25519_VECTOR_PUBKEY
    assert ed.sign(signing.ED25519_VECTOR_PAYLOAD) == signing.ED25519_VECTOR_SIG


def test_signature_is_last_and_none_dropped():
    q = signing.signed_query({"symbol": "CBTC-USDCB", "price": None, "timestamp": 1}, signing.HmacSigner("x"))
    assert q.startswith("symbol=CBTC-USDCB&timestamp=1&signature=")
    assert "price" not in q


def test_parse_seed_formats():
    seed = signing.ED25519_VECTOR_SEED
    assert signing.parse_seed(seed) == seed
    assert signing.parse_seed(seed.hex().encode()) == seed
    import base64
    assert signing.parse_seed(base64.b64encode(seed)) == seed
    pem = b"-----BEGIN PRIVATE KEY-----\n" + base64.b64encode(signing._PKCS8_ED25519_PREFIX + seed) + b"\n-----END PRIVATE KEY-----\n"
    assert signing.parse_seed(pem) == seed

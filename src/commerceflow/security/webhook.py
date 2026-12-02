"""WooCommerce webhook signatures.

WooCommerce sends `X-WC-Webhook-Signature: base64(HMAC-SHA256(secret, raw_body))`.

Two rules that matter:
1. Verify over the RAW bytes you received. If you parse and re-serialize JSON first, whitespace and key
   order change, the bytes change, and the signature no longer matches (or worse, you start "fixing" it).
2. Compare with `hmac.compare_digest` (constant time), never with `==`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac


def sign(body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def verify(body: bytes, signature: str | None, secret: str) -> bool:
    if not secret:
        # Misconfiguration must not silently accept everything.
        raise RuntimeError("webhook secret is not configured")
    if not signature:
        return False
    # Compare bytes, not str: compare_digest raises TypeError on non-ASCII str, and header values
    # can contain any latin-1 character an attacker chooses. A bad signature must be a 401, not a 500.
    expected = sign(body, secret).encode("ascii")
    return hmac.compare_digest(expected, signature.strip().encode("utf-8"))

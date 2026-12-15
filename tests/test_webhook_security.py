import json
import secrets

import pytest

from commerceflow.security.webhook import sign, verify

SECRET = secrets.token_urlsafe(24)
BODY = b'{"id": 1001, "total": "186.96"}'


def test_valid_signature_is_accepted():
    assert verify(BODY, sign(BODY, SECRET), SECRET)


def test_tampered_body_is_rejected():
    tampered = BODY.replace(b"186.96", b"1.00")
    assert not verify(tampered, sign(BODY, SECRET), SECRET)


def test_missing_or_wrong_signature_is_rejected():
    assert not verify(BODY, None, SECRET)
    assert not verify(BODY, "", SECRET)
    assert not verify(BODY, sign(BODY, "other-secret"), SECRET)


def test_reserialized_json_breaks_the_signature():
    """Why we verify the raw body: same data, different bytes, different signature."""
    reserialized = json.dumps(json.loads(BODY), separators=(",", ":")).encode()
    assert json.loads(reserialized) == json.loads(BODY)
    assert not verify(reserialized, sign(BODY, SECRET), SECRET)


def test_empty_secret_is_a_configuration_error():
    with pytest.raises(RuntimeError):
        verify(BODY, "x", "")


def test_non_ascii_signature_is_rejected_without_crashing():
    assert not verify(BODY, "imzä-ş", SECRET)

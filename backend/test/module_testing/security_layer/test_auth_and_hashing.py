"""JWT access/refresh tokens and argon2 password hashing.

Skipped automatically if PyJWT / python-dotenv / passlib+argon2 are missing.
"""
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

jwt = pytest.importorskip("jwt")
pytest.importorskip("dotenv")

from security_layer import auth  # noqa: E402

SECRET = "test-secret-key-that-is-long-enough-for-hs256"


@pytest.fixture(autouse=True)
def jwt_settings(monkeypatch):
    # Settings are read from .env at import time; pin them for the tests.
    monkeypatch.setattr(auth, "JWT_SECRET_KEY", SECRET)
    monkeypatch.setattr(auth, "JWT_ALGORITHM", "HS256")


def _decode(token):
    return jwt.decode(token, SECRET, algorithms=["HS256"])


# --------------------------------------------------------------------------- #
# access tokens
# --------------------------------------------------------------------------- #


def test_access_token_round_trip():
    token = auth.create_access_token("user-123")
    assert auth.verify_access_token(token) == "user-123"


def test_access_token_claims_and_default_expiry():
    before = datetime.now(timezone.utc)
    claims = _decode(auth.create_access_token("u"))

    assert claims["sub"] == "u"
    assert claims["type"] == "access"
    exp = datetime.fromtimestamp(claims["exp"], timezone.utc)
    assert timedelta(minutes=14) < exp - before <= timedelta(minutes=15, seconds=5)


def test_access_token_custom_expiry():
    claims = _decode(auth.create_access_token("u", timedelta(hours=2)))
    assert claims["exp"] - claims["iat"] == pytest.approx(7200, abs=5)


def test_expired_access_token_raises():
    token = auth.create_access_token("u", timedelta(seconds=-10))
    with pytest.raises(auth.TokenExpiredError):
        auth.verify_access_token(token)


def test_tampered_or_garbage_token_is_invalid():
    token = auth.create_access_token("u")
    head, body, sig = token.split(".")
    tampered = ".".join([head, body, sig[::-1]])

    for bad in [tampered, "not-a-jwt", ""]:
        with pytest.raises(auth.InvalidTokenError):
            auth.verify_access_token(bad)


def test_token_signed_with_other_key_is_invalid():
    forged = jwt.encode(
        {"sub": "u", "type": "access", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        "some-other-secret-key-that-is-long-enough",
        algorithm="HS256",
    )
    with pytest.raises(auth.InvalidTokenError):
        auth.verify_access_token(forged)


def test_alg_none_token_is_rejected():
    unsigned = jwt.encode(
        {"sub": "u", "type": "access", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        None,
        algorithm="none",
    )
    with pytest.raises(auth.InvalidTokenError):
        auth.verify_access_token(unsigned)


def test_empty_sub_is_rejected():
    token = jwt.encode(
        {"sub": "", "type": "access", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        SECRET,
        algorithm="HS256",
    )
    with pytest.raises(auth.InvalidTokenError):
        auth.verify_access_token(token)


# --------------------------------------------------------------------------- #
# refresh / session tokens and type confusion
# --------------------------------------------------------------------------- #


def test_session_token_round_trip_and_default_expiry():
    token = auth.create_session_token("user-9")
    assert auth.verify_refresh_token(token) == "user-9"
    claims = _decode(token)
    assert claims["type"] == "refresh"
    assert claims["exp"] - claims["iat"] == pytest.approx(86400, abs=5)


def test_expired_refresh_token_raises():
    token = auth.create_session_token("u", timedelta(seconds=-10))
    with pytest.raises(auth.TokenExpiredError):
        auth.verify_refresh_token(token)


def test_refresh_token_cannot_be_used_as_access_token():
    with pytest.raises(auth.TokenError):
        auth.verify_access_token(auth.create_session_token("u"))


def test_access_token_cannot_be_used_as_refresh_token():
    with pytest.raises(auth.TokenError):
        auth.verify_refresh_token(auth.create_access_token("u"))


# --------------------------------------------------------------------------- #
# password hashing
# --------------------------------------------------------------------------- #


@pytest.fixture
def hashing():
    pytest.importorskip("passlib")
    pytest.importorskip("argon2")
    from security_layer import hashing

    return hashing


def test_password_hash_verifies(hashing):
    hashed = hashing.hash_password("correct horse battery staple")
    assert hashed.startswith("$argon2")
    assert "correct horse" not in hashed
    assert hashing.verify_password("correct horse battery staple", hashed)
    assert not hashing.verify_password("wrong password", hashed)


def test_password_hash_is_salted(hashing):
    assert hashing.hash_password("same") != hashing.hash_password("same")

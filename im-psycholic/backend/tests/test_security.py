"""Auth primitives: PBKDF2 passwords + HS256 JWT."""
import time

from app import security


def test_password_hash_roundtrip():
    h = security.hash_password("s3cret-pass")
    assert h != "s3cret-pass"
    assert security.verify_password("s3cret-pass", h) is True
    assert security.verify_password("wrong", h) is False


def test_password_hashes_are_salted():
    a = security.hash_password("same")
    b = security.hash_password("same")
    assert a != b  # different salts


def test_malformed_hash_rejected():
    assert security.verify_password("x", "garbage") is False
    assert security.verify_password("x", "") is False


def test_jwt_roundtrip():
    tok = security.create_token("alice", "admin")
    claims = security.decode_token(tok)
    assert claims["sub"] == "alice"
    assert claims["role"] == "admin"
    assert claims["exp"] > time.time()


def test_jwt_tamper_rejected():
    tok = security.create_token("alice", "operator")
    header, payload, sig = tok.split(".")
    forged = f"{header}.{payload}x.{sig}"
    assert security.decode_token(forged) is None
    assert security.decode_token("not-a-token") is None
    assert security.decode_token("") is None


def test_admin_bootstrapped_once():
    security.ensure_admin_user()
    from app import db
    users = db.query_all("SELECT username FROM users WHERE username=?", ("tester",))
    assert len(users) == 1

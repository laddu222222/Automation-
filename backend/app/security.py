"""Authentication & authorization (stdlib crypto only).

- Passwords: PBKDF2-HMAC-SHA256 with per-user salt.
- Sessions: minimal HS256 JWT implementation (no external deps).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Optional

from .config import settings
from . import db
from .logging_setup import log

PBKDF2_ITERATIONS = 310_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return "pbkdf2$%d$%s$%s" % (PBKDF2_ITERATIONS, base64.b64encode(salt).decode(),
                                base64.b64encode(dk).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_b64, hash_b64 = stored.split("$")
        if algo != "pbkdf2":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, int(iters))
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def create_token(username: str, role: str = "operator") -> str:
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64(json.dumps({
        "sub": username,
        "role": role,
        "iat": int(time.time()),
        "exp": int(time.time()) + settings.jwt_expire_hours * 3600,
    }).encode())
    sig = hmac.new(settings.app_secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64(sig)}"


def decode_token(token: str) -> Optional[dict]:
    try:
        header, payload, sig = token.split(".")
        expected = hmac.new(settings.app_secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64decode(sig)):
            return None
        claims = json.loads(_b64decode(payload))
        if claims.get("exp", 0) < time.time():
            return None
        return claims
    except Exception:
        return None


def ensure_admin_user() -> None:
    """Bootstrap the first admin from environment on first run.

    There is NO default password: if ADMIN_PASSWORD is unset a random one is
    generated and printed once so the operator can read it from the log.
    """
    existing = db.query_one("SELECT id FROM users WHERE username = ?", (settings.admin_username,))
    if existing:
        return
    password = settings.admin_password
    if not password:
        password = secrets.token_urlsafe(14)
        log.warning("ADMIN_PASSWORD not set - generated one-time password for "
                    "'%s': %s (set ADMIN_PASSWORD in backend/.env to make it stable)",
                    settings.admin_username, password)
    db.execute(
        "INSERT INTO users(username, password_hash, role, created_at) VALUES (?,?,?,?)",
        (settings.admin_username, hash_password(password), "admin", db.iso()),
    )


def authenticate(username: str, password: str) -> Optional[dict]:
    user = db.query_one("SELECT * FROM users WHERE username = ?", (username,))
    if user and verify_password(password, user["password_hash"]):
        return user
    return None


def bootstrap_app_secret() -> None:
    """Persist a random APP_SECRET on first boot if the operator left the default."""
    if settings.app_secret not in ("", "change-me-to-a-long-random-string", "dev-secret-change-me"):
        return
    stored = db.query_one("SELECT value FROM settings_kv WHERE key = 'app_secret'")
    if stored:
        object.__setattr__(settings, "app_secret", stored["value"])
    else:
        secret = secrets.token_urlsafe(48)
        db.execute("INSERT INTO settings_kv(key, value, updated_at) VALUES ('app_secret', ?, ?)",
                   (secret, db.iso()))
        object.__setattr__(settings, "app_secret", secret)

"""Authentication (password hashing + JWT) and role-based authorization."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import sys
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import db

TOKEN_TTL = timedelta(hours=int(os.getenv("AUTH_TOKEN_HOURS", "8")))
_ALGO = "HS256"

_SECRET = os.getenv("AUTH_SECRET")
if not _SECRET:
    _SECRET = secrets.token_urlsafe(48)
    print("WARNING: AUTH_SECRET is not set; using a random key. Everyone is logged out "
          "when the server restarts. Set AUTH_SECRET in .env to keep sessions.", file=sys.stderr)


# ---------------------------------------------------------------------------
# Passwords: scrypt from the standard library
# ---------------------------------------------------------------------------
_N, _R, _P = 2 ** 14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(key).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, key_b64 = stored.split("$")
        key = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), n=_N, r=_R, p=_P)
        return hmac.compare_digest(key, base64.b64decode(key_b64))
    except (ValueError, TypeError):
        return False


# Used so a login for an unknown email costs the same time as a wrong password.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


def authenticate(email: str, password: str) -> dict | None:
    user = db.get_user_by_email(email)
    if user is None:
        verify_password(password, _DUMMY_HASH)
        return None
    return user if verify_password(password, user["password_hash"]) else None


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------
def issue_token(user: dict) -> str:
    now = datetime.now(timezone.utc)
    claims = {"sub": str(user["id"]), "role": user["role"], "iat": now, "exp": now + TOKEN_TTL}
    return jwt.encode(claims, _SECRET, algorithm=_ALGO)


_bearer = HTTPBearer(auto_error=False)


def current_user(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> dict:
    unauthorized = HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated",
                                 headers={"WWW-Authenticate": "Bearer"})
    if creds is None:
        raise unauthorized
    try:
        claims = jwt.decode(creds.credentials, _SECRET, algorithms=[_ALGO])
        user = db.get_user(int(claims["sub"]))
    except (jwt.PyJWTError, KeyError, ValueError):
        raise unauthorized
    if user is None:
        raise unauthorized
    # Role comes from the database, not the token, so a demoted admin loses access at once.
    return user


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin access required")
    return user


def ensure_admin_from_env() -> None:
    """Create the admin account from ADMIN_EMAIL / ADMIN_PASSWORD if it doesn't exist."""
    email, password = os.getenv("ADMIN_EMAIL"), os.getenv("ADMIN_PASSWORD")
    if not (email and password):
        return
    existing = db.get_user_by_email(email)
    if existing is None:
        db.create_user(email, "Administrator", hash_password(password), role="admin")
        print(f"Created admin account {email}", file=sys.stderr)
    elif existing["role"] != "admin":
        print(f"WARNING: {email} exists as a regular user; not promoting it to admin.", file=sys.stderr)

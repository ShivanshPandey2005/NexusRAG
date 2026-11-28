"""Real authentication: PBKDF2 password hashing + HS256 JWT (stdlib only)."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from typing import Optional, Dict, Any

from fastapi import Depends, HTTPException, Request, status

from backend.config import settings
from backend.memory import memory_service, DbUser

PBKDF2_ITERS = 200_000
TOKEN_TTL_SECONDS = 24 * 3600
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# If AUTH_SECRET is not configured, use a random per-process secret: tokens stay
# secure but are invalidated on restart. Set AUTH_SECRET on the host for persistence.
_IS_PROD = bool(os.getenv("RENDER")) or os.getenv("NODE_ENV") == "production" or os.getenv("REQUIRE_AUTH_SECRET") == "1"
if _IS_PROD and len(settings.AUTH_SECRET) < 32:
    # Fail fast: a random per-process secret would log everyone out on each restart/redeploy.
    raise RuntimeError("AUTH_SECRET must be set (32+ characters) in production")
_SECRET = (settings.AUTH_SECRET or secrets.token_urlsafe(48)).encode()


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERS)
    return f"pbkdf2${PBKDF2_ITERS}${_b64e(salt)}${_b64e(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt, dk = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), _b64d(salt), int(iters))
        return hmac.compare_digest(calc, _b64d(dk))
    except Exception:
        return False


def sign_token(user_id: str, email: str, name: str, ttl: int = TOKEN_TTL_SECONDS) -> str:
    header = _b64e(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64e(json.dumps({"sub": user_id, "email": email, "name": name,
                                "exp": int(time.time()) + ttl}).encode())
    sig = _b64e(hmac.new(_SECRET, f"{header}.{payload}".encode(), hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"


def verify_token(token: str) -> Optional[Dict[str, Any]]:
    try:
        header, payload, sig = token.split(".")
        expected = _b64e(hmac.new(_SECRET, f"{header}.{payload}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        if json.loads(_b64d(header)).get("alg") != "HS256":
            return None
        data = json.loads(_b64d(payload))
        if data.get("exp", 0) < time.time():
            return None
        return data
    except Exception:
        return None


def create_user(name: str, email: str, password: str) -> Dict[str, str]:
    email = email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")
    if len(password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters")
    if not name.strip():
        raise HTTPException(status_code=400, detail="Name is required")
    db = memory_service.SessionLocal()
    try:
        if db.query(DbUser).filter(DbUser.email == email).first():
            raise HTTPException(status_code=409, detail="An account with this email already exists")
        user = DbUser(id=f"usr-{uuid.uuid4().hex[:12]}", email=email, name=name.strip(),
                      password_hash=hash_password(password))
        db.add(user)
        db.commit()
        return {"id": user.id, "email": user.email, "name": user.name}
    finally:
        db.close()


def authenticate(email: str, password: str) -> Dict[str, str]:
    db = memory_service.SessionLocal()
    try:
        user = db.query(DbUser).filter(DbUser.email == email.strip().lower()).first()
        # verify against a dummy hash when user is missing to keep timing similar
        ok = verify_password(password, user.password_hash if user else hash_password("x"))
        if not user or not ok:
            raise HTTPException(status_code=401, detail="Invalid email or password")
        return {"id": user.id, "email": user.email, "name": user.name}
    finally:
        db.close()


async def current_user(request: Request) -> Dict[str, Any]:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    data = verify_token(header[7:].strip())
    if not data:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")
    return {"id": data["sub"], "email": data["email"], "name": data["name"]}


def scope_kb(user_id: str, kb_id: str) -> str:
    """Namespace a knowledge-base id per user so users never see each other's chunks."""
    return f"{user_id}:{kb_id}"

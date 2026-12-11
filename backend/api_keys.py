"""API keys: who may use the JSON API (/api/v1, backend/routers/api.py).

Only admins. A key is made at /admin/api-keys (backend/routers/api_keys.py),
shown once, and only its SHA-256 is stored (a random 256-bit key needs no slow
hash). Every API request sends it as `Authorization: Bearer lbk_…`; the
session cookie counts for nothing there, and a key never logs anyone into the
pages. A key stops working when it is revoked, when it expires, and as soon as
its owner is no longer an admin.
"""
import hashlib
import secrets
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models import ApiKey, User

KEY_START = "lbk_"
PREFIX_LENGTH = 10            # "lbk_" and six characters, shown to tell keys apart
USED_EVERY = timedelta(minutes=1)   # last_used_at isn't written more often than this


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_key() -> tuple[str, str, str]:
    """A fresh key: (the key, its prefix, its hash)."""
    key = KEY_START + secrets.token_urlsafe(32)
    return key, key[:PREFIX_LENGTH], hash_key(key)


def _refuse(status: int, detail: str):
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    raise HTTPException(status_code=status, detail=detail, headers=headers)


async def require_api_admin(request: Request, db: AsyncSession = Depends(get_db)) -> User:
    """The admin whose key came with the request; 401 without a working key, 403 if
    its owner isn't an admin any more. The key's name is kept in request.state.api_key."""
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    key = key.strip()
    if scheme.lower() != "bearer" or not key.startswith(KEY_START):
        _refuse(401, "An API key is needed: send it as 'Authorization: Bearer lbk_…'.")
    api_key = (await db.execute(select(ApiKey).where(ApiKey.key_hash == hash_key(key)))).scalar_one_or_none()
    now = datetime.now()
    if api_key is None or api_key.revoked_at is not None or api_key.user is None:
        _refuse(401, "This API key doesn't work (unknown or revoked).")
    if api_key.expires_at is not None and api_key.expires_at <= now:
        _refuse(401, "This API key has expired.")
    user = api_key.user
    if not user.is_admin:
        _refuse(403, "The API is for admins only.")
    if api_key.last_used_at is None or now - api_key.last_used_at >= USED_EVERY:
        api_key.last_used_at = now
        await db.commit()
    request.state.api_key = api_key.name
    return user


def via_api(request: Request, detail: str | None = None) -> str:
    """An activity log detail saying the action came through the API, and with which key."""
    note = f"API key “{getattr(request.state, 'api_key', '?')}”"
    return f"{detail} · {note}" if detail else note

"""API keys: who may use the JSON API (/api/v1, backend/routers/api.py), and for what.

Anyone with an account can make keys for themselves at /profile/api-keys
(backend/routers/api_keys.py). A key is shown once, and only its SHA-256 is
stored (a random 256-bit key needs no slow hash). Every API request sends it
as `Authorization: Bearer lbk_…`; the session cookie counts for nothing there,
and a key never logs anyone into the pages. A key stops working when it is
revoked or expires.

What a key may do is the smaller of two things, as with GitHub's fine-grained
tokens: its scopes (per topic, TOPICS: none, read or write; and deleting, a
tick of its own) and what its owner can do on the pages right now. Every API
route names its topic and level with `scope(...)`; the route then checks the
owner's rights on the sample, study… as its page does. The `admin` topic is
for admins only, and stops working as soon as the owner isn't one.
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

# What a key can be given access to, in the order the form shows them: (topic, label, what it covers).
# Labels and descriptions are English, translated on the pages (backend/translations/).
TOPICS = {
    "samples": ("Samples", "Samples, their steps, analyses, devices and files, import and update, manifestos, "
                           "shares and hand-overs, as the pages allow you."),
    "approvals": ("Approvals", "Proposed entries and access requests waiting for you."),
    "studies": ("Studies", "Studies: their samples, notes, references and files."),
    "procedures": ("Procedures", "Procedures and their files."),
    "calendar": ("Calendar", "Equipment bookings."),
    "catalogue": ("Catalogue", "Substrates, partners, step and analysis types, dropdown lists."),
    "opportunities": ("Opportunities", "Schools, fellowships and calls: read, add, and review if you are a reviewer."),
    "suggestions": ("Suggestions", "Suggestions for the logbook."),
    "profile": ("Your profile", "Your name and initials, and asking for more of the logbook. Your e-mail and password are "
                                "only changed on the pages."),
    "team": ("Your team", "Coordinators only: your team's members, their accounts, access and passwords."),
    "admin": ("Administration", "Admins only: people and teams, types, dropdown lists, equipment, opportunity "
                                "sources, the activity log, CSV exports, IDs, any sample's owner."),
}
ADMIN_TOPIC = "admin"
TEAM_TOPIC = "team"   # for coordinators, as the My team page
LEVELS = ("read", "write")


# The access area (models.ACCESS_AREAS, backend/access.py) each topic needs; suggestions and profile need none, team is for
# coordinators, admin for admins
TOPIC_AREAS = {"samples": "lab", "approvals": "lab", "studies": "lab", "procedures": "lab", "catalogue": "lab",
               "calendar": "calendar", "opportunities": "opportunities"}


def topics_for(user: User) -> list[str]:
    """The topics this person can give a key (and that a key of theirs works for, checked on each call)."""
    return [t for t in TOPICS if (user.is_admin if t == ADMIN_TOPIC else user.is_coordinator if t == TEAM_TOPIC
                                  else t not in TOPIC_AREAS or user.has_area(TOPIC_AREAS[t]))]


def full_scopes(user: User) -> dict[str, str]:
    """Everything this person can do."""
    return {t: "write" for t in topics_for(user)}


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_key() -> tuple[str, str, str]:
    """A fresh key: (the key, its prefix, its hash)."""
    key = KEY_START + secrets.token_urlsafe(32)
    return key, key[:PREFIX_LENGTH], hash_key(key)


def _refuse(status: int, detail: str):
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    raise HTTPException(status_code=status, detail=detail, headers=headers)


async def require_api_key(request: Request, db: AsyncSession = Depends(get_db)) -> User:
    """The person whose key came with the request; 401 without a working key. The key is
    kept in request.state.api_key_obj, its name in request.state.api_key. Set on every API
    router, so no route is left open; each route also names its `scope`."""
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
    if api_key.last_used_at is None or now - api_key.last_used_at >= USED_EVERY:
        api_key.last_used_at = now
        await db.commit()
    request.state.api_key = api_key.name
    request.state.api_key_obj = api_key
    return user


def allows(api_key: ApiKey, topic: str, level: str = "read", delete: bool = False) -> bool:
    if api_key.user is not None and topic not in topics_for(api_key.user):
        return False   # its owner can't use that part of the logbook (any more)
    have = (api_key.scopes or {}).get(topic)
    return (have in LEVELS and LEVELS.index(have) >= LEVELS.index(level)
            and (not delete or api_key.can_delete))


def scope(topic: str | None, level: str = "read", delete: bool = False):
    """A route's dependency saying what the key needs: `topic` (one of TOPICS; None: any working key,
    for /me) at `level` (read or write), and the delete tick if it deletes. Returns the key's owner; 403 if the key can't, or if
    the topic is admin and the owner isn't an admin (any more). Each API route has exactly one
    (tests/test_api.py checks), and then checks the owner's rights on what it touches."""
    assert (topic is None or topic in TOPICS) and level in LEVELS

    async def check(request: Request, user: User = Depends(require_api_key)) -> User:
        api_key = request.state.api_key_obj
        if topic is None:
            return user
        if topic == ADMIN_TOPIC and not user.is_admin:
            _refuse(403, "This is for admins only.")
        if topic == TEAM_TOPIC and not user.is_coordinator:
            _refuse(403, "This is for team coordinators only.")
        if topic not in topics_for(user):   # an access area its owner doesn't have (any more)
            _refuse(403, f"Your account can't use {topic}: ask for access on your profile.")
        if not allows(api_key, topic, level):
            _refuse(403, f"This key has no {level} access to {topic}.")
        if delete and not api_key.can_delete:
            _refuse(403, "This key can't delete.")
        return user

    check.api_scope = (topic, level, delete)
    return check


def need_admin(user: User) -> None:
    """Inside a route of another topic: this part is for admins only (as on the pages)."""
    if not user.is_admin:
        _refuse(403, "Only an admin can do this.")


def forbid(detail: str = "You don't have access to this.") -> None:
    _refuse(403, detail)


def via_api(request: Request, detail: str | None = None) -> str:
    """An activity log detail saying the action came through the API, and with which key."""
    note = f"API key “{getattr(request.state, 'api_key', '?')}”"
    return f"{detail} · {note}" if detail else note

"""API key pages (see backend/api_keys.py).

/profile/api-keys: anyone's own keys. Make one (shown once) with what it may touch, per topic
(none / read / write; the admin topic for admins only) and whether it may delete; see when each
was last used; revoke one. Only your own keys are listed: nobody else sees their names.
Also the AGENTS-API.md for an AI assistant using the API (backend/api_guide.py).

/admin/api-keys (Configurations): for admins, who has working keys, how many, whether any reaches
the admin topic or can delete, and when one was last used; no names or prefixes. An admin can
revoke all of one person's keys (someone leaving, a key that leaked).
"""
from datetime import datetime, time

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.activity import log as log_activity
from backend.api_guide import guide
from backend.api_keys import ADMIN_TOPIC, LEVELS, TOPICS, new_key, topics_for
from backend.auth import require_login
from backend.config import settings
from backend.database import get_db
from backend.i18n import t
from backend.models import ApiKey, User
from backend.routers.admin import require_admin
from backend.templating import templates

router = APIRouter(prefix="/profile/api-keys", tags=["api"])
admin_router = APIRouter(prefix="/admin/api-keys", tags=["api"])
BACK = "/profile/api-keys"


def _working(key: ApiKey, now: datetime) -> bool:
    return key.revoked_at is None and (key.expires_at is None or key.expires_at > now)


async def _page(request: Request, db: AsyncSession, user: User, new_key: dict | None = None):
    keys = list((await db.execute(select(ApiKey).where(ApiKey.user_id == user.id)
                                  .order_by(ApiKey.revoked_at.is_not(None), ApiKey.id.desc()))).scalars())
    return templates.TemplateResponse("profile/api_keys.html", {
        "request": request, "current_user": user, "now": datetime.now(), "keys": keys,
        "topics": {k: TOPICS[k] for k in topics_for(user)}, "admin_topic": ADMIN_TOPIC,
        "new_key": new_key, "base_url": settings.BASE_URL.rstrip("/"),
        "flash": request.session.pop("flash", None), "flash_error": request.session.pop("flash_error", None),
    })


@router.get("", response_class=HTMLResponse)
async def keys_page(request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(require_login)):
    return await _page(request, db, user)


@router.get("/AGENTS-API.md", response_class=PlainTextResponse)
async def agents_md(user: User = Depends(require_login)):
    """Instructions for an AI assistant using the API in this person's name (backend/api_guide.py)."""
    return PlainTextResponse(guide(user), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="AGENTS-API.md"'})


@router.get("/AGENTS.md")
async def old_agents_md(user: User = Depends(require_login)):
    """Its old name, for links kept from before."""
    return RedirectResponse("/profile/api-keys/AGENTS-API.md", status_code=301)


@router.post("/new", response_class=HTMLResponse)
async def make_key(request: Request, name: str = Form(""), expires: str = Form(""), can_delete: str = Form(""),
                   db: AsyncSession = Depends(get_db), user: User = Depends(require_login)):
    name = name.strip()[:100]
    if not name:
        request.session["flash_error"] = t(request, "Give the key a name, to know later what it is for.")
        return RedirectResponse(BACK, status_code=303)
    form = await request.form()
    allowed = topics_for(user)
    scopes = {}
    for topic in TOPICS:
        level = str(form.get(f"scope_{topic}") or "")
        if level not in LEVELS:
            continue
        if topic not in allowed:
            raise HTTPException(status_code=403, detail="Only admins can give a key the administration topic.")
        scopes[topic] = level
    if not scopes:
        request.session["flash_error"] = t(request, "Give the key access to at least one topic.")
        return RedirectResponse(BACK, status_code=303)
    expires_at = None
    if expires:
        try:
            expires_at = datetime.combine(datetime.strptime(expires, "%Y-%m-%d").date(), time(23, 59, 59))
        except ValueError:
            request.session["flash_error"] = t(request, "That isn't a date.")
            return RedirectResponse(BACK, status_code=303)
    key, prefix, key_hash = new_key()
    db.add(ApiKey(user_id=user.id, name=name, prefix=prefix, key_hash=key_hash, expires_at=expires_at,
                  scopes=scopes, can_delete=bool(can_delete)))
    log_activity(db, user, "api_key_created", name, user,
                 ", ".join(f"{k}: {v}" for k, v in scopes.items()) + (", delete" if can_delete else ""))
    await db.commit()
    # Shown once, on this page (not through the session cookie, which is signed but readable); only its hash is kept
    return await _page(request, db, user, {"name": name, "key": key})


@router.post("/{key_id}/revoke")
async def revoke_key(request: Request, key_id: int, db: AsyncSession = Depends(get_db),
                     user: User = Depends(require_login)):
    """Revoke one of your own keys (someone else's is not found: an admin uses "revoke all")."""
    api_key = await db.get(ApiKey, key_id)
    if api_key is None or api_key.user_id != user.id:
        raise HTTPException(status_code=404, detail="Key not found")
    if api_key.revoked_at is None:
        api_key.revoked_at = datetime.now()
        log_activity(db, user, "api_key_revoked", api_key.name, user)
        await db.commit()
        request.session["flash"] = t(request, "Key {name} revoked: it no longer works.", name=api_key.name)
    return RedirectResponse(BACK, status_code=303)


# ── Admins: who has keys ─────────────────────────────────────────────────────

@admin_router.get("", response_class=HTMLResponse)
async def overview(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    now = datetime.now()
    people: dict[int, dict] = {}
    for k in (await db.execute(select(ApiKey))).scalars():
        if not _working(k, now) or k.user is None:
            continue
        row = people.setdefault(k.user_id, {"user": k.user, "count": 0, "admin": False, "delete": False,
                                            "write": False, "last_used": None})
        row["count"] += 1
        row["admin"] |= ADMIN_TOPIC in (k.scopes or {})
        row["write"] |= "write" in (k.scopes or {}).values()
        row["delete"] |= k.can_delete
        if k.last_used_at and (row["last_used"] is None or k.last_used_at > row["last_used"]):
            row["last_used"] = k.last_used_at
    return templates.TemplateResponse("admin/api_keys.html", {
        "request": request, "current_user": admin,
        "people": sorted(people.values(), key=lambda r: r["user"].display_name.lower()),
        "flash": request.session.pop("flash", None),
    })


@admin_router.post("/people/{user_id}/revoke-all")
async def revoke_all(request: Request, user_id: int, db: AsyncSession = Depends(get_db),
                     admin: User = Depends(require_admin)):
    """Revoke every working key of one person."""
    person = await db.get(User, user_id)
    if person is None:
        raise HTTPException(status_code=404, detail="User not found")
    now = datetime.now()
    keys = [k for k in (await db.execute(select(ApiKey).where(ApiKey.user_id == user_id))).scalars()
            if _working(k, now)]
    for k in keys:
        k.revoked_at = now
    if keys:
        log_activity(db, admin, "api_key_revoked", f"all ({len(keys)})", person)
        await db.commit()
    request.session["flash"] = t(request, "{name}'s keys revoked: {n}.", name=person.display_name, n=len(keys))
    return RedirectResponse("/admin/api-keys", status_code=303)

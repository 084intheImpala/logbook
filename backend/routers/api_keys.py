"""Admin page for API keys (/admin/api-keys): make one (shown once), see
when each was last used, revoke. Each admin makes their own keys and sees
them; any admin can revoke anyone's. See backend/api_keys.py."""
from datetime import datetime, time

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.activity import log as log_activity
from backend.api_keys import new_key
from backend.config import settings
from backend.database import get_db
from backend.i18n import t
from backend.models import ApiKey, User
from backend.routers.admin import require_admin
from backend.templating import templates

router = APIRouter(prefix="/admin/api-keys", tags=["api"])
BACK = "/admin/api-keys"


async def _page(request: Request, db: AsyncSession, admin: User, new_key: dict | None = None):
    keys = list((await db.execute(select(ApiKey).order_by(ApiKey.revoked_at.is_not(None), ApiKey.id.desc())))
                .scalars())
    return templates.TemplateResponse("admin/api_keys.html", {
        "request": request, "current_user": admin, "now": datetime.now(),
        "mine": [k for k in keys if k.user_id == admin.id],
        "others": [k for k in keys if k.user_id != admin.id and k.revoked_at is None],
        "new_key": new_key, "base_url": settings.BASE_URL.rstrip("/"),
        "flash": request.session.pop("flash", None), "flash_error": request.session.pop("flash_error", None),
    })


@router.get("", response_class=HTMLResponse)
async def keys_page(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    return await _page(request, db, admin)


@router.post("/new", response_class=HTMLResponse)
async def make_key(request: Request, name: str = Form(""), expires: str = Form(""),
                   db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    name = name.strip()[:100]
    if not name:
        request.session["flash_error"] = t(request, "Give the key a name, to know later what it is for.")
        return RedirectResponse(BACK, status_code=303)
    expires_at = None
    if expires:
        try:
            expires_at = datetime.combine(datetime.strptime(expires, "%Y-%m-%d").date(), time(23, 59, 59))
        except ValueError:
            request.session["flash_error"] = t(request, "That isn't a date.")
            return RedirectResponse(BACK, status_code=303)
    key, prefix, key_hash = new_key()
    db.add(ApiKey(user_id=admin.id, name=name, prefix=prefix, key_hash=key_hash, expires_at=expires_at))
    log_activity(db, admin, "api_key_created", name, admin)
    await db.commit()
    # Shown once, on this page (not through the session cookie, which is signed but readable); only its hash is kept
    return await _page(request, db, admin, {"name": name, "key": key})


@router.post("/{key_id}/revoke")
async def revoke_key(request: Request, key_id: int, db: AsyncSession = Depends(get_db),
                     admin: User = Depends(require_admin)):
    api_key = await db.get(ApiKey, key_id)
    if api_key is None:
        raise HTTPException(status_code=404, detail="Key not found")
    if api_key.revoked_at is None:
        api_key.revoked_at = datetime.now()
        log_activity(db, admin, "api_key_revoked", api_key.name, api_key.user_id,
                     api_key.user.display_name if api_key.user_id != admin.id else None)
        await db.commit()
        request.session["flash"] = t(request, "Key {name} revoked: it no longer works.", name=api_key.name)
    return RedirectResponse(BACK, status_code=303)

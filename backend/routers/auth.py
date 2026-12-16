import re
from backend.config import settings
from datetime import date, datetime, timezone
from fastapi import APIRouter, Depends, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func

from backend.database import get_db
from backend.models import (ACCESS_AREAS, OPPORTUNITY_AUDIENCES, OPPORTUNITY_FIELDS, ApiKey, AreaRequest, Project,
                            Sample, Team, User)
from backend.activity import log as log_activity
from backend.auth import hash_password, verify_password, require_login
from backend import access
from backend.sample_ids import INITIALS_RE, normalize_initials
from backend.i18n import t

router = APIRouter()
from backend.templating import templates


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if request.session.get("user_id"):
        return RedirectResponse("/", status_code=302)
    return templates.TemplateResponse("auth/login.html", {
        "request": request,
        "error": None,
        "next": request.query_params.get("next", ""),
    })


@router.post("/login")
async def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    next: str = Form(""),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(User).where(User.username == username))
    user = result.scalar_one_or_none()
    if not user or not verify_password(password, user.hashed_password):
        return templates.TemplateResponse("auth/login.html", {
            "request": request,
            "error": t(request, "Invalid username or password."),
            "next": next,
        }, status_code=401)
    request.session["user_id"] = user.id
    if user.must_change_password:
        return RedirectResponse("/change-password", status_code=303)
    return RedirectResponse(access.safe_next(user, next), status_code=303)


@router.post("/logout")
async def logout(request: Request):
    request.session.pop("user_id", None)
    return RedirectResponse("/login", status_code=303)


@router.get("/change-password", response_class=HTMLResponse)
async def change_password_page(
    request: Request,
    user: User = Depends(require_login),
):
    forced = user.must_change_password
    magic = request.session.get("magic_login", False)
    return templates.TemplateResponse("auth/change_password.html", {
        "request": request,
        "error": None,
        "forced": forced,
        "magic": magic,
    })


@router.post("/change-password")
async def change_password(
    request: Request,
    current_password: str = Form(default=""),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    user: User = Depends(require_login),
    db: AsyncSession = Depends(get_db),
):
    forced = user.must_change_password
    magic = request.session.get("magic_login", False)
    error = None

    if not magic and not verify_password(current_password, user.hashed_password):
        error = t(request, "Current password is incorrect.")
    elif len(new_password) < 8:
        error = t(request, "New password must be at least 8 characters.")
    elif new_password != confirm_password:
        error = t(request, "Passwords do not match.")

    if error:
        return templates.TemplateResponse("auth/change_password.html", {
            "request": request,
            "error": error,
            "forced": forced,
            "magic": magic,
        }, status_code=400)

    result = await db.execute(select(User).where(User.id == user.id))
    db_user = result.scalar_one()
    db_user.hashed_password = hash_password(new_password)
    db_user.must_change_password = False
    await db.commit()
    request.session.pop("magic_login", None)
    needs_profile = not db_user.initials and db_user.has_area("lab")
    return RedirectResponse("/profile" if needs_profile else access.home(db_user), status_code=303)


# ---------------------------------------------------------------------------
# Profile: display name and the initials used in sample IDs
# ---------------------------------------------------------------------------

async def validate_profile(request: Request, db: AsyncSession, user: User, name: str, initials: str,
                           need_initials: bool = True) -> str | None:
    """Return an error message, or None if `name`/`initials` can be saved for `user`. Without
    `need_initials` (someone without Lab records: no sample IDs), initials may be left empty."""
    if not name.strip():
        return t(request, "Please enter your name.")
    if not initials and not need_initials:
        return None
    if not INITIALS_RE.match(initials):
        return t(request, "Initials must be 2 to 4 letters (A–Z).")
    taken = (await db.execute(
        select(User).where(User.initials == initials, User.id != user.id))).scalar_one_or_none()
    if taken:
        return t(request, "The initials {initials} are already used by {name}.", initials=initials, name=taken.display_name)
    centre = (await db.execute(select(Project).where(Project.code == initials))).scalar_one_or_none()
    if centre:
        return t(request, "{initials} is the code of the project {name}; choose other initials.",
                 initials=initials, name=centre.name)
    return None


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


async def validate_email(request: Request, db: AsyncSession, user: User, email: str) -> str | None:
    """Return an error message, or None if `email` (normalised, may be empty) can be `user`'s."""
    if not email:
        return t(request, "An admin needs an email address.") if user.is_admin else None
    if not EMAIL_RE.match(email):
        return t(request, "Invalid email address: {email}", email=email)
    if (await db.execute(select(User).where(User.email == email, User.id != user.id))).scalar_one_or_none():
        return t(request, "Email '{email}' is already registered to another user.", email=email)
    return None


async def has_samples(db: AsyncSession, user: User) -> bool:
    return (await db.execute(select(func.count()).where(Sample.owner_id == user.id))).scalar() > 0


async def _profile(request: Request, db: AsyncSession, user: User, error: str | None = None, **values):
    """The profile page: details, team(s), access (and asking for more), account and settings."""
    now = datetime.now()
    keys = (await db.execute(select(func.count()).select_from(ApiKey).where(
        ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None),
        (ApiKey.expires_at.is_(None)) | (ApiKey.expires_at > now)))).scalar() or 0
    requests = list((await db.execute(select(AreaRequest).where(AreaRequest.user_id == user.id)
                                      .order_by(AreaRequest.created_at.desc()).limit(5))).scalars())
    teams = list((await db.execute(select(Team).where(Team.id.in_([m.team_id for m in user.memberships]))
                  .order_by(Team.name))).scalars())
    asked = request.query_params.get("ask", "")
    return templates.TemplateResponse("auth/profile.html", {
        "request": request,
        "current_user": user,
        "error": error,
        "name": values.get("name", user.name or ""),
        "initials": values.get("initials", user.initials or ""),
        "email": values.get("email", user.email or ""),
        "initials_locked": bool(user.initials) and await has_samples(db, user),
        "first_time": not user.initials and user.has_area("lab"),
        "year": date.today().year,
        "teams": teams,
        "coordinates": {m.team_id for m in user.memberships if m.is_coordinator},
        "missing": [k for k in ACCESS_AREAS if not user.has_area(k)],
        "asked": asked,
        "pending": next((r for r in requests if r.status == "pending"), None),
        "requests": requests,
        "key_count": keys,
        "fields": OPPORTUNITY_FIELDS,
        "audiences": OPPORTUNITY_AUDIENCES,
        "flash": request.session.pop("flash", None),
        "flash_error": request.session.pop("flash_error", None),
    }, status_code=400 if error else 200)


@router.get("/profile", response_class=HTMLResponse)
async def profile_page(
    request: Request,
    user: User = Depends(require_login),
    db: AsyncSession = Depends(get_db),
):
    return await _profile(request, db, user)


@router.post("/profile")
async def save_profile(
    request: Request,
    name: str = Form(""),
    initials: str = Form(""),
    email: str | None = Form(None),
    user: User = Depends(require_login),
    db: AsyncSession = Depends(get_db),
):
    first_time = not user.initials and user.has_area("lab")
    # Initials are part of existing sample IDs, so only admins change them later.
    locked = bool(user.initials) and await has_samples(db, user)
    initials = user.initials if locked else normalize_initials(initials)
    # The first-time form has no e-mail field: the address stays as it is
    email = (user.email or "") if email is None else email.strip().lower()
    error = (await validate_profile(request, db, user, name, initials, need_initials=user.has_area("lab"))
             or await validate_email(request, db, user, email))
    if error:
        return await _profile(request, db, user, error, name=name, initials=initials, email=email)
    user.name = name.strip()
    user.initials = initials or None
    if email != (user.email or ""):
        log_activity(db, user, "user_changed", user.username, user,
                     f"e-mail: {user.email or '—'} → {email or '—'}")
        user.email = email or None
    await db.commit()
    if first_time:
        return RedirectResponse(access.home(user), status_code=303)
    request.session["flash"] = t(request, "Your profile is saved.")
    return RedirectResponse("/profile", status_code=303)


@router.post("/profile/access-request")
async def ask_for_access(
    request: Request,
    user: User = Depends(require_login),
    db: AsyncSession = Depends(get_db),
):
    """Ask for parts of the logbook you can't use yet: admins and your team's coordinators decide."""
    form = await request.form()
    req = await access.ask(db, user, form.getlist("areas"), form.get("message", ""))
    if req is None:
        request.session["flash_error"] = t(request, "Tick what you would like to use.")
    else:
        request.session["flash"] = t(request, "Your request is sent. You'll get an e-mail with the answer.")
        await access.tell_deciders(request, db, req)
    return RedirectResponse("/profile#access", status_code=303)


@router.post("/profile/access-request/{request_id}/withdraw")
async def withdraw_access_request(
    request: Request,
    request_id: int,
    user: User = Depends(require_login),
    db: AsyncSession = Depends(get_db),
):
    await access.withdraw(db, user, request_id)
    request.session["flash"] = t(request, "Request withdrawn.")
    return RedirectResponse("/profile#access", status_code=303)

@router.get("/magic", response_class=HTMLResponse)
async def magic_login(
    request: Request,
    token: str,
    db: AsyncSession = Depends(get_db),
):
    """One-time login link sent in welcome / password-reset emails."""
    result = await db.execute(select(User).where(User.login_token == token))
    user = result.scalar_one_or_none()

    if not user or not user.login_token_expires:
        return templates.TemplateResponse("auth/magic_expired.html", {"request": request}, status_code=400)

    if datetime.utcnow() > user.login_token_expires:
        return templates.TemplateResponse("auth/magic_expired.html", {"request": request}, status_code=400)

    # Valid — log the user in and clear the token
    user.login_token = None
    user.login_token_expires = None
    await db.commit()

    request.session["user_id"] = user.id
    request.session["magic_login"] = True
    return RedirectResponse("/change-password", status_code=303)


# ---------------------------------------------------------------------------
# Forgot-password flow
# ---------------------------------------------------------------------------

@router.get("/forgot-password", response_class=HTMLResponse)
async def forgot_password_page(request: Request):
    return templates.TemplateResponse("auth/forgot_password.html", {
        "request": request,
        "sent": False,
        "error": None,
    })


@router.post("/forgot-password", response_class=HTMLResponse)
async def forgot_password(
    request: Request,
    email: str = Form(...),
    db: AsyncSession = Depends(get_db),
):
    from datetime import timedelta
    from backend.email_utils import send_password_reset_email
    from backend.accounts import _generate_login_token

    # Always show the "check your email" page — don't reveal whether the
    # address exists in the system.
    result = await db.execute(
        select(User).where(User.email == email.strip().lower())
    )
    user = result.scalar_one_or_none()

    if user:
        token = _generate_login_token(user)
        await db.commit()
        magic_link = f"{settings.BASE_URL}/magic?token={token}"
        try:
            await send_password_reset_email(to=user.email, username=user.username, magic_link=magic_link)
        except Exception:
            pass  # silently swallow — we don't reveal send failures

    return templates.TemplateResponse("auth/forgot_password.html", {
        "request": request,
        "sent": True,
        "error": None,
    })

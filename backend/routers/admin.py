"""Admin routes for managing users and configurations (step/analysis types)."""
import json
from datetime import date
from fastapi import APIRouter, Depends, HTTPException, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func

from backend.database import get_db
from backend.models import ProcessStepType, AnalysisType, ProcessStep, Analysis, User, Team
from backend.params import validate_schema, with_equipment
from backend.choices import DEFAULT_LOCATION, LOCATION_LIST, option_lists
from backend import access, accounts
from backend.activity import log as log_activity
from backend.auth import require_login
from backend.email_utils import send_admin_message
from backend.config import settings
from backend.i18n import t
from backend.export import samples_csv
from backend.routers.auth import validate_profile
from backend.sample_ids import normalize_initials
from backend.lineage import Family, load_samples_full

router = APIRouter(prefix="/admin", tags=["admin"])
from backend.templating import templates
# One field per line, unicode units (°C, µm) kept readable
templates.env.filters["schema_json"] = lambda schema: "[\n" + ",\n".join(
    "  " + json.dumps(f, ensure_ascii=False) for f in schema or []) + "\n]"


async def require_admin(user: User = Depends(require_login)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


# ── Main admin page ──────────────────────────────────────────────────────────

TYPES = "/admin/types"   # the Step & analysis types tab of Configurations


@router.get("/", response_class=HTMLResponse)
async def admin_index(request: Request, db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require_admin)):
    """Configurations → Users & teams (the other tabs: types, equipment, API keys; admin/_tabs.html)."""
    return templates.TemplateResponse("admin/index.html", {
        "request": request,
        "users": (await db.execute(select(User).order_by(User.username))).scalars().all(),
        "teams": (await db.execute(select(Team).order_by(Team.name))).scalars().all(),
        "current_user": admin,
        "flash": request.session.pop("flash", None),
        "flash_error": request.session.pop("flash_error", None),
        "email_configured": bool(settings.SMTP_PASSWORD),
    })


@router.get("/types", response_class=HTMLResponse)
async def admin_types(request: Request, db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require_admin)):
    """Configurations → Step & analysis types: their names, places and parameter schemas."""
    step_usage = dict((await db.execute(
        select(ProcessStep.step_type_id, func.count()).group_by(ProcessStep.step_type_id))).all())
    analysis_usage = dict((await db.execute(
        select(Analysis.analysis_type_id, func.count()).group_by(Analysis.analysis_type_id))).all())
    return templates.TemplateResponse("admin/types.html", {
        "request": request,
        "step_types": (await db.execute(select(ProcessStepType).order_by(ProcessStepType.name))).scalars().all(),
        "analysis_types": (await db.execute(select(AnalysisType).order_by(AnalysisType.name))).scalars().all(),
        "step_usage": step_usage,
        "analysis_usage": analysis_usage,
        "current_user": admin,
        "flash": request.session.pop("flash", None),
        "flash_error": request.session.pop("flash_error", None),
        "places": (await option_lists(db)).get(LOCATION_LIST, []),
        "default_location": DEFAULT_LOCATION,
    })


async def full_export(db: AsyncSession):
    """Every sample with its whole timeline, as CSV (also the API's /export/full.csv)."""
    samples = await load_samples_full(db)
    return await samples_csv(db, samples, Family(samples), f"logbook_full_{date.today():%Y%m%d}.csv")


@router.get("/export.csv")
async def export_database(db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    return await full_export(db)


# ── User management ──────────────────────────────────────────────────────────

@router.post("/users/new")
async def create_user(
    request: Request,
    username: str = Form(...),
    name: str = Form(""),
    email: str = Form(""),
    initials: str = Form(""),
    is_admin: str = Form(""),
    team_id: str = Form(""),
    areas: list[str] | None = Form(None),
    areas_shown: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """A new account, straight into the team chosen (if any), with the areas ticked (backend/access.py).
    Without an email, one nobody logs in to, for someone who has left (see accounts.py)."""
    team = await db.get(Team, int(team_id)) if team_id.isdigit() else None
    if team_id.isdigit() and team is None:
        raise HTTPException(status_code=404, detail="Team not found")
    await accounts.create_account(request, db, username, name, email, is_admin=(is_admin == "on"), team=team,
                                  actor=admin, initials=initials,
                                  areas=(areas or []) if areas_shown else areas)
    return RedirectResponse("/admin/", status_code=303)


async def message_recipients(db: AsyncSession, to: str) -> list[User]:
    """Who "all", "team:<id>" or a user's id is, those with an email address only."""
    if to == "all":
        recipients = (await db.execute(select(User).where(User.email.is_not(None)).order_by(User.username))).scalars().all()
    elif to.startswith("team:") and to[5:].isdigit():
        team = await db.get(Team, int(to[5:]))
        if not team:
            raise HTTPException(status_code=404, detail="Team not found")
        recipients = sorted((m.user for m in team.members), key=lambda u: u.username)
    elif to.isdigit():
        target = await db.get(User, int(to))
        if not target:
            raise HTTPException(status_code=404, detail="User not found")
        recipients = [target]
    else:
        raise HTTPException(status_code=400, detail="Unknown recipient")
    return [u for u in recipients if u.email]


async def send_messages(recipients: list[User], subject: str, body: str) -> list[str]:
    """Send each their own copy; those it failed for, as "username (why)"."""
    failed = []
    for user in recipients:
        try:
            await send_admin_message(user.email, subject, body)
        except Exception as exc:
            failed.append(f"{user.username} ({exc})")
    return failed


@router.post("/message")
async def send_message(
    request: Request,
    to: str = Form(...),
    subject: str = Form(...),
    body: str = Form(...),
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Email everyone ("all"), a team ("team:<id>") or one user (their id). Each
    person gets their own copy, so recipients don't see each other's addresses."""
    subject, body = subject.strip(), body.strip()
    if not subject or not body:
        request.session["flash_error"] = t(request, "A message needs a subject and some text.")
        return RedirectResponse("/admin/", status_code=303)
    if not settings.SMTP_PASSWORD:
        request.session["flash_error"] = t(request, "Email is not configured, so the message was not sent.")
        return RedirectResponse("/admin/", status_code=303)

    recipients = await message_recipients(db, to)
    if not recipients:
        request.session["flash_error"] = t(request, "No recipient has an email address.")
        return RedirectResponse("/admin/", status_code=303)

    failed = await send_messages(recipients, subject, body)
    sent = len(recipients) - len(failed)
    if sent:
        request.session["flash"] = t(request, "Message sent to {count} user(s).", count=sent)
    if failed:
        request.session["flash_error"] = t(request, "Could not send to: {users}", users=", ".join(failed))
    return RedirectResponse("/admin/", status_code=303)


async def save_profile(request: Request, db: AsyncSession, target: User, name: str, initials: str) -> str | None:
    """Give `target` this name and (normalised) initials; the error, if they can't be saved."""
    error = await validate_profile(request, db, target, name, initials, need_initials=target.has_area("lab"))
    if error:
        return error
    target.name = name.strip()
    target.initials = initials or None
    await db.commit()
    return None


@router.post("/users/{user_id}/profile")
async def update_user_profile(
    request: Request,
    user_id: int,
    name: str = Form(""),
    initials: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Admins can fix anyone's name or initials. Changing initials doesn't
    rename existing sample IDs; only new samples use the new initials."""
    target = await db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    initials = normalize_initials(initials)
    error = await save_profile(request, db, target, name, initials)
    if error:
        request.session["flash_error"] = f"{target.username}: {error}"
        return RedirectResponse("/admin/", status_code=303)
    request.session["flash"] = t(request, "Updated {username}: {name} ({initials}).", username=target.username, name=target.name, initials=initials)
    return RedirectResponse("/admin/", status_code=303)


@router.post("/users/{user_id}/access")
async def set_user_access(
    request: Request,
    user_id: int,
    areas: list[str] = Form([]),
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """The parts of the logbook someone may use (backend/access.py); admins have them all anyway."""
    target = await db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if access.set_areas(db, admin, target, areas):
        await db.commit()
        request.session["flash"] = t(request, "Access of {username} saved.", username=target.username)
    return RedirectResponse("/admin/", status_code=303)


@router.post("/users/{user_id}/toggle-admin")
async def toggle_admin(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="Cannot change your own admin status.")
    result = await db.execute(select(User).where(User.id == user_id))
    target = result.scalar_one_or_none()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    await set_admin(db, admin, target, not target.is_admin)
    return RedirectResponse("/admin/", status_code=303)


async def set_admin(db: AsyncSession, admin: User, target: User, value: bool, note: str | None = None) -> None:
    """Make `target` an admin or not (logged when it changes; `note` added to the detail); never oneself."""
    if target.id == admin.id:
        raise HTTPException(status_code=400, detail="Cannot change your own admin status.")
    if target.is_admin != value:
        target.is_admin = value
        detail = "granted" if value else "removed"
        log_activity(db, admin, "admin_set", target.username, target, f"{detail} · {note}" if note else detail)
    await db.commit()


@router.post("/users/{user_id}/reset-password")
async def reset_user_password(
    request: Request,
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    target = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    await accounts.reset_password(request, db, target, actor=admin)
    return RedirectResponse("/admin/", status_code=303)


@router.post("/users/{user_id}/delete")
async def delete_user(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="Cannot delete your own account.")
    result = await db.execute(select(User).where(User.id == user_id))
    target = result.scalar_one_or_none()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    await delete_account(db, admin, target)
    return RedirectResponse("/admin/", status_code=303)


async def delete_account(db: AsyncSession, admin: User, target: User, note: str | None = None) -> None:
    """Delete the account; its samples stay, without an owner (owner_id is set to NULL)."""
    if target.id == admin.id:
        raise HTTPException(status_code=400, detail="Cannot delete your own account.")
    log_activity(db, admin, "user_deleted", target.username, detail=note)
    await db.delete(target)
    await db.commit()


# ── Step & analysis types ─────────────────────────────────────────────────────
# Editing a type's schema only changes the form hints for future edits; the
# parameters already stored on steps/analyses are never touched.

TYPE_MODELS = {"step-types": ProcessStepType, "analysis-types": AnalysisType}
TYPE_USAGE = {"step-types": ProcessStep.step_type_id, "analysis-types": Analysis.analysis_type_id}


def _parse_schema(request: Request, text: str) -> list[dict]:
    """Validate a parameter schema: a JSON list of objects with unique, non-empty keys."""
    try:
        schema = json.loads(text or "[]")
    except json.JSONDecodeError as exc:
        raise ValueError(t(request, "Parameter schema is not valid JSON: {error}", error=exc))
    error = validate_schema(schema)   # field types: see backend/params.py
    if error:
        raise ValueError(error)
    return schema


def _type_model(kind: str):
    if kind not in TYPE_MODELS:
        raise HTTPException(status_code=404, detail="Unknown type kind")
    return TYPE_MODELS[kind]


async def _name_taken(db: AsyncSession, model, name: str, exclude_id: int | None = None) -> bool:
    q = select(model).where(func.lower(model.name) == name.lower())
    if exclude_id is not None:
        q = q.where(model.id != exclude_id)
    return (await db.execute(q)).scalar_one_or_none() is not None


async def save_type(request: Request, db: AsyncSession, kind: str, obj, name: str, description: str,
                    schema_text: str, default_location: str):
    """Add a type (`obj` None) or change one from the form's fields: (the type, None), or (None, why not)."""
    model = _type_model(kind)
    name = name.strip()
    try:
        schema = _parse_schema(request, schema_text)
    except ValueError as exc:
        return None, f"{obj.name}: {exc}" if obj else str(exc)
    if await _name_taken(db, model, name, exclude_id=obj.id if obj else None):
        return None, t(request, "A type named '{name}' already exists.", name=name)
    if obj is None:
        # New techniques get the standard Equipment dropdown (it can be removed by editing the schema)
        obj = model(parameter_schema=with_equipment(schema, name))
        db.add(obj)
    else:
        obj.parameter_schema = schema
    obj.name = name
    obj.description = description.strip() or None
    obj.default_location = default_location.strip() or None
    await db.commit()
    return obj, None


async def get_type(db: AsyncSession, kind: str, type_id: int):
    model = _type_model(kind)
    obj = (await db.execute(select(model).where(model.id == type_id))).scalar_one_or_none()
    if not obj:
        raise HTTPException(status_code=404, detail="Type not found")
    return obj


async def type_usage(db: AsyncSession, kind: str, type_id: int) -> int:
    """How many steps or analyses are of this type."""
    return (await db.execute(select(func.count()).where(TYPE_USAGE[kind] == type_id))).scalar()


async def delete_type_if_unused(request: Request, db: AsyncSession, kind: str, obj) -> str | None:
    """Delete the type, unless entries use it: then why not."""
    used = await type_usage(db, kind, obj.id)
    if used:
        return (t(request, "Cannot delete '{name}': it is used by 1 entry.", name=obj.name) if used == 1 else
                t(request, "Cannot delete '{name}': it is used by {count} entries.", name=obj.name, count=used))
    await db.delete(obj)
    await db.commit()
    return None


@router.post("/{kind}/new")
async def create_type(
    request: Request,
    kind: str,
    name: str = Form(...),
    description: str = Form(""),
    parameter_schema_json: str = Form("[]"),
    default_location: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    obj, error = await save_type(request, db, kind, None, name, description, parameter_schema_json, default_location)
    if error:
        request.session["flash_error"] = error
    else:
        request.session["flash"] = t(request, "Type '{name}' added.", name=obj.name)
    return RedirectResponse(TYPES, status_code=303)


@router.post("/{kind}/{type_id}/edit")
async def update_type(
    request: Request,
    kind: str,
    type_id: int,
    name: str = Form(...),
    description: str = Form(""),
    parameter_schema_json: str = Form("[]"),
    default_location: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    obj = await get_type(db, kind, type_id)
    obj, error = await save_type(request, db, kind, obj, name, description, parameter_schema_json, default_location)
    if error:
        request.session["flash_error"] = error
    else:
        request.session["flash"] = t(request, "Type '{name}' updated. Existing entries keep their stored values.",
                                     name=obj.name)
    return RedirectResponse(TYPES, status_code=303)


@router.post("/{kind}/{type_id}/delete")
async def delete_type(
    request: Request,
    kind: str,
    type_id: int,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    obj = await get_type(db, kind, type_id)
    error = await delete_type_if_unused(request, db, kind, obj)
    if error:
        request.session["flash_error"] = error
    else:
        request.session["flash"] = t(request, "Type '{name}' deleted.", name=obj.name)
    return RedirectResponse(TYPES, status_code=303)

"""The API (see backend/routers/api.py for the rules every route follows): people.

Accounts (create, profile, admin rights, password reset, delete, the admins'
e-mail to everyone or a team), teams and their members, step and analysis types,
opportunities (delete, restore, check now), their sources and who reviews them,
and the CSV exports. Each does what the admin pages do, through the same
functions (routers/admin.py, teams.py, opportunities.py, search.py, accounts.py).
"""
import json
import re
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.datastructures import MultiDict

from backend import access, accounts
from backend import opportunities as opps
from backend.activity import log as log_activity
from backend.api_keys import forbid, require_api_key, scope, via_api
from backend.config import settings
from backend.database import get_db
from backend.inbox import forward_to
from backend.models import ACCESS_AREAS, OpportunitySource, Sample, Team, TeamMember, User
from backend.routers import admin as admin_routes
from backend.routers import opportunities as opportunity_routes
from backend.routers import teams as team_routes
from backend.routers.api import _find_team, _find_user, _opportunity, _opportunity_source, _person, _team
from backend.routers.search import search_csv
from backend.sample_ids import normalize_initials
from backend.sample_import import team_prefix

router = APIRouter(prefix="/api/v1", tags=["api"], dependencies=[Depends(require_api_key)])


def _english() -> SimpleNamespace:
    """Stands in for the page's request where the shared code (accounts.py) puts its messages through
    t(request, …) or into the session's flash: English (the API's language), and a session of its own,
    whose flash_error says why an account couldn't be made."""
    return SimpleNamespace(session={"lang": "en"}, headers={})


def _yes(value: str | None) -> bool | None:
    """A form's true/false (also 1/0, on/off, yes/no); None when not sent."""
    if value is None:
        return None
    value = value.strip().lower()
    if value in ("true", "1", "on", "yes"):
        return True
    if value in ("false", "0", "off", "no", ""):
        return False
    raise HTTPException(status_code=400, detail=f"Not true or false: {value}")


def _status(error: str) -> int:
    """409 for a name, initials or address someone else has, else 400."""
    return 409 if "already" in error else 400


# ── Accounts ─────────────────────────────────────────────────────────────────

async def _account(db: AsyncSession, user_id: int) -> dict:
    u = (await db.execute(select(User).where(User.id == user_id).execution_options(populate_existing=True)
                          .options(selectinload(User.memberships).selectinload(TeamMember.team)))).scalar_one()
    return _person(u) | {"initials": u.initials, "email": u.email, "is_admin": u.is_admin,
                         "must_change_password": u.must_change_password,
                         "reviews_opportunities": u.reviews_opportunities, "forwards_mail": u.forwards_mail,
                         "areas": u.areas,
                         "teams": [_team(m.team) | {"coordinator": m.is_coordinator} for m in u.memberships]}


@router.get("/users/{user}", dependencies=[Depends(scope("admin", "read"))])
async def get_user(user: str, db: AsyncSession = Depends(get_db)):
    """One account, by id or username."""
    return await _account(db, (await _find_user(db, user)).id)


@router.post("/users", dependencies=[Depends(scope("admin", "write"))])
async def create_user(request: Request, username: str = Form(""), name: str = Form(""), email: str = Form(""),
                      initials: str = Form(""), is_admin: str = Form("false"), team: str = Form(""),
                      areas: str | None = Form(None),
                      db: AsyncSession = Depends(get_db), admin: User = Depends(require_api_key)):
    """A new account, as Configurations → Users & teams makes it: a temporary password emailed with a
    login link, or (email not configured) returned here as `temporary_password`. Without `email`, an
    account nobody logs in to, for someone who has left: it needs `name` and `initials`. `team`: an id
    or a name, joined at once. `areas`: what they may use, comma-separated keys of lab, calendar,
    opportunities (default: all; without lab no initials are needed)."""
    joins = await _find_team(db, team) if team.strip() else None
    en = _english()
    user, password = await accounts.create_account(en, db, username, name, email, is_admin=bool(_yes(is_admin)),
                                                   team=joins, actor=admin, initials=initials, note=via_api(request),
                                                   areas=_areas(areas) if areas is not None else None)
    if user is None:
        error = en.session.get("flash_error") or "The account could not be made."
        raise HTTPException(status_code=_status(error), detail=error)
    return {"user": await _account(db, user.id), "temporary_password": password,
            "email_sent": bool(user.email) and password is None,
            "message": en.session.get("flash"), "warning": en.session.get("flash_error")}


@router.post("/users/{user}/profile", dependencies=[Depends(scope("admin", "write"))])
async def edit_user(request: Request, user: str, name: str | None = Form(None), initials: str | None = Form(None),
                    email: str | None = Form(None), db: AsyncSession = Depends(get_db),
                    admin: User = Depends(require_api_key)):
    """Change someone's `name`, `initials` (checked as on the page; existing sample IDs keep the old
    ones) or `email` (empty: none; not an admin's, nor someone else's). Only what is sent changes."""
    target = await _find_user(db, user)
    before = {"name": target.name, "initials": target.initials, "email": target.email}
    if email is not None:
        email = email.strip().lower() or None
        if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            raise HTTPException(status_code=400, detail=f"Invalid email address: {email}")
        if email and (await db.execute(select(User.id).where(User.email == email, User.id != target.id))).first():
            raise HTTPException(status_code=409, detail=f"Email '{email}' is already registered to another user.")
        if not email and target.is_admin:
            raise HTTPException(status_code=400, detail="An admin needs an email address.")
    if name is not None or initials is not None:
        error = await admin_routes.save_profile(
            _english(), db, target, (target.name or "") if name is None else name,
            normalize_initials((target.initials or "") if initials is None else initials))
        if error:
            raise HTTPException(status_code=_status(error), detail=error)
    if email is not None:
        target.email = email
    changes = [f"{k}: {before[k] or '—'} → {getattr(target, k) or '—'}" for k in before if before[k] != getattr(target, k)]
    if changes:
        log_activity(db, admin, "user_changed", target.username, target, via_api(request, "; ".join(changes)))
    await db.commit()
    return await _account(db, target.id)


def _areas(text: str) -> list[str]:
    keys = [k.strip() for k in text.split(",") if k.strip()]
    if unknown := [k for k in keys if k not in ACCESS_AREAS]:
        raise HTTPException(status_code=400, detail=f"Unknown area(s): {', '.join(unknown)}; "
                                                    f"use {', '.join(ACCESS_AREAS)}.")
    return keys


@router.post("/users/{user}/access", dependencies=[Depends(scope("admin", "write"))])
async def set_user_access(request: Request, user: str, areas: str = Form(""), db: AsyncSession = Depends(get_db),
                          admin: User = Depends(require_api_key)):
    """The parts of the logbook someone may use: `areas`, comma-separated keys of lab (samples, studies,
    catalogue, procedures, files), calendar, opportunities; empty: none. Admins have them all anyway."""
    target = await _find_user(db, user)
    if access.set_areas(db, admin, target, _areas(areas), note=via_api(request)):
        await db.commit()
    return await _account(db, target.id)


@router.post("/users/{user}/admin", dependencies=[Depends(scope("admin", "write"))])
async def set_admin(request: Request, user: str, admin: str = Form(...), db: AsyncSession = Depends(get_db),
                    actor: User = Depends(require_api_key)):
    """Make someone an admin (`admin=true`) or not; not oneself."""
    target = await _find_user(db, user)
    await admin_routes.set_admin(db, actor, target, bool(_yes(admin)), note=via_api(request))
    return await _account(db, target.id)


@router.post("/users/{user}/reset-password", dependencies=[Depends(scope("admin", "write"))])
async def reset_password(request: Request, user: str, db: AsyncSession = Depends(get_db),
                         admin: User = Depends(require_api_key)):
    """A new temporary password, emailed with a login link, or (email not configured, or no address)
    returned as `temporary_password`."""
    target = await _find_user(db, user)
    en = _english()
    password = await accounts.reset_password(en, db, target, actor=admin, note=via_api(request))
    return {"ok": True, "user": target.username, "temporary_password": password, "email_sent": password is None,
            "message": en.session.get("flash"), "warning": en.session.get("flash_error")}


@router.post("/users/{user}/delete", dependencies=[Depends(scope("admin", "write", delete=True))])
async def delete_user(request: Request, user: str, confirm: str = Form(""), db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require_api_key)):
    """Delete an account, as the page does: their samples stay, without an owner (hand them to
    someone with /samples/{id}/owner first if they should have one). `confirm` must be the username."""
    target = await _find_user(db, user)
    if confirm != target.username:
        raise HTTPException(status_code=400, detail=f"Send confirm={target.username} to delete {target.username}.")
    owned = (await db.execute(select(func.count()).where(Sample.owner_id == target.id))).scalar()
    await admin_routes.delete_account(db, admin, target, note=via_api(request))
    return {"ok": True, "deleted": confirm, "samples_left_without_owner": owned}


@router.post("/messages", dependencies=[Depends(scope("admin", "write"))])
async def send_message(to: str = Form(...), subject: str = Form(""), body: str = Form(""),
                       db: AsyncSession = Depends(get_db)):
    """The admins' e-mail: `to` is "all", "team:<id or name>" or one user (id or username). Each
    person gets their own copy; those without an address are left out."""
    subject, body = subject.strip(), body.strip()
    if not subject or not body:
        raise HTTPException(status_code=400, detail="A message needs a subject and some text.")
    if not settings.SMTP_PASSWORD:
        raise HTTPException(status_code=400, detail="Email is not configured, so the message was not sent.")
    to = to.strip()
    if to.lower() == "all":
        to = "all"
    elif to.lower().startswith("team:"):
        to = f"team:{(await _find_team(db, to[5:])).id}"
    else:
        to = str((await _find_user(db, to)).id)
    recipients = await admin_routes.message_recipients(db, to)
    if not recipients:
        raise HTTPException(status_code=400, detail="No recipient has an email address.")
    failed = await admin_routes.send_messages(recipients, subject, body)
    return {"ok": not failed, "sent": len(recipients) - len(failed), "failed": failed}


# ── Teams ────────────────────────────────────────────────────────────────────

async def _team_record(db: AsyncSession, team_id: int) -> dict:
    t = (await db.execute(select(Team).where(Team.id == team_id).execution_options(populate_existing=True)
                          .options(selectinload(Team.members).selectinload(TeamMember.user)))).scalar_one()
    return _team(t) | {"id_prefix": team_prefix(t),
                       "members": [_person(m.user) | {"coordinator": m.is_coordinator} for m in t.members]}


@router.post("/teams", dependencies=[Depends(scope("admin", "write"))])
async def create_team(request: Request, name: str = Form(""), db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require_api_key)):
    """A new team, by its `name`."""
    team, error = await team_routes.new_team(_english(), db, admin, name, note=via_api(request))
    if error:
        raise HTTPException(status_code=_status(error), detail=error)
    return await _team_record(db, team.id)


@router.post("/teams/{team}/rename", dependencies=[Depends(scope("admin", "write"))])
async def rename_team(request: Request, team: str, name: str = Form(""), db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require_api_key)):
    """A new `name` for the team."""
    found = await _find_team(db, team)
    error = await team_routes.rename(_english(), db, admin, found, name, note=via_api(request))
    if error:
        raise HTTPException(status_code=_status(error), detail=error)
    return await _team_record(db, found.id)


@router.post("/teams/{team}/delete", dependencies=[Depends(scope("admin", "write", delete=True))])
async def delete_team(request: Request, team: str, db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require_api_key)):
    """Members stay users; samples shown to "team" are then seen by their owners' other teams, if any."""
    found = await _find_team(db, team)
    name = found.name
    await team_routes.remove_team(db, admin, found, note=via_api(request))
    return {"ok": True, "deleted": name}


@router.post("/teams/{team}/members", dependencies=[Depends(scope("admin", "write"))])
async def add_member(request: Request, team: str, user: str = Form(...), coordinator: str | None = Form(None),
                     db: AsyncSession = Depends(get_db), admin: User = Depends(require_api_key)):
    """Put someone in the team (`coordinator=true` to appoint them too). For a member already in it,
    `coordinator` appoints or removes them as coordinator; not sent, nothing changes."""
    found, person = await _find_team(db, team), await _find_user(db, user)
    await team_routes.set_member(db, admin, found, person, _yes(coordinator), note=via_api(request))
    return await _team_record(db, found.id)


@router.post("/teams/{team}/members/{user}/coordinator", dependencies=[Depends(scope("admin", "write"))])
async def set_coordinator(request: Request, team: str, user: str, coordinator: str = Form(...),
                          db: AsyncSession = Depends(get_db), admin: User = Depends(require_api_key)):
    """Appoint a member coordinator (`coordinator=true`) or remove them as one."""
    found, person = await _find_team(db, team), await _find_user(db, user)
    member = await team_routes._member(db, found.id, person.id)
    await team_routes.set_coordinator(db, admin, found, member, bool(_yes(coordinator)), note=via_api(request))
    return await _team_record(db, found.id)


@router.post("/teams/{team}/members/{user}/delete", dependencies=[Depends(scope("admin", "write", delete=True))])
async def remove_member(request: Request, team: str, user: str, db: AsyncSession = Depends(get_db),
                        admin: User = Depends(require_api_key)):
    """Take someone out of the team (their account and samples stay)."""
    found, person = await _find_team(db, team), await _find_user(db, user)
    member = await team_routes._member(db, found.id, person.id)
    await team_routes.drop_member(db, admin, found, member, note=via_api(request))
    return await _team_record(db, found.id)


# ── Step and analysis types ──────────────────────────────────────────────────

KINDS = {"step": "step-types", "analysis": "analysis-types"}   # the API's kind → the page's


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise HTTPException(status_code=404, detail="The kind is step or analysis")
    return KINDS[kind]


def _type(obj, used: int) -> dict:
    return {"id": obj.id, "name": obj.name, "description": obj.description, "default_location": obj.default_location,
            "parameter_schema": obj.parameter_schema or [], "used_by": used}


@router.get("/types", dependencies=[Depends(scope("catalogue"))])
async def list_types(db: AsyncSession = Depends(get_db)):
    """Step and analysis types with their parameter schemas (the fields' types: backend/params.py)
    and how many entries use each."""
    found = {}
    for kind, web_kind in KINDS.items():
        model, column = admin_routes.TYPE_MODELS[web_kind], admin_routes.TYPE_USAGE[web_kind]
        used = dict((await db.execute(select(column, func.count()).group_by(column))).all())
        found[f"{kind}_types"] = [_type(x, used.get(x.id, 0)) for x in
                                  (await db.execute(select(model).order_by(model.name))).scalars()]
    return found


@router.post("/types/{kind}", dependencies=[Depends(scope("admin", "write"))])
async def create_type(kind: str, name: str = Form(""), description: str = Form(""), parameter_schema: str = Form("[]"),
                      default_location: str = Form(""), db: AsyncSession = Depends(get_db)):
    """A new step or analysis type: `parameter_schema` is a JSON list of fields, checked as on the page;
    the standard Equipment dropdown is added, as on the page."""
    web_kind = _kind(kind)
    if not name.strip():
        raise HTTPException(status_code=400, detail="A type needs a name.")
    obj, error = await admin_routes.save_type(_english(), db, web_kind, None, name, description, parameter_schema,
                                              default_location)
    if error:
        raise HTTPException(status_code=_status(error), detail=error)
    return _type(obj, 0)


@router.post("/types/{kind}/{type_id}", dependencies=[Depends(scope("admin", "write"))])
async def edit_type(request: Request, kind: str, type_id: int, name: str | None = Form(None),
                    description: str | None = Form(None), parameter_schema: str | None = Form(None),
                    default_location: str | None = Form(None), db: AsyncSession = Depends(get_db),
                    admin: User = Depends(require_api_key)):
    """Change a type: only what is sent changes. Entries already made keep the values they have."""
    web_kind = _kind(kind)
    obj = await admin_routes.get_type(db, web_kind, type_id)
    old_name = obj.name
    if name is not None and not name.strip():
        raise HTTPException(status_code=400, detail="A type needs a name.")
    obj, error = await admin_routes.save_type(
        _english(), db, web_kind, obj, obj.name if name is None else name,
        (obj.description or "") if description is None else description,
        json.dumps(obj.parameter_schema or []) if parameter_schema is None else parameter_schema,
        (obj.default_location or "") if default_location is None else default_location)
    if error:
        raise HTTPException(status_code=_status(error), detail=error)
    if obj.name != old_name:
        log_activity(db, admin, "type_renamed", obj.name, detail=via_api(request, f"{old_name} → {obj.name}"))
        await db.commit()
    return _type(obj, await admin_routes.type_usage(db, web_kind, obj.id))


@router.post("/types/{kind}/{type_id}/delete", dependencies=[Depends(scope("admin", "write", delete=True))])
async def delete_type(request: Request, kind: str, type_id: int, db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require_api_key)):
    """Delete a type no entry uses (409 otherwise)."""
    web_kind = _kind(kind)
    obj = await admin_routes.get_type(db, web_kind, type_id)
    name = obj.name
    error = await admin_routes.delete_type_if_unused(_english(), db, web_kind, obj)
    if error:
        raise HTTPException(status_code=409, detail=error)
    log_activity(db, admin, "type_deleted", name, detail=via_api(request, f"{kind} type"))
    await db.commit()
    return {"ok": True, "deleted": name}


# ── Opportunities ────────────────────────────────────────────────────────────

@router.post("/opportunities/{opportunity_id}/delete", dependencies=[Depends(scope("opportunities", "write", delete=True))])
async def delete_opportunity(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                             admin: User = Depends(require_api_key)):
    """Delete one; one a source or the mailbox found is kept as dismissed instead (`deleted` false),
    so it isn't found again. Reviewers, or whoever added it while it waits for review."""
    o = await opportunity_routes._get(db, opportunity_id)
    if not opportunity_routes.can_edit(admin, o):
        forbid("Only a reviewer, or whoever added it, can delete it.")
    title = o.title
    deleted = await opportunity_routes.remove(db, o)
    log_activity(db, admin, "opportunity_deleted", title[:200],
                 detail=via_api(request, None if deleted else "kept as dismissed"))
    await db.commit()
    return {"ok": True, "deleted": deleted, "title": title}


@router.post("/opportunities/{opportunity_id}/restore", dependencies=[Depends(scope("opportunities", "write"))])
async def restore_opportunity(opportunity_id: int, db: AsyncSession = Depends(get_db),
                              user: User = Depends(require_api_key)):
    """Back to the review queue (a dismissed one), or off the page (a published one). Reviewers only."""
    if not user.can_review_opportunities:
        forbid("Only the opportunity reviewers can do this.")
    o = await opportunity_routes._get(db, opportunity_id)
    o.status = "pending"
    await db.commit()
    return _opportunity(o)


@router.post("/opportunity-sources/all/check", dependencies=[Depends(scope("opportunities", "write"))])
async def check_everything(db: AsyncSession = Depends(get_db), user: User = Depends(require_api_key)):
    """Read the mailbox and every active source now, as "Check now" does (reviewers only)."""
    if not user.can_review_opportunities:
        forbid("Only the opportunity reviewers can do this.")
    mail, added = await opportunity_routes.check_everything(db)
    return {"added": added, "newsletters": mail["newsletters"], "forwarded": mail["forwarded"],
            "mail_error": mail["error"]}


@router.post("/opportunity-sources/{source_id}/check", dependencies=[Depends(scope("admin", "write"))])
async def check_source(source_id: int, db: AsyncSession = Depends(get_db)):
    """Read one source now (even one turned off): `added` new ones wait for review."""
    source = await opportunity_routes._source(db, source_id)
    added = await opps.check_source(db, source)
    return {"added": added, "error": source.last_error, "source": _opportunity_source(source)}


def _source_form(form, source: OpportunitySource | None) -> MultiDict:
    """The source's fields as the page's form sends them: what is sent, over what it has."""
    values = {"name": source.name, "url": source.url, "kind": source.kind, "keywords": source.keywords or "",
              "active": "1" if source.active else "0"} if source else {"active": "1"}
    values |= {k: str(form[k]) for k in ("name", "url", "kind", "keywords") if k in form}
    if "active" in form:
        values["active"] = "1" if _yes(str(form["active"])) else "0"
    return MultiDict(values)


@router.post("/opportunity-sources", dependencies=[Depends(scope("admin", "write"))])
async def add_source(request: Request, db: AsyncSession = Depends(get_db)):
    """A new source: `name`, `url`, `kind`,
    `keywords` (comma-separated: only entries with one are kept), `active` (default true)."""
    source = OpportunitySource()
    error = opportunity_routes._read_source(_source_form(await request.form(), None), _english(), source)
    if error:
        raise HTTPException(status_code=400, detail=error)
    db.add(source)
    await db.commit()
    return _opportunity_source(source)


@router.post("/opportunity-sources/{source_id}/edit", dependencies=[Depends(scope("admin", "write"))])
async def edit_source(request: Request, source_id: int, db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require_api_key)):
    """Change a source's `name`, `url`, `kind`, `keywords` or `active`: only what is sent changes."""
    source = await opportunity_routes._source(db, source_id)
    was_active = source.active
    error = opportunity_routes._read_source(_source_form(await request.form(), source), _english(), source)
    if error:
        await db.rollback()
        raise HTTPException(status_code=400, detail=error)
    if source.active != was_active:
        log_activity(db, admin, "opportunity_source_on" if source.active else "opportunity_source_off",
                     source.name[:200], detail=via_api(request))
    await db.commit()
    return _opportunity_source(source)


@router.post("/opportunity-sources/{source_id}/delete", dependencies=[Depends(scope("admin", "write", delete=True))])
async def delete_source(request: Request, source_id: int, db: AsyncSession = Depends(get_db),
                        admin: User = Depends(require_api_key)):
    """What it found stays (published ones on the page); only the source goes."""
    source = await opportunity_routes._source(db, source_id)
    name = source.name
    await opportunity_routes.remove_source(db, source)
    log_activity(db, admin, "opportunity_source_deleted", name[:200], detail=via_api(request))
    await db.commit()
    return {"ok": True, "deleted": name}


async def _people(db: AsyncSession) -> dict:
    users = (await db.execute(select(User).order_by(User.name, User.username))).scalars().all()
    return {"reviewers": [_person(u) for u in users if u.reviews_opportunities],
            "responsible": [_person(u) for u in await opps.responsible(db)],
            "forward_mail": [_person(u) for u in users if u.forwards_mail],
            "forward_to": await forward_to(db)}


@router.get("/opportunity-people", dependencies=[Depends(scope("admin", "read"))])
async def opportunity_people(db: AsyncSession = Depends(get_db)):
    """Who reviews opportunities (`reviewers`; none chosen: every admin, `responsible`) and which
    admins get the mailbox's other e-mail (`forward_mail`; none: every admin, `forward_to`)."""
    return await _people(db)


@router.post("/opportunity-people", dependencies=[Depends(scope("admin", "write"))])
async def set_opportunity_people(request: Request, reviewers: str | None = Form(None),
                                 forward_mail: str | None = Form(None), db: AsyncSession = Depends(get_db),
                                 admin: User = Depends(require_api_key)):
    """`reviewers` and `forward_mail`: comma-separated users (id or username), each replacing who
    is chosen now (empty: nobody, so all admins). Only admins get forwarded mail. What isn't sent stays."""
    async def users(text: str | None) -> list[User] | None:
        return None if text is None else [await _find_user(db, x) for x in text.split(",") if x.strip()]
    review, forward = await users(reviewers), await users(forward_mail)
    if forward and (not_admins := [u.username for u in forward if not u.is_admin]):
        raise HTTPException(status_code=400, detail=f"Only admins get forwarded mail: {', '.join(not_admins)}")
    await opportunity_routes.save_people_choice(db, review={u.id for u in review} if review is not None else None,
                                                forward={u.id for u in forward} if forward is not None else None)
    said = [f"{what}: {', '.join(u.username for u in chosen) or '—'}"
            for what, chosen in (("reviewers", review), ("forward mail", forward)) if chosen is not None]
    if said:
        log_activity(db, admin, "opportunity_people", "opportunities", detail=via_api(request, "; ".join(said)))
        await db.commit()
    return await _people(db)


# ── CSV exports ──────────────────────────────────────────────────────────────

@router.get("/export/full.csv", dependencies=[Depends(scope("admin", "read"))])
async def export_everything(db: AsyncSession = Depends(get_db)):
    """Every sample with its whole timeline, one row per entry (Configurations' full export)."""
    return await admin_routes.full_export(db)


@router.get("/export/search.csv", dependencies=[Depends(scope("samples"))])
async def export_search(request: Request, q: str = "", investigator: str = "", sample_type: str = "",
                        material: str = "", technique: str = "", tag: str = "", study: str = "",
                        db: AsyncSession = Depends(get_db), user: User = Depends(require_api_key)):
    """The samples /samples finds with the same filters, as the Samples page's CSV export."""
    return await search_csv(request, db, user, q, investigator, sample_type, material, technique, tag, study)

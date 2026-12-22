"""The API (see backend/routers/api.py for the rules every route follows): the key owner's own things.

Their profile (`profile` topic: name, initials, asking for more of the logbook, as /profile) and, for
coordinators, their team (`team` topic: members, accounts, access, passwords, as /team). A key never lets
its holder log in as its owner: the owner's own e-mail (where a forgotten password goes) and password
are only changed on the pages.
"""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import access, accounts
from backend.activity import log as log_activity
from backend.api_guide import guide
from backend.api_keys import forbid, require_api_key, scope, via_api
from backend.database import get_db
from backend.models import AreaRequest, Team, User
from backend.routers import team as team_routes
from backend.routers.api import _find_team, _find_user, _person
from backend.routers.api_people import _account, _areas, _english, _status, _team_record
from backend.routers.auth import has_samples, validate_profile
from backend.sample_ids import normalize_initials

router = APIRouter(prefix="/api/v1", tags=["api"], dependencies=[Depends(require_api_key)])


@router.get("/guide", response_class=PlainTextResponse)
async def api_guide(user: User = Depends(scope(None))):
    """This file as it is now (Markdown), read off the running logbook: get it again when a route here doesn't work
    as written, or to see what is new."""
    return PlainTextResponse(guide(user), media_type="text/markdown; charset=utf-8")


# ── Profile ──────────────────────────────────────────────────────────────────

def _request(r: AreaRequest) -> dict:
    return {"id": r.id, "areas": r.area_list, "message": r.message, "status": r.status, "note": r.note,
            "created_at": r.created_at, "decided_by": _person(r.decided_by), "decided_at": r.decided_at}


@router.get("/profile")
async def get_profile(db: AsyncSession = Depends(get_db), user: User = Depends(scope("profile"))):
    """The key owner's account: name, initials, e-mail, teams, the parts of the logbook they may use (`areas`)
    and their latest requests for more (`access_requests`)."""
    asked = (await db.execute(select(AreaRequest).where(AreaRequest.user_id == user.id)
                              .order_by(AreaRequest.id.desc()).limit(5))).scalars()
    return await _account(db, user.id) | {"access_requests": [_request(r) for r in asked]}


@router.post("/profile")
async def edit_profile(request: Request, name: str | None = Form(None), initials: str | None = Form(None),
                       db: AsyncSession = Depends(get_db), user: User = Depends(scope("profile", "write"))):
    """Change the key owner's `name` or `initials` (2 to 4 letters, the start of their sample IDs; once they have
    samples only an admin changes them: 409). Their e-mail and password are only changed on the pages."""
    new_name = (user.name or "") if name is None else name
    new_initials = user.initials or "" if initials is None else normalize_initials(initials)
    if new_initials != (user.initials or "") and user.initials and await has_samples(db, user):
        raise HTTPException(status_code=409, detail="Your samples' IDs start with your initials: only an admin can change them.")
    if error := await validate_profile(_english(), db, user, new_name, new_initials, need_initials=user.has_area("lab")):
        raise HTTPException(status_code=_status(error), detail=error)
    before = {"name": user.name, "initials": user.initials}
    user.name, user.initials = new_name.strip(), new_initials or None
    changes = [f"{k}: {v or '—'} → {getattr(user, k) or '—'}" for k, v in before.items() if v != getattr(user, k)]
    if changes:
        log_activity(db, user, "user_changed", user.username, user, via_api(request, "; ".join(changes)))
    await db.commit()
    return await _account(db, user.id)


@router.post("/profile/access-request")
async def ask_for_areas(request: Request, areas: str = Form(...), message: str = Form(""),
                        db: AsyncSession = Depends(get_db), user: User = Depends(scope("profile", "write"))):
    """Ask for parts of the logbook the key's owner can't use yet: `areas`, comma-separated keys of lab, calendar,
    opportunities, with a `message`. Admins and their team's coordinators decide. A request still waiting is
    replaced; 409 if they have those areas already."""
    req = await access.ask(db, user, _areas(areas), message)
    if req is None:
        raise HTTPException(status_code=409, detail="You can already use what you asked for.")
    await access.tell_deciders(request, db, req)
    await db.refresh(req, ["decided_by"])
    return _request(req)


@router.post("/profile/access-request/{request_id}/withdraw")
async def withdraw_area_request(request_id: int, db: AsyncSession = Depends(get_db),
                                user: User = Depends(scope("profile", "write"))):
    """Withdraw a request of the key's owner that is still waiting."""
    await access.withdraw(db, user, request_id)
    return {"ok": True, "withdrawn": request_id}


# ── My team (coordinators) ───────────────────────────────────────────────────

async def _mine(db: AsyncSession, user: User, ref: str) -> Team:
    return await team_routes._my_team(db, user, (await _find_team(db, ref)).id)


@router.get("/my-teams")
async def my_teams(db: AsyncSession = Depends(get_db), user: User = Depends(scope("team"))):
    """The teams the key's owner coordinates, with their members (e-mail, initials, `areas` they may use), and
    `without_team`: the people who can be added to one."""
    ids = [m.team_id for m in user.memberships if m.is_coordinator]
    teams = (await db.execute(select(Team).where(Team.id.in_(ids)).order_by(Team.name))).scalars().all()
    people = (await db.execute(select(User).order_by(User.username))).scalars()
    return {"teams": [{"id": t.id, "name": t.name, "members": [
                _person(m.user) | {"coordinator": m.is_coordinator, "email": m.user.email, "initials": m.user.initials,
                                   "areas": m.user.areas} for m in t.members]} for t in teams],
            "without_team": [_person(u) for u in people if not u.memberships]}


@router.post("/my-teams/{team}/members")
async def add_my_member(request: Request, team: str, user: str = Form(...), db: AsyncSession = Depends(get_db),
                        me: User = Depends(scope("team", "write"))):
    """Add `user` (id or username) to a team the key's owner coordinates. Someone already in a team: 409 (an admin
    moves them)."""
    found, person = await _mine(db, me, team), await _find_user(db, user)
    if not team_routes.join(db, me, found, person, note=via_api(request)):
        raise HTTPException(status_code=409, detail=f"{person.display_name} is already in a team; ask an admin to move them.")
    await db.commit()
    return await _team_record(db, found.id)


@router.post("/my-teams/{team}/members/{user}/delete")
async def remove_my_member(request: Request, team: str, user: str, db: AsyncSession = Depends(get_db),
                           me: User = Depends(scope("team", "write", delete=True))):
    """Take someone out of the team (their account and samples stay). Only an admin removes a coordinator."""
    found, person = await _mine(db, me, team), await _find_user(db, user)
    member = await team_routes._member(db, found.id, person.id)
    if not await team_routes.leave(db, me, found, member, note=via_api(request)):
        forbid("Only an admin can remove a coordinator.")
    await db.commit()
    return await _team_record(db, found.id)


@router.post("/my-teams/{team}/users")
async def create_my_member(request: Request, team: str, username: str = Form(...), name: str = Form(""),
                           email: str = Form(""), initials: str = Form(""), areas: str | None = Form(None),
                           db: AsyncSession = Depends(get_db), me: User = Depends(scope("team", "write"))):
    """A new account, in the team: a temporary password e-mailed with a login link, or (e-mail not configured)
    returned here as `temporary_password`. Without `email`, an account nobody logs in to, for someone who has left:
    it needs `name` and `initials`. `areas`: what they may use, comma-separated keys of lab, calendar,
    opportunities (default: all)."""
    found = await _mine(db, me, team)
    en = _english()
    user, password = await accounts.create_account(en, db, username, name, email, team=found, actor=me, initials=initials,
                                                   note=via_api(request), areas=_areas(areas) if areas is not None else None)
    if user is None:
        error = en.session.get("flash_error") or "The account could not be made."
        raise HTTPException(status_code=_status(error), detail=error)
    return {"user": await _account(db, user.id), "temporary_password": password,
            "email_sent": bool(user.email) and password is None, "warning": en.session.get("flash_error")}


@router.post("/my-teams/{team}/members/{user}/access")
async def set_my_members_access(request: Request, team: str, user: str, areas: str = Form(...),
                                db: AsyncSession = Depends(get_db), me: User = Depends(scope("team", "write"))):
    """The parts of the logbook a member may use: `areas`, comma-separated keys of lab, calendar, opportunities,
    replacing what they have (empty: none). Not an admin's, nor the key owner's own."""
    found, person = await _mine(db, me, team), await _find_user(db, user)
    member = await team_routes._member(db, found.id, person.id)
    await team_routes._with_teams(db, [person.id])
    if access.set_areas(db, me, member.user, _areas(areas), note=via_api(request)):
        await db.commit()
    return _person(member.user) | {"areas": member.user.areas}


@router.post("/my-teams/{team}/members/{user}/reset-password")
async def reset_my_members_password(request: Request, team: str, user: str, db: AsyncSession = Depends(get_db),
                                    me: User = Depends(scope("team", "write"))):
    """A new temporary password for a member, e-mailed with a login link, or (e-mail not configured, or no address)
    returned as `temporary_password`. Not a coordinator's or an admin's, nor the key owner's own."""
    found, person = await _mine(db, me, team), await _find_user(db, user)
    member = await team_routes._member(db, found.id, person.id)
    if person.id == me.id:
        forbid("Your own password is only changed on the pages.")
    if (member.is_coordinator or person.is_admin) and not me.is_admin:
        forbid("Only an admin can reset a coordinator's or admin's password.")
    en = _english()
    password = await accounts.reset_password(en, db, person, actor=me, note=via_api(request))
    return {"ok": True, "user": person.username, "temporary_password": password, "email_sent": password is None,
            "warning": en.session.get("flash_error")}

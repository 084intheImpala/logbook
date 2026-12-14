"""Admin routes for teams: the groups inside the lab. A team's coordinators can
see all of its members' samples (see backend/auth.py)."""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.activity import log as log_activity
from backend.database import get_db
from backend.i18n import t
from backend.models import Team, TeamMember, User
from backend.routers.admin import require_admin

router = APIRouter(prefix="/admin/teams", tags=["teams"])
BACK = "/admin/#teams"


async def _team(db: AsyncSession, team_id: int) -> Team:
    team = await db.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found")
    return team


async def _name_taken(db: AsyncSession, name: str, exclude_id: int | None = None) -> bool:
    q = select(Team.id).where(Team.name == name)
    if exclude_id:
        q = q.where(Team.id != exclude_id)
    return (await db.execute(q)).first() is not None


def _detail(detail: str | None, note: str | None) -> str | None:
    """The web's log detail, with `note` (the API's) after it."""
    return f"{detail} · {note}" if detail and note else detail or note


async def new_team(request: Request, db: AsyncSession, admin: User, name: str, note: str | None = None):
    """(the new team, None), or (None, why not)."""
    name = name.strip()
    if not name:
        return None, t(request, "A team needs a name.")
    if await _name_taken(db, name):
        return None, t(request, "There is already a team called {name}.", name=name)
    team = Team(name=name)
    db.add(team)
    log_activity(db, admin, "team_created", name, detail=note)
    await db.commit()
    return team, None


async def rename(request: Request, db: AsyncSession, admin: User, team: Team, name: str,
                 note: str | None = None) -> str | None:
    """Rename the team; why not, if it can't be."""
    name = name.strip()
    if not name:
        return t(request, "A team needs a name.")
    if await _name_taken(db, name, team.id):
        return t(request, "There is already a team called {name}.", name=name)
    log_activity(db, admin, "team_renamed", name, detail=_detail(f"{team.name} → {name}", note))
    team.name = name
    await db.commit()
    return None


async def remove_team(db: AsyncSession, admin: User, team: Team, note: str | None = None) -> None:
    """Members stay users; samples shown to "team" are then seen by their owners' other teams, if any."""
    log_activity(db, admin, "team_deleted", team.name, detail=note)
    await db.delete(team)
    await db.commit()


async def set_member(db: AsyncSession, admin: User, team: Team, user: User, coordinator: bool | None,
                     note: str | None = None) -> None:
    """Put `user` in the team (a coordinator or not), or make a member one or not. `coordinator`
    None: a new member isn't one, a member stays as they are."""
    member = next((m for m in team.members if m.user_id == user.id), None)
    if member is None:
        team.members.append(TeamMember(user_id=user.id, is_coordinator=bool(coordinator)))
        log_activity(db, admin, "member_added", user.username, user,
                     _detail(f"{team.name}{' (coordinator)' if coordinator else ''}", note))
    elif coordinator is not None:
        if member.is_coordinator != coordinator:
            log_activity(db, admin, "coordinator_set" if coordinator else "coordinator_unset", user.username, user,
                         _detail(team.name, note))
        member.is_coordinator = coordinator
    await db.commit()


async def set_coordinator(db: AsyncSession, admin: User, team: Team, member: TeamMember, value: bool,
                          note: str | None = None) -> None:
    if member.is_coordinator != value:
        member.is_coordinator = value
        log_activity(db, admin, "coordinator_set" if value else "coordinator_unset",
                     member.user.username, member.user, _detail(team.name, note))
    await db.commit()


async def drop_member(db: AsyncSession, admin: User, team: Team, member: TeamMember, note: str | None = None) -> None:
    log_activity(db, admin, "member_removed", member.user.username, member.user, _detail(team.name, note))
    await db.delete(member)
    await db.commit()


@router.post("/new")
async def create_team(request: Request, name: str = Form(...), db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require_admin)):
    _, error = await new_team(request, db, admin, name)
    if error:
        request.session["flash_error"] = error
    return RedirectResponse(BACK, status_code=303)


@router.post("/{team_id}/rename")
async def rename_team(request: Request, team_id: int, name: str = Form(...), db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require_admin)):
    error = await rename(request, db, admin, await _team(db, team_id), name)
    if error:
        request.session["flash_error"] = error
    return RedirectResponse(BACK, status_code=303)


@router.post("/{team_id}/delete")
async def delete_team(team_id: int, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    await remove_team(db, admin, await _team(db, team_id))
    return RedirectResponse(BACK, status_code=303)


@router.post("/{team_id}/members")
async def add_member(request: Request, team_id: int, user_id: int = Form(...), coordinator: str = Form(""),
                     db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    team = await _team(db, team_id)
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    await set_member(db, admin, team, user, bool(coordinator))
    return RedirectResponse(BACK, status_code=303)


async def _member(db: AsyncSession, team_id: int, user_id: int) -> TeamMember:
    member = (await db.execute(select(TeamMember).where(
        TeamMember.team_id == team_id, TeamMember.user_id == user_id))).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=404, detail="Not a member of this team")
    return member


@router.post("/{team_id}/members/{user_id}/coordinator")
async def toggle_coordinator(team_id: int, user_id: int, db: AsyncSession = Depends(get_db),
                             admin: User = Depends(require_admin)):
    member = await _member(db, team_id, user_id)
    await set_coordinator(db, admin, await _team(db, team_id), member, not member.is_coordinator)
    return RedirectResponse(BACK, status_code=303)


@router.post("/{team_id}/members/{user_id}/remove")
async def remove_member(team_id: int, user_id: int, db: AsyncSession = Depends(get_db),
                        admin: User = Depends(require_admin)):
    member = await _member(db, team_id, user_id)
    await drop_member(db, admin, await _team(db, team_id), member)
    return RedirectResponse(BACK, status_code=303)

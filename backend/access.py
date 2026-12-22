"""Access areas: which parts of the logbook an account may use (User.access).

Three areas (models.ACCESS_AREAS): Lab records (samples, studies, catalogue, procedures, files, import…),
Calendar and Opportunities. Admins always have all three. Some pages are open to everyone who is logged
in (ALWAYS); the Calendar and Opportunities have their own paths; **every other path is Lab records**,
so a page added later is closed to limited accounts until it is listed here.

`require_login` (backend/auth.py) checks `allowed` on every page; API keys get only the topics of the
areas their owner has (api_keys.topics_for). Someone missing an area asks for it on their profile
(an AreaRequest); admins and coordinators of their team(s) decide, on Approvals.
"""
from datetime import datetime

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.activity import log as log_activity
from backend.auth import coordinates_user
from backend.models import ACCESS_AREAS, AreaRequest, User

# Open to anyone logged in, whatever their areas
ALWAYS = ("/profile", "/change-password", "/logout", "/suggestions", "/admin/suggestions", "/approvals", "/lang",
          "/team", "/documentation")
AREA_PATHS = {
    "calendar": ("/calendar",),
    "opportunities": ("/opportunities", "/admin/opportunities"),
}
# Where each area's sidebar item goes; the first one a person has is their home page
HOMES = {"lab": "/samples/", "calendar": "/calendar/", "opportunities": "/opportunities/"}


def area_of(path: str) -> str | None:
    """The area a path belongs to; None if anyone logged in may open it."""
    if path.startswith(ALWAYS):
        return None
    for area, prefixes in AREA_PATHS.items():
        if path.startswith(prefixes):
            return area
    return "lab"


def allowed(user: User, path: str) -> bool:
    area = area_of(path)
    return area is None or user.has_area(area)


def home(user: User) -> str:
    """Where `user` lands after logging in."""
    return next((HOMES[a] for a in user.areas), "/profile")


def safe_next(user: User, next_path: str | None) -> str:
    """`next_path` if it's a page of this site that `user` may open, else their home page."""
    if next_path and next_path.startswith("/") and not next_path.startswith("//") and allowed(user, next_path):
        return next_path
    return home(user)


def clean(keys) -> list[str]:
    """Known area keys, in their order, from a list (form check boxes) or a comma-separated string."""
    if isinstance(keys, str):
        keys = keys.split(",")
    given = {k.strip() for k in keys}
    return [k for k in ACCESS_AREAS if k in given]


def can_set(actor: User, target: User) -> bool:
    """Admins set anyone's areas; a coordinator those of their team's members, but not an admin's nor their own."""
    if actor.is_admin:
        return True
    return target.id != actor.id and not target.is_admin and coordinates_user(actor, target)


def can_decide(user: User, req: AreaRequest) -> bool:
    return can_set(user, req.user)


def labels(keys) -> str:
    """English names of these areas, for the activity log and e-mails."""
    return ", ".join(ACCESS_AREAS[k] for k in clean(keys)) or "none"


def set_areas(db: AsyncSession, actor: User, target: User, keys, note: str | None = None) -> bool:
    """Give `target` exactly these areas (logged when it changes; the caller commits). False if unchanged."""
    if not can_set(actor, target):
        raise HTTPException(status_code=403, detail="You can't change this person's access.")
    value = ",".join(clean(keys))
    if value == (target.access or ""):
        return False
    before = labels(target.access or "")
    target.access = value
    detail = f"{before} → {labels(value)}"
    log_activity(db, actor, "access_changed", target.username, target, f"{detail} · {note}" if note else detail)
    return True


# ── Requests ─────────────────────────────────────────────────────────────────

async def pending_of(db: AsyncSession, user: User) -> AreaRequest | None:
    return (await db.execute(select(AreaRequest).where(
        AreaRequest.user_id == user.id, AreaRequest.status == "pending"))).scalars().first()


async def ask(db: AsyncSession, user: User, keys, message: str | None) -> AreaRequest | None:
    """Ask for the areas `user` doesn't have yet among `keys` (the one pending request is updated, if any).
    None if there's nothing to ask for. Commits."""
    wanted = [k for k in clean(keys) if not user.has_area(k)]
    if not wanted:
        return None
    req = await pending_of(db, user)
    if req is None:
        req = AreaRequest(user_id=user.id, areas="")
        db.add(req)
    req.areas, req.message = ",".join(wanted), (message or "").strip() or None
    await db.commit()
    await db.refresh(req, ["user"])
    return req


async def to_decide(db: AsyncSession, user: User) -> list[AreaRequest]:
    """The pending requests `user` may approve or decline."""
    pending = (await db.execute(select(AreaRequest).where(AreaRequest.status == "pending")
                                .order_by(AreaRequest.created_at))).scalars()
    return [r for r in pending if can_decide(user, r)]


async def deciders(db: AsyncSession, req: AreaRequest) -> list[User]:
    """Who may decide `req`: admins and coordinators of the requester's team(s)."""
    users = (await db.execute(select(User).order_by(User.username))).scalars()
    return [u for u in users if u.id != req.user_id and can_decide(u, req)]


async def _pending(db: AsyncSession, request_id: int) -> AreaRequest:
    req = await db.get(AreaRequest, request_id)
    if req is None or req.status != "pending":
        raise HTTPException(status_code=404, detail="No such request waiting")
    return req


async def decide(db: AsyncSession, user: User, request_id: int, approve: bool, note: str | None = None,
                 log_note: str | None = None) -> AreaRequest:
    """Approve (the requester gets the areas asked for, on top of theirs) or decline. `note` is the answer
    shown to the requester; `log_note` goes in the activity log (the API's key). Commits."""
    req = await _pending(db, request_id)
    if not can_decide(user, req):
        raise HTTPException(status_code=403, detail="Only an admin or a coordinator of their team can decide this.")
    if approve:
        set_areas(db, user, req.user, req.user.areas + req.area_list, log_note)
    else:
        detail = f"declined: {labels(req.areas)}"
        log_activity(db, user, "access_changed", req.user.username, req.user,
                     f"{detail} · {log_note}" if log_note else detail)
    req.status = "approved" if approve else "denied"
    req.decided_by_id, req.decided_at, req.note = user.id, datetime.utcnow(), (note or "").strip() or None
    await db.commit()
    await db.refresh(req, ["decided_by"])
    return req


async def withdraw(db: AsyncSession, user: User, request_id: int) -> AreaRequest:
    req = await _pending(db, request_id)
    if req.user_id != user.id:
        raise HTTPException(status_code=403, detail="Only the person who asked can withdraw it.")
    req.status, req.decided_at = "withdrawn", datetime.utcnow()
    await db.commit()
    return req


# ── E-mails (after committing; a failure is shown, not raised) ───────────────

async def tell_deciders(request: Request, db: AsyncSession, req: AreaRequest) -> None:
    from backend.approvals import _send
    from backend.email_utils import send_area_request_email
    for decider in await deciders(db, req):
        if decider.email:
            await _send(request, decider, send_area_request_email, req.user.display_name, req.area_list, req.message)


async def tell_requester(request: Request, req: AreaRequest, decider: User) -> None:
    from backend.approvals import _send
    from backend.email_utils import send_area_decision_email
    if req.user_id != decider.id:
        await _send(request, req.user, send_area_decision_email, decider.display_name, req.area_list,
                    req.status == "approved", req.note)

"""Auth helpers: password hashing, session deps, custom exception."""
from passlib.context import CryptContext
from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func

from backend.database import get_db
from backend.models import Analysis, Opportunity, ProcessStep, User, Sample, Suggestion, SuggestionReply

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


class RequiresLoginException(Exception):
    """Raised by require_login dependency; caught in main.py to redirect."""
    pass


class NoAccessException(Exception):
    """Raised by require_login when the page is in an area (backend/access.py) the user doesn't have;
    main.py shows a page saying so, with a way to ask for it."""
    def __init__(self, user, area: str):
        self.user, self.area = user, area


class RequiresProfileException(Exception):
    """Raised by require_login when the user hasn't set their name and
    initials yet (needed for sample IDs); main.py redirects to /profile."""
    pass


# Pages a user without initials can still reach
PROFILE_EXEMPT_PATHS = ("/profile", "/change-password", "/logout")


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Return the logged-in User or None if not authenticated."""
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        # stale session — clear it
        request.session.pop("user_id", None)
    return user


async def require_login(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User:
    """Return the logged-in User or raise RequiresLoginException."""
    user = await get_current_user(request, db)
    if not user:
        raise RequiresLoginException()
    # Initials make sample IDs: only those who work on samples need them
    if not user.initials and user.has_area("lab") and not request.url.path.startswith(PROFILE_EXEMPT_PATHS):
        raise RequiresProfileException()
    from backend import access   # imported here: access imports this module
    from backend.approvals import count_to_decide   # imported here: approvals imports this module
    user.pending_badge = (await db.execute(
        select(func.count()).select_from(Sample)
        .where(Sample.owner_id == user.id, Sample.requested_by_id.is_not(None))
    )).scalar() or 0
    # Everything waiting for the user, on the Approvals page: proposals, access requests, samples to confirm
    user.approval_badge = (await count_to_decide(db, user) + user.pending_badge
                           + len(await access.to_decide(db, user)))   # and requests for access areas
    user.suggestion_badge = await _suggestion_badge(db, user)
    user.opportunity_badge = 0
    if user.can_review_opportunities:   # opportunities waiting, for whoever is responsible for them
        reviewers_chosen = (await db.execute(
            select(func.count()).select_from(User).where(User.reviews_opportunities.is_(True)))).scalar()
        if user.reviews_opportunities or not reviewers_chosen:
            user.opportunity_badge = (await db.execute(
                select(func.count()).select_from(Opportunity).where(Opportunity.status == "pending"))).scalar() or 0
    user.opportunity_unread = 0
    if user.has_area("opportunities"):   # not read yet, and recommended to them (backend/opportunities.py)
        from backend import opportunities as opps   # imported here, as access above
        user.opportunity_unread = await opps.badge_count(db, user)
    area = access.area_of(request.url.path)
    if area is not None and not user.has_area(area):
        raise NoAccessException(user, area)
    return user


async def _suggestion_badge(db: AsyncSession, user: User) -> int:
    """Sidebar badge: open suggestions for admins; for everyone else, their
    suggestions with replies from someone else they haven't seen yet."""
    if user.is_admin:
        q = select(func.count()).select_from(Suggestion).where(Suggestion.solved.is_(False))
    else:
        q = (select(func.count(func.distinct(Suggestion.id)))
             .join(SuggestionReply, SuggestionReply.suggestion_id == Suggestion.id)
             .where(Suggestion.user_id == user.id,
                    SuggestionReply.user_id != user.id,
                    SuggestionReply.created_at > func.coalesce(Suggestion.author_seen_at, Suggestion.created_at)))
    return (await db.execute(q)).scalar() or 0


# ── Sample permissions ───────────────────────────────────────────────────────
# Everyone logged in sees a sample's summary (name, materials, tags, which
# techniques were used). Details — parameters, notes, dates, files — need
# view access: the owner, anyone it is shared with, the coordinators of the
# owner's team, and whoever the sample's visibility lets in (team: the owner's
# team, public: everyone). A sample without an owner can belong to a team,
# whose members then have owner rights; with neither (created before logins)
# it stays open.

def _share_for(user: User, sample):
    return next((sh for sh in sample.shares if sh.user_id == user.id), None)


def is_owner(user: User | None, sample) -> bool:
    """Owner, admin, or coordinator of the owner's team: may change the sample,
    delete it and manage its sharing."""
    if user is None:
        return False
    return (user.is_admin or sample.owner_id == user.id or is_coordinator_of(user, sample)
            or (sample.owner_id is None and (sample.owner_team_id is None or in_owner_team(user, sample))))


def in_owner_team(user: User | None, sample) -> bool:
    """A member of the team that owns a sample without an owner."""
    return (user is not None and sample.owner_id is None and sample.owner_team_id is not None
            and sample.owner_team_id in _teams(user))


# The Samples page's three lists, each within the next: "My samples", "Shared with me", "All samples"
SAMPLE_LISTS = ("mine", "shared", "all")


def is_mine(user: User | None, sample) -> bool:
    """A sample on "My samples": owned by the user themselves. A team's samples (even one they're in) are
    on "Shared with me"; admins' and coordinators' rights over everything don't count."""
    return user is not None and sample.owner_id == user.id


def is_shared_with(user: User | None, sample, worked_on: set[int] = frozenset()) -> bool:
    """A sample on "Shared with me": the user's own (`is_mine`), those owned by a team they're in, those
    shared with them (to view or edit), those they performed a step or analysis on (`worked_on`: those
    samples' ids, from `samples_worked_on`) and their team's: every sample they can open but those open to
    them only because they're public (or ownerless and open to all). Admins' rights over everything don't count."""
    if user is None:
        return False
    return (is_mine(user, sample) or in_owner_team(user, sample) or _share_for(user, sample) is not None
            or sample.id in worked_on
            or is_coordinator_of(user, sample)
            or (sample.visibility == "team" and in_owners_team(user, sample)))


def in_list(user: User | None, sample, show: str, worked_on: set[int] = frozenset()) -> bool:
    """Is `sample` on the Samples page's list `show` (one of SAMPLE_LISTS) for `user`?"""
    if show == "mine":
        return is_mine(user, sample)
    if show == "shared":
        return is_shared_with(user, sample, worked_on)
    return True


async def samples_worked_on(db, user: User | None) -> set[int]:
    """Ids of the samples with a step or analysis the user is recorded as having performed."""
    if user is None:
        return set()
    ids = set()
    for model in (ProcessStep, Analysis):
        ids |= set((await db.execute(select(model.sample_id).where(model.performer_id == user.id))).scalars())
    return ids


def _teams(user: User | None) -> set[int]:
    return {m.team_id for m in user.memberships} if user else set()


def is_coordinator_of(user: User | None, sample) -> bool:
    """A coordinator of a team the sample's owner is in."""
    owner = sample.owner
    if user is None or owner is None or owner.id == user.id:
        return False
    mine = {m.team_id for m in user.memberships if m.is_coordinator}
    return bool(mine & _teams(owner))


def coordinates_user(user: User | None, target: User | None) -> bool:
    """`user` is a coordinator of a team `target` is in."""
    if user is None or target is None:
        return False
    return bool({m.team_id for m in user.memberships if m.is_coordinator} & _teams(target))


def in_owners_team(user: User | None, sample) -> bool:
    if in_owner_team(user, sample):
        return True
    return user is not None and sample.owner is not None and bool(_teams(user) & _teams(sample.owner))


def can_view(user: User | None, sample) -> bool:
    if is_owner(user, sample) or (user is not None and _share_for(user, sample) is not None):
        return True
    if user is None:
        return False
    return (sample.visibility == "public"
            or (sample.visibility == "team" and in_owners_team(user, sample)))


def can_edit(user: User | None, sample) -> bool:
    """True if this user may change the sample, its steps, analyses and files."""
    if is_owner(user, sample):
        return True
    share = user and _share_for(user, sample)
    return bool(share and share.can_edit)


def can_propose(user: User | None, sample) -> bool:
    """Someone in the owner's team, without edit access, may propose an entry for the owner to approve."""
    return (user is not None and sample.owner_id is not None and not can_edit(user, sample)
            and in_owners_team(user, sample))


def is_proposer(user: User | None, entry) -> bool:
    """The author of an entry still waiting for approval can see and change it."""
    return user is not None and entry.status == "pending" and entry.proposed_by_id == user.id


def can_decide(user: User | None, sample) -> bool:
    """Approve or decline a proposed entry or access request on this sample:
    its owner, a coordinator of the owner's team, or an admin."""
    return user is not None and sample.owner_id is not None and is_owner(user, sample)


def is_performer(user: User | None, entry) -> bool:
    """Whoever is recorded as having performed a step or analysis can see and
    edit that entry (and its files), even without access to the sample."""
    return user is not None and entry.performer_id == user.id


def can_edit_entry(user: User | None, sample, entry) -> bool:
    return can_edit(user, sample) or is_performer(user, entry) or is_proposer(user, entry)


_CHECKS = {"summary": lambda u, s: True, "view": can_view, "edit": can_edit, "owner": is_owner,
           "propose": lambda u, s: can_edit(u, s) or can_propose(u, s)}


async def load_sample(db: AsyncSession, sample_id: int, user: User | None, need: str = "view"):
    """Fetch a sample, raising 404 if missing or 403 if `user` lacks `need` access."""
    sample = (await db.execute(select(Sample).where(Sample.id == sample_id))).scalar_one_or_none()
    if not sample:
        raise HTTPException(status_code=404, detail="Sample not found")
    if not _CHECKS[need](user, sample):
        raise HTTPException(status_code=403, detail="You don't have access to this sample.")
    return sample


# ── Things with co-owners (studies, procedures) ──────────────────────────────
# Their co-owners (`owners`, each with a `user_id`) and admins may change
# them. Others see them according to `visibility`: personal, only the
# co-owners; team, also everyone in a co-owner's team; public, everyone.

def is_co_owner(user: User | None, thing) -> bool:
    return user is not None and (user.is_admin or any(o.user_id == user.id for o in thing.owners))


def can_view_shared(user: User | None, thing) -> bool:
    if user is None:
        return False
    if is_co_owner(user, thing) or thing.visibility == "public":
        return True
    return thing.visibility == "team" and bool(_teams(user) & {t for o in thing.owners for t in _teams(o.user)})

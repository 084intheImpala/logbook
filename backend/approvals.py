"""Things waiting for someone's yes or no: entries a teammate proposed on a
sample, and requests for view or edit access.

The owner decides, and so can a coordinator of the owner's team (auth.can_decide),
so a sample whose owner is away isn't stuck. Everyone concerned is told by email.
"""
from datetime import datetime

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.activity import log as log_activity
from backend.auth import can_decide
from backend.config import settings
from backend.email_utils import send_access_request_email, send_decision_email, send_proposal_email
from backend.i18n import t
from backend.timeline import place_new
from backend.utils import delete_attachment
from backend.models import (AccessRequest, Analysis, AnalysisType, Attachment, ProcessStep, ProcessStepType,
                            Sample, SampleShare, User)

KINDS = {"step": (ProcessStep, ProcessStepType, "step_type_id"),
         "analysis": (Analysis, AnalysisType, "analysis_type_id")}


async def pending_entries(db: AsyncSession) -> list[tuple[str, object, Sample]]:
    """Every proposed entry still waiting, as (kind, entry, sample), oldest first."""
    rows = []
    for kind, model in (("step", ProcessStep), ("analysis", Analysis)):
        found = await db.execute(select(model, Sample).join(Sample, Sample.id == model.sample_id)
                                 .where(model.status == "pending"))
        rows += [(kind, e, s) for e, s in found.all()]
    return sorted(rows, key=lambda r: (r[1].proposed_at or r[1].created_at, r[1].id))


async def pending_requests(db: AsyncSession) -> list[AccessRequest]:
    return list((await db.execute(select(AccessRequest).where(AccessRequest.status == "pending")
                                  .order_by(AccessRequest.created_at))).scalars())


async def to_decide(db: AsyncSession, user: User) -> tuple[list, list]:
    """What `user` can approve or decline right now: (entries, requests)."""
    entries = [r for r in await pending_entries(db) if can_decide(user, r[2])]
    requests = [r for r in await pending_requests(db) if can_decide(user, r.sample)]
    return entries, requests


async def count_to_decide(db: AsyncSession, user: User) -> int:
    entries, requests = await to_decide(db, user)
    return len(entries) + len(requests)


# ── Emails (called after committing; a failure is shown, not raised) ─────────

async def _send(request: Request, to: User | None, send, *args):
    if to is None or not settings.SMTP_PASSWORD:
        return
    if not to.email:
        request.session["flash_error"] = t(request, "{name} has no email address, so tell them yourself.",
                                           name=to.display_name)
        return
    try:
        await send(to.email, *args)
    except Exception as exc:
        request.session["flash_error"] = t(request, "Couldn't email {name} ({error}).",
                                           name=to.display_name, error=exc)


async def tell_owner_of_proposal(request: Request, sample: Sample, proposer: User, entry_name: str):
    await _send(request, sample.owner, send_proposal_email, proposer.display_name, sample, entry_name)


async def tell_owner_of_request(request: Request, req: AccessRequest):
    await _send(request, req.sample.owner, send_access_request_email, req.user.display_name, req.sample,
                req.level, req.message)


async def tell_decision(request: Request, to: User | None, decider: User, sample: Sample, what: str, approved: bool):
    if to is not None and to.id != decider.id:
        await _send(request, to, send_decision_email, decider.display_name, sample, what, approved)


# ── Deciding (the approvals page and the API, backend/routers/api.py) ───────
# Each commits; `note` is added to the activity log's detail (the API names its key there).

def _detail(text: str, note: str | None) -> str:
    return f"{text} · {note}" if note else text


async def type_name(db: AsyncSession, kind: str, entry) -> str:
    _, type_model, fk = KINDS[kind]
    return (await db.get(type_model, getattr(entry, fk))).name


async def pending_entry(db: AsyncSession, kind: str, entry_id: int):
    """A proposed entry still waiting, and its sample; 404 otherwise."""
    if kind not in KINDS:
        raise HTTPException(status_code=404, detail="Unknown entry kind")
    entry = await db.get(KINDS[kind][0], entry_id)
    if entry is None or entry.status != "pending":
        raise HTTPException(status_code=404, detail="Nothing pending here")
    return entry, await db.get(Sample, entry.sample_id)


async def pending_request(db: AsyncSession, request_id: int, user: User, allow_requester: bool = False) -> AccessRequest:
    req = await db.get(AccessRequest, request_id)
    if req is None or req.status != "pending":
        raise HTTPException(status_code=404, detail="Nothing pending here")
    if not (can_decide(user, req.sample) or (allow_requester and req.user_id == user.id)):
        raise HTTPException(status_code=403, detail="You can't decide this.")
    return req


async def approve_entry(db: AsyncSession, user: User, kind: str, entry_id: int, note: str | None = None):
    """The entry joins the sample's timeline: (its type's name, the sample, who proposed it)."""
    entry, sample = await pending_entry(db, kind, entry_id)
    if not can_decide(user, sample):
        raise HTTPException(status_code=403, detail="You can't decide this.")
    entry.status = "approved"
    await db.flush()
    await place_new(db, entry)
    name, proposer = await type_name(db, kind, entry), await db.get(User, entry.proposed_by_id or 0)
    log_activity(db, user, "entry_approved", sample.title, sample.owner_id,
                 _detail(f"{name} by {proposer.display_name}" if proposer else name, note))
    await db.commit()
    return name, sample, proposer


async def reject_entry(db: AsyncSession, user: User, kind: str, entry_id: int, note: str | None = None):
    """Declining deletes the proposal (and anything attached to it); its author may withdraw it.
    (its type's name, the sample, who proposed it, whether it was withdrawn)."""
    entry, sample = await pending_entry(db, kind, entry_id)
    proposer_id = entry.proposed_by_id
    is_author = proposer_id == user.id
    if not is_author and not can_decide(user, sample):
        raise HTTPException(status_code=403, detail="You can't decide this.")
    name, proposer = await type_name(db, kind, entry), await db.get(User, proposer_id or 0)
    for att in (await db.execute(select(Attachment).where(
            Attachment.entity_type == kind, Attachment.entity_id == entry_id))).scalars():
        await delete_attachment(att, db)
    if not is_author:
        log_activity(db, user, "entry_declined", sample.title, sample.owner_id,
                     _detail(f"{name} by {proposer.display_name}" if proposer else name, note))
    await db.delete(entry)
    await db.commit()
    return name, sample, proposer, is_author


async def approve_request(db: AsyncSession, user: User, request_id: int, note: str | None = None) -> AccessRequest:
    """The requester gets the access asked for (an existing share is only ever widened)."""
    req = await pending_request(db, request_id, user)
    sample, wants_edit = req.sample, req.level == "edit"
    share = next((sh for sh in sample.shares if sh.user_id == req.user_id), None)
    if share is None:
        sample.shares.append(SampleShare(user_id=req.user_id, can_edit=wants_edit))
    else:
        share.can_edit = share.can_edit or wants_edit
    req.status, req.decided_by_id, req.decided_at = "approved", user.id, datetime.utcnow()
    log_activity(db, user, "request_approved", sample.title, sample.owner_id,
                 _detail(f"{req.user.display_name}: {req.level}", note))
    await db.commit()
    return req


async def ask_access(db: AsyncSession, user: User, sample: Sample, level: str, message: str) -> AccessRequest:
    """Ask the sample's owner for view or edit access; a request still waiting gets the new message. Commits."""
    req = (await db.execute(select(AccessRequest).where(
        AccessRequest.sample_id == sample.id, AccessRequest.user_id == user.id,
        AccessRequest.level == level, AccessRequest.status == "pending"))).scalar_one_or_none()
    if req is None:
        req = AccessRequest(sample_id=sample.id, user_id=user.id, level=level)
        db.add(req)
    req.message = message.strip() or None
    await db.commit()
    return req


async def deny_request(db: AsyncSession, user: User, request_id: int, note: str | None = None,
                       allow_requester: bool = True) -> tuple[AccessRequest, bool]:
    """(the request, whether its author withdrew it rather than someone declining it)."""
    req = await pending_request(db, request_id, user, allow_requester=allow_requester)
    withdrawn = req.user_id == user.id and not can_decide(user, req.sample)
    req.status, req.decided_by_id, req.decided_at = "denied", user.id, datetime.utcnow()
    if not withdrawn:
        log_activity(db, user, "request_denied", req.sample.title, req.sample.owner_id,
                     _detail(f"{req.user.display_name}: {req.level}", note))
    await db.commit()
    return req, withdrawn

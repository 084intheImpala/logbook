"""Approving or declining what is waiting for you: entries teammates proposed
on your samples, and requests for access to them (see backend/approvals.py)."""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import access, approvals
from backend.auth import can_edit, can_view, load_sample, require_login
from backend.database import get_db
from backend.i18n import t
from backend.models import AccessRequest, Sample, User
from backend.templating import templates

router = APIRouter(tags=["approvals"])

@router.get("/approvals", response_class=HTMLResponse)
async def inbox(request: Request, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    entries, requests = await approvals.to_decide(db, current_user)
    rows = []
    for kind, entry, sample in entries:
        proposer = await db.get(User, entry.proposed_by_id) if entry.proposed_by_id else None
        rows.append(dict(kind=kind, entry=entry, sample=sample, proposer=proposer,
                         type_name=await approvals.type_name(db, kind, entry)))
    mine = []
    for kind, entry, sample in await approvals.pending_entries(db):
        if entry.proposed_by_id == current_user.id:
            mine.append(dict(kind=kind, entry=entry, sample=sample, type_name=await approvals.type_name(db, kind, entry)))
    my_requests = list((await db.execute(select(AccessRequest).where(
        AccessRequest.user_id == current_user.id, AccessRequest.status == "pending")
        .order_by(AccessRequest.created_at))).scalars())
    # Samples handed over: to the user, waiting for them to confirm; by the user, waiting for the new owner
    handed_to_me = list((await db.execute(select(Sample).where(
        Sample.owner_id == current_user.id, Sample.requested_by_id.is_not(None)).order_by(Sample.code))).scalars())
    handed_by_me = list((await db.execute(select(Sample).where(
        Sample.requested_by_id == current_user.id, Sample.owner_id != current_user.id).order_by(Sample.code))).scalars())
    return templates.TemplateResponse("approvals/index.html", {
        "request": request, "current_user": current_user, "entries": rows, "requests": requests,
        "area_requests": await access.to_decide(db, current_user),
        "mine": mine, "my_requests": my_requests, "handed_to_me": handed_to_me, "handed_by_me": handed_by_me,
        "flash": request.session.pop("flash", None), "flash_error": request.session.pop("flash_error", None),
    })


def _back(request: Request, default: str) -> RedirectResponse:
    back = request.query_params.get("back", default)
    return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else default, status_code=303)


@router.post("/approvals/entries/{kind}/{entry_id}/approve")
async def approve_entry(request: Request, kind: str, entry_id: int, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(require_login)):
    name, sample, proposer = await approvals.approve_entry(db, current_user, kind, entry_id)
    request.session["flash"] = t(request, "Approved: {name} is now on {sample}.", name=name, sample=sample.title)
    await approvals.tell_decision(request, proposer, current_user, sample, name, True)
    return _back(request, "/approvals")


@router.post("/approvals/entries/{kind}/{entry_id}/reject")
async def reject_entry(request: Request, kind: str, entry_id: int, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(require_login)):
    """Declining deletes the proposal (and anything attached to it); the author is told."""
    name, sample, proposer, is_author = await approvals.reject_entry(db, current_user, kind, entry_id)
    request.session["flash"] = (t(request, "Withdrawn: {name}.", name=name) if is_author
                                else t(request, "Declined: {name}.", name=name))
    if not is_author:
        await approvals.tell_decision(request, proposer, current_user, sample, name, False)
    return _back(request, "/approvals")


# ── Requests for access ──────────────────────────────────────────────────────

@router.post("/samples/{sample_id}/request-access")
async def request_access(request: Request, sample_id: int, level: str = Form("view"), message: str = Form(""),
                         db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    sample = await load_sample(db, sample_id, current_user, "summary")
    back = RedirectResponse(f"/samples/{sample_id}", status_code=303)
    if level not in ("view", "edit"):
        raise HTTPException(status_code=400, detail="Unknown access level")
    if sample.owner_id is None or sample.owner_id == current_user.id:
        return back
    if (can_edit(current_user, sample) if level == "edit" else can_view(current_user, sample)):
        request.session["flash"] = t(request, "You already have that access.")
        return back
    req = (await db.execute(select(AccessRequest).where(
        AccessRequest.sample_id == sample_id, AccessRequest.user_id == current_user.id,
        AccessRequest.level == level, AccessRequest.status == "pending"))).scalar_one_or_none()
    if req is None:
        req = AccessRequest(sample_id=sample_id, user_id=current_user.id, level=level)
        db.add(req)
    req.message = message.strip() or None
    await db.commit()
    request.session["flash"] = t(request, "Request sent to {name}.", name=sample.owner.display_name)
    await approvals.tell_owner_of_request(request, req)
    return back


@router.post("/approvals/requests/{request_id}/approve")
async def approve_request(request: Request, request_id: int, db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(require_login)):
    req = await approvals.approve_request(db, current_user, request_id)
    wants_edit = req.level == "edit"
    request.session["flash"] = t(request, "{name} now has {level} access to {sample}.", name=req.user.display_name,
                                 level=t(request, "edit") if wants_edit else t(request, "view"), sample=req.sample.title)
    await approvals.tell_decision(request, req.user, current_user, req.sample,
                                  "edit access" if wants_edit else "view access", True)
    return _back(request, "/approvals")


@router.post("/approvals/requests/{request_id}/deny")
async def deny_request(request: Request, request_id: int, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(require_login)):
    req, withdrawn = await approvals.deny_request(db, current_user, request_id)
    request.session["flash"] = t(request, "Request withdrawn.") if withdrawn else t(request, "Request declined.")
    if not withdrawn:
        await approvals.tell_decision(request, req.user, current_user, req.sample,
                                      "edit access" if req.level == "edit" else "view access", False)
    return _back(request, "/approvals")


# ── Requests for parts of the logbook (backend/access.py) ────────────────────

@router.post("/approvals/access/{request_id}")
async def decide_area_request(request: Request, request_id: int, decision: str = Form(...), note: str = Form(""),
                              db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    if decision not in ("approve", "deny"):
        raise HTTPException(status_code=400, detail="Unknown decision")
    req = await access.decide(db, current_user, request_id, decision == "approve", note)
    request.session["flash"] = (t(request, "{name} can now use what they asked for.", name=req.user.display_name)
                                if req.status == "approved" else t(request, "Request declined."))
    await access.tell_requester(request, req, current_user)
    return RedirectResponse("/approvals", status_code=303)

"""The JSON API: a program (an AI assistant preparing an import, a script) works
with the logbook in someone's name. Every route needs an API key (backend/api_keys.py,
made at /profile/api-keys), set once on the router so none can be left open, and
names the topic and level its key needs (`scope`). On top of that, each route checks
its person's rights as its page does (load_sample, load_study, can_decide…): a key
never does more than its owner could on the pages. What the pages put in the
activity log, the API logs too, with the key's name in the detail (`via_api`).

The routes are split by topic: this module, then api_entries (timeline entries),
api_samples (creating, editing and cutting samples, devices), api_files (files,
study references and files), api_catalogue (substrates, partners, equipment,
bookings, procedures, suggestions) and api_people (users, teams, entry types,
opportunity sources, CSV exports), all under /api/v1 and all behind a key.

Find samples, read one's whole record (its sample.json), check an import (a dry
run, nothing saved) and then run it, answer the approvals inbox, review
opportunities and turn their sources off or on, and get the link to a manifesto (sleeve sheet) of chosen samples.
Manage as the pages allow (as an admin, everything): list people and teams, hand samples to
another owner (a person or a team, with their pieces, with a new ID if wanted),
change an ID, visibility and shares, read the activity log, and keep studies
(samples, co-owners, notes).
"""
import re
import shutil
from datetime import date, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import PlainTextResponse
from starlette.datastructures import MultiDict
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend import access, approvals, list_values, recode
from backend import opportunities as opps
from backend.activity import log as log_activity
from backend.api_keys import need_admin, require_api_key, scope, via_api
from backend.auth import (can_edit, can_edit_entry, can_view, coordinates_user, in_owner_team, is_coordinator_of,
                          load_sample)
from backend.config import settings
from backend.database import get_db
from backend.import_guide import guide
from backend.lineage import Item, pieces_of
from backend.activity import ACTIONS
from backend.email_utils import send_recoded_email
from backend.models import (OPPORTUNITY_AUDIENCES, OPPORTUNITY_FIELDS, OPPORTUNITY_KINDS, SAMPLE_CONDITIONS, STUDY_STATUS,
                            VISIBILITY, ActivityLog, Opportunity, OpportunitySource, Sample, Study, StudyNote, StudyOwner,
                            StudySample, Team, TeamMember, User)
from backend.routers import studies as study_routes
from backend.routers.samples import _ask_to_confirm, _hand_over, _set_share
from backend.sample_ids import next_code
from backend.studies import NOTE_FILES, can_view_study, load_study, place_note, visible_studies
from backend.routers import files as file_routes
from backend.routers import opportunities as opportunity_routes
from backend.routers import sample_import as import_routes
from backend.routers.samples import delete_one
from backend.routers.search import _search
from backend.routers.sleeve import MAX_SAMPLES
from backend.routers.lists import renamed_detail
from backend.sample_backup import documents, study_documents
from backend.sample_import import Problem, team_prefix, _english as _tr   # messages in English, the API's language
from backend.sample_update import run_import, run_update
from backend.params import parse_date
from backend.utils import chosen_files, link_pasted, save_upload

router = APIRouter(prefix="/api/v1", tags=["api"], dependencies=[Depends(require_api_key)])


def _person(user: User | None) -> dict | None:
    return {"id": user.id, "username": user.username, "name": user.display_name} if user else None


def _sample(s: Sample) -> dict:
    return {"id": s.id, "code": s.code, "label": s.label, "sample_type": s.sample_type,
            "film_material": s.film_material, "substrate": s.substrate.name if s.substrate else None,
            "substrate_material": s.substrate_material, "tags": s.tags or [], "researcher": s.researcher,
            "owner": _person(s.owner), "owner_team": s.owner_team.name if s.owner_team else None,
            "cut_from_step": s.cut_step_id, "is_reference": s.is_reference, "condition": s.condition,
            "visibility": s.visibility, "url": f"{_base()}/samples/{s.id}"}


def _base() -> str:
    return settings.BASE_URL.rstrip("/")


@router.get("/me")
async def me(request: Request, user: User = Depends(scope(None))):
    """Who the key belongs to, and what it may do: `scopes` (topic → read / write) and `can_delete`;
    `areas`, the parts of the logbook its owner may use (a topic outside them doesn't work)."""
    key = request.state.api_key_obj
    return {"user": _person(user), "is_admin": user.is_admin, "areas": user.areas, "key": request.state.api_key,
            "scopes": key.scopes or {}, "can_delete": key.can_delete}


# ── Samples ──────────────────────────────────────────────────────────────────

# What `include` can add to each sample found by GET /samples
INCLUDES = ("analyses", "studies")


def _analysis(item: Item, sample: Sample) -> dict:
    """An analysis on a sample's timeline; `inherited_from`: the ID of the sample it was done on
    before this piece was cut from it (None: done on this sample)."""
    a = item.entry
    devices = {d.id: d.label for d in item.source.devices}
    return {"id": a.id, "type": item.technique, "performed_at": a.performed_at,
            "device": devices.get(a.device_id),
            "inherited_from": None if item.source is sample else item.source.code}


@router.get("/samples")
async def find_samples(q: str = "", investigator: str = "", sample_type: str = "", material: str = "",
                       technique: str = "", tag: str = "", study: str = "", include: str = "",
                       db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples"))):
    """As the Search tab: `q` is words found anywhere (ID, label, materials, tags, notes,
    parameters…); the others are exact (any case). `study` is a study's id. `include=analyses,studies`
    adds to each sample its analyses (`id`, `type`, `performed_at`, `device`, and `inherited_from`, the
    sample a piece inherited it from; planned and unapproved ones left out) and the studies it is in that
    you can see (`id`, `title`): all samples' in one request.

    With no filter it lists every sample you can see."""
    wanted = [w.strip() for w in include.split(",") if w.strip()]
    if unknown := [w for w in wanted if w not in INCLUDES]:
        raise HTTPException(status_code=400, detail=f"include is a comma-separated list of: {', '.join(INCLUDES)} "
                                                    f"(not {', '.join(unknown)})")
    results, options, family = await _search(db, user, q, investigator, sample_type, material, technique, tag, study)
    results.sort(key=lambda s: s.code or "")
    samples = []
    for s in results:
        row = _sample(s)
        if "analyses" in wanted:
            row["analyses"] = [_analysis(i, s) for i in family.timeline(s) if i.kind == "analysis"]
        if "studies" in wanted:
            row["studies"] = [{"id": st.id, "title": st.title} for st in options["studies_of"].get(s.id, [])]
        samples.append(row)
    return {"count": len(results), "samples": samples}


@router.get("/samples/options")
async def search_options(db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples"))):
    """The values the filters of /samples can take: researchers, materials, techniques, tags, studies."""
    _, options, _ = await _search(db, user, "", "", "", "", "", "")
    return {"investigators": options["investigators"], "materials": options["materials"],
            "techniques": options["techniques"], "tags": options["tags"],
            "studies": [{"id": st.id, "title": st.title} for st in options["studies"]]}


@router.get("/samples/{sample_id}")
async def sample_record(sample_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples"))):
    """The sample's whole record: the same document as its sample.json backup, but `studies` lists only
    the studies you can see. A piece's `timeline` has only its own entries: what it inherits is in the
    record of the sample it was cut from (`cut_from`); GET /samples?include=analyses gives both."""
    await _one(db, sample_id, user)
    found = await documents(db, [sample_id])
    if not found:
        raise HTTPException(status_code=404, detail="Sample not found")
    record = found[0][1]
    if record["studies"]:
        seen = {st.id: st for st in (await db.execute(
            select(Study).where(Study.id.in_([st["id"] for st in record["studies"]])))).scalars()}
        record["studies"] = [st for st in record["studies"]
                             if st["id"] in seen and can_view_study(user, seen[st["id"]])]
    return record


# ── Corrections ──────────────────────────────────────────────────────────────
# Anything an import file can say is corrected with /import/check and /import/{token}
# ("update", matched by "code"); these do what a file can't.

async def _one(db: AsyncSession, sample_id: int, user: User, need: str = "view") -> Sample:
    """The sample, 404 if there's none, 403 if `user` lacks `need` (view, edit, owner) on it, as on its page."""
    return await load_sample(db, sample_id, user, need)


@router.post("/samples/{sample_id}/condition")
async def set_condition(request: Request, sample_id: int, condition: str = Form(""), condition_on: str = Form(""),
                        condition_note: str = Form(""), db: AsyncSession = Depends(get_db),
                        user: User = Depends(scope("samples", "write"))):
    """Mark the sample missing or destroyed (since `condition_on`, YYYY-MM-DD, default today; why), or
    there again (`condition` empty), as the sample page does (anyone who can edit it)."""
    sample = await _one(db, sample_id, user, "edit")
    condition = condition.strip() or None
    if condition is not None and condition not in SAMPLE_CONDITIONS:
        raise HTTPException(status_code=400, detail=f"condition is one of {', '.join(SAMPLE_CONDITIONS)}, or empty")
    since = None
    if condition:
        try:
            since = parse_date(condition_on) if condition_on.strip() else date.today()
        except ValueError:
            since = None
        if since is None:
            raise HTTPException(status_code=400, detail="condition_on is a date as YYYY-MM-DD")
    old = sample.condition
    sample.condition, sample.condition_on = condition, since
    sample.condition_note = (condition_note.strip() or None) if condition else None
    if old != condition:
        log_activity(db, user, "sample_condition", sample.title, sample.owner_id,
                     via_api(request, f"{old or 'there'} → {condition or 'there'}"))
    await db.commit()
    return {"ok": True, "code": sample.code, "condition": sample.condition, "condition_on": sample.condition_on,
            "condition_note": sample.condition_note}


@router.post("/samples/{sample_id}/delete")
async def delete_sample(request: Request, sample_id: int, confirm: str = Form(""), db: AsyncSession = Depends(get_db),
                        user: User = Depends(scope("samples", "write", delete=True))):
    """Delete a sample, as its page does (its owner, a coordinator of the owner's team, an admin): its
    files go to the trash (unless shared); its ID is free again (only recoded IDs stay reserved). Refused
    while pieces cut from it are left (delete them first). `confirm` must be its ID."""
    sample = await _one(db, sample_id, user, "owner")
    if confirm != (sample.code or ""):
        raise HTTPException(status_code=400, detail=f"Send confirm={sample.code} to delete {sample.code}.")
    pieces = await pieces_of(db, sample_id)
    if pieces:
        raise HTTPException(status_code=409, detail=f"{len(pieces)} pieces were cut from {sample.code}: delete them first.")
    code = sample.code
    await delete_one(db, sample, user, note=via_api(request))
    await db.commit()
    return {"ok": True, "deleted": code}


@router.post("/samples/{sample_id}/files")
async def upload_files(sample_id: int, entity_type: str = Form("sample"), entity_id: int | None = Form(None),
                       photos: list[UploadFile | str] = File([]), files: list[UploadFile | str] = File([]),
                       db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples", "write"))):
    """Attach `files` (kept as they are) and `photos` (may be downscaled) to the sample, or to one of its
    entries (`entity_type` step / analysis, `entity_id` its id, from the sample's record), as its page does:
    if you can edit the sample, or (an entry's files) performed or proposed that entry."""
    sample = await _one(db, sample_id, user, "summary")
    entity_id = sample_id if entity_type == "sample" else entity_id
    if entity_id is None:
        raise HTTPException(status_code=400, detail="entity_id is the step's or analysis' id")
    if await file_routes._entity_sample_id(db, entity_type, entity_id) != sample_id:
        raise HTTPException(status_code=400, detail="That entry isn't on this sample")
    entry = await db.get(file_routes.ENTITY_MODELS[entity_type], entity_id) if entity_type != "sample" else None
    if not (can_edit_entry(user, sample, entry) if entry is not None else can_edit(user, sample)):
        raise HTTPException(status_code=403, detail="You can't add files here.")
    photos, files = chosen_files(photos), chosen_files(files)
    if not photos and not files:
        raise HTTPException(status_code=400, detail="Send the files as 'files' (or 'photos')")
    limit = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    for f in photos + files:
        if f.size is not None and f.size > limit:
            raise HTTPException(status_code=413, detail=f"{f.filename} exceeds the {settings.MAX_UPLOAD_SIZE_MB} MB limit")
    attached, already = [], []
    for f, photo in [(f, True) for f in photos] + [(f, False) for f in files]:
        a = await save_upload(f, entity_type, entity_id, db, uploaded_by=user.username, photo=photo)
        # One the entry already had comes back as it was (asked now: the next file's query flushes this one)
        if a is not None:
            (attached if a in db.new else already).append(a)
    await db.commit()
    return {"ok": True, "attached": [{"id": a.id, "name": a.original_filename, "size": a.file_size} for a in attached],
            "already_there": [a.original_filename for a in already]}


# ── Manifesto (sleeve sheet) ─────────────────────────────────────────────────

@router.get("/manifesto")
async def manifesto(ids: list[int] = Query([]), title: str = "", db: AsyncSession = Depends(get_db),
                    user: User = Depends(scope("samples"))):
    """The link to the manifesto of these samples, to open (logged in) and print or save as PDF.
    The sheet is laid out by the browser, so the API hands back the link."""
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise HTTPException(status_code=400, detail="Give the samples as ids=1&ids=2…")
    found = {s.id: s for s in (await db.execute(select(Sample).where(Sample.id.in_(ids)))).scalars()
             if can_view(user, s)}
    missing = [i for i in ids if i not in found]
    if missing:
        raise HTTPException(status_code=404, detail=f"No sample with id {', '.join(map(str, missing))}")
    if len(ids) > MAX_SAMPLES:
        raise HTTPException(status_code=400, detail=f"At most {MAX_SAMPLES} samples on one manifesto")
    query = [("ids", i) for i in ids] + ([("title", title)] if title else [])
    return {"url": f"{_base()}/samples/sleeve?{urlencode(query)}",
            "samples": [{"id": i, "code": found[i].code, "label": found[i].label} for i in ids]}


# ── Import ───────────────────────────────────────────────────────────────────

@router.get("/import/guide", response_class=PlainTextResponse)
async def import_guide(db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples"))):
    """How to write the import files, with this logbook's types, parameter keys and substrates."""
    return PlainTextResponse(await guide(db, user), media_type="text/markdown; charset=utf-8")


def _report(report) -> dict:
    return {
        "errors": report.errors, "warnings": report.warnings,
        "samples": report.samples, "count": report.count,
        "updates": [{
            "code": d.sample.code, "label": d.sample.label, "key": d.key, "matched_by_label": d.by_label,
            "changes": [{"id": c.id, "what": c.what, "old": c.old, "new": c.new, "kind": c.kind,
                         "ticked": c.ticked} for c in d.changes()],
        } for d in report.updates],
        "changed": report.changed,
    }


def _token_prefix(user: User) -> str:
    return f"api{user.id}x"


@router.post("/import/check")
async def check_import(request: Request, files: list[UploadFile | str] = File([]), update: bool = Form(True),
                       new: list[str] = Form([]), db: AsyncSession = Depends(get_db),
                       user: User = Depends(scope("samples", "write"))):
    """A dry run: what the files would create or change, nothing saved. Samples already here
    are compared (`update`, on by default); keys in `new` ("f0"…) are made as new samples
    instead. Returns a `token` to import with, if nothing is wrong. Keep the upload for a day."""
    files = chosen_files(files)
    if not files:
        raise HTTPException(status_code=400, detail="Send one or more .json or .zip files as 'files'.")
    token, folder = await import_routes._keep(files, prefix=_token_prefix(user))
    try:
        report = await run_import(db, user, import_routes._bundle(folder), dry_run=True, tr=_tr, update=update,
                                  new=set(new))
    except Problem as exc:
        await db.rollback()
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(status_code=400, detail=_tr(exc.text, **exc.values))
    result = _report(report)
    await db.rollback()
    ok = not report.errors and bool(report.samples or report.changes)
    if not ok:
        shutil.rmtree(folder, ignore_errors=True)
    return {"ok": ok, "token": token if ok else None, **result}


@router.post("/import/{token}")
async def do_import(request: Request, token: str, update: bool = Form(True), change: list[str] = Form([]),
                    new: list[str] = Form([]), db: AsyncSession = Depends(get_db),
                    user: User = Depends(scope("samples", "write"))):
    """Import a checked upload. `change` lists the ids of the changes to make to samples
    already here (from the check; none ticked, none made); `new` as for the check."""
    folder = import_routes._folder(token)
    if not token.startswith(_token_prefix(user)) or not folder.is_dir():
        raise HTTPException(status_code=404, detail="That upload has expired or was already imported; check the files again.")
    try:
        report = await run_import(db, user, import_routes._bundle(folder), dry_run=False, tr=_tr, update=update,
                                  ticked=set(change), new=set(new))
    except Problem as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail=_tr(exc.text, **exc.values))
    if report.errors:   # something changed since the check
        result = _report(report)
        await db.rollback()
        return {"ok": False, **result}
    result = _report(report)
    await import_routes.finish_import(request, db, user, report, folder, _tr, note=via_api(request))
    return {"ok": True, **result}


def _update_prefix(user: User, sample: Sample) -> str:
    return f"api{user.id}u{sample.id}x"   # not an import's token, nor another sample's


@router.post("/samples/{sample_id}/update/check")
async def check_update(sample_id: int, files: list[UploadFile | str] = File([]), db: AsyncSession = Depends(get_db),
                       user: User = Depends(scope("samples", "write"))):
    """Compare this sample with a file of it (`files`, .json or .zip, as for the import), as its page's "Update from
    a file" does, whatever ID or label the file gives; nothing is saved. Returns the changes with their ids and a
    `token` to make them with, kept for a day. A piece is updated with the file of the sample it was cut from."""
    sample = await _one(db, sample_id, user, "edit")
    if sample.cut_step_id:
        raise HTTPException(status_code=400, detail="A piece is updated with the file of the sample it was cut from.")
    files = chosen_files(files)
    if not files:
        raise HTTPException(status_code=400, detail="Send one or more .json or .zip files as 'files'.")
    token, folder = await import_routes._keep(files, prefix=_update_prefix(user, sample))
    try:
        report = await run_update(db, user, import_routes._bundle(folder), sample, dry_run=True, tr=_tr)
    except Problem as exc:
        await db.rollback()
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(status_code=400, detail=_tr(exc.text, **exc.values))
    result = _report(report)
    ok = not report.errors and bool(report.changes)
    await db.rollback()
    if not ok:
        shutil.rmtree(folder, ignore_errors=True)
    return {"ok": ok, "token": token if ok else None, **result}


@router.post("/samples/{sample_id}/update/{token}")
async def do_update(sample_id: int, token: str, change: list[str] = Form([]), db: AsyncSession = Depends(get_db),
                    user: User = Depends(scope("samples", "write"))):
    """Make the changes of a checked file: `change`, the ids of those to make (at least one)."""
    sample = await _one(db, sample_id, user, "edit")
    folder = import_routes._folder(token)
    if not token.startswith(_update_prefix(user, sample)) or not folder.is_dir():
        raise HTTPException(status_code=404, detail="That upload has expired or was already used; check the file again.")
    if not change:
        raise HTTPException(status_code=400, detail="Send the ids of the changes to make as 'change'.")
    try:
        report = await run_update(db, user, import_routes._bundle(folder), sample, dry_run=False, tr=_tr, ticked=set(change))
    except Problem as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail=_tr(exc.text, **exc.values))
    result = _report(report)
    if report.errors:   # something changed since the check
        await db.rollback()
        return {"ok": False, **result}
    await db.commit()
    shutil.rmtree(folder, ignore_errors=True)
    return {"ok": True, **result}


@router.post("/samples/{sample_id}/request-access")
async def request_access(request: Request, sample_id: int, level: str = Form("view"), message: str = Form(""),
                         db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples", "write"))):
    """Ask the owner of a sample for access to it: `level` view or edit, with a `message`. The owner (or a coordinator
    of their team) decides, and is e-mailed. A request still waiting gets the new message; 409 if you have that access."""
    if level not in ("view", "edit"):
        raise HTTPException(status_code=400, detail="level is view or edit")
    sample = await _one(db, sample_id, user, "summary")
    if (can_edit if level == "edit" else can_view)(user, sample):
        raise HTTPException(status_code=409, detail="You already have that access.")
    if sample.owner is None:
        raise HTTPException(status_code=409, detail="A team's sample has no owner to ask: ask someone in the team.")
    req = await approvals.ask_access(db, user, sample, level, message)
    await db.refresh(req, ["sample", "user"])
    await approvals.tell_owner_of_request(request, req)
    return {"ok": True, "id": req.id, "level": req.level, "sample": sample.code, "asked": _person(sample.owner)}


# ── Approvals ────────────────────────────────────────────────────────────────

@router.get("/approvals")
async def approvals_inbox(db: AsyncSession = Depends(get_db), user: User = Depends(scope("approvals"))):
    """Entries proposed by teammates and requests for access, waiting for a decision."""
    entries, requests = await approvals.to_decide(db, user)
    out = []
    for kind, entry, sample in entries:
        proposer = await db.get(User, entry.proposed_by_id) if entry.proposed_by_id else None
        out.append({"kind": kind, "id": entry.id, "type": await approvals.type_name(db, kind, entry),
                    "sample": {"id": sample.id, "code": sample.code, "label": sample.label},
                    "proposed_by": _person(proposer), "proposed_at": entry.proposed_at,
                    "performed_at": entry.performed_at, "parameters": entry.parameters, "notes": entry.notes})
    return {
        "entries": out,
        "requests": [{"id": r.id, "level": r.level, "message": r.message, "created_at": r.created_at,
                      "user": _person(r.user),
                      "sample": {"id": r.sample.id, "code": r.sample.code, "label": r.sample.label,
                                 "owner": _person(r.sample.owner)}} for r in requests],
        # Requests for parts of the logbook (backend/access.py), for admins and the person's coordinators
        "area_requests": [{"id": r.id, "areas": r.area_list, "message": r.message, "created_at": r.created_at,
                           "user": _person(r.user), "has": r.user.areas}
                          for r in await access.to_decide(db, user)],
    }


@router.post("/approvals/entries/{kind}/{entry_id}/approve")
async def approve_entry(request: Request, kind: str, entry_id: int, db: AsyncSession = Depends(get_db),
                        user: User = Depends(scope("approvals", "write"))):
    """Approve a proposed entry (`kind` step or analysis, `entry_id` its id, from /approvals): it joins the
    sample's timeline and its author is told."""
    name, sample, proposer = await approvals.approve_entry(db, user, kind, entry_id, note=via_api(request))
    await approvals.tell_decision(request, proposer, user, sample, name, True)
    return {"ok": True, "approved": name, "sample": sample.code}


@router.post("/approvals/entries/{kind}/{entry_id}/reject")
async def reject_entry(request: Request, kind: str, entry_id: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(scope("approvals", "write"))):
    """Decline a proposed entry: it is deleted, with its files, and its author is told. Its author can
    withdraw it this way too."""
    name, sample, proposer, is_author = await approvals.reject_entry(db, user, kind, entry_id, note=via_api(request))
    if not is_author:
        await approvals.tell_decision(request, proposer, user, sample, name, False)
    return {"ok": True, "declined": name, "sample": sample.code}


@router.post("/approvals/requests/{request_id}/approve")
async def approve_request(request: Request, request_id: int, db: AsyncSession = Depends(get_db),
                          user: User = Depends(scope("approvals", "write"))):
    """Give the person the view or edit access to a sample they asked for; they are told."""
    req = await approvals.approve_request(db, user, request_id, note=via_api(request))
    what = "edit access" if req.level == "edit" else "view access"
    await approvals.tell_decision(request, req.user, user, req.sample, what, True)
    return {"ok": True, "user": req.user.username, "level": req.level, "sample": req.sample.code}


@router.post("/approvals/requests/{request_id}/deny")
async def deny_request(request: Request, request_id: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(scope("approvals", "write"))):
    """Refuse a request for access to a sample; the person is told."""
    req, _ = await approvals.deny_request(db, user, request_id, note=via_api(request), allow_requester=False)
    what = "edit access" if req.level == "edit" else "view access"
    await approvals.tell_decision(request, req.user, user, req.sample, what, False)
    return {"ok": True, "user": req.user.username, "level": req.level, "sample": req.sample.code}


@router.post("/approvals/access/{request_id}/approve")
async def approve_area_request(request: Request, request_id: int, note: str = Form(""),
                               db: AsyncSession = Depends(get_db), user: User = Depends(scope("approvals", "write"))):
    """Give someone the parts of the logbook they asked for; `note` is shown to them."""
    req = await access.decide(db, user, request_id, True, note, log_note=via_api(request))
    await access.tell_requester(request, req, user)
    return {"ok": True, "user": req.user.username, "areas": req.user.areas}


@router.post("/approvals/access/{request_id}/deny")
async def deny_area_request(request: Request, request_id: int, note: str = Form(""),
                            db: AsyncSession = Depends(get_db), user: User = Depends(scope("approvals", "write"))):
    """Refuse a request for parts of the logbook; `note` is shown to the person."""
    req = await access.decide(db, user, request_id, False, note, log_note=via_api(request))
    await access.tell_requester(request, req, user)
    return {"ok": True, "user": req.user.username, "areas": req.user.areas}


# ── Opportunities ────────────────────────────────────────────────────────────

def _opportunity(o: Opportunity, mark=None, recs=None) -> dict:
    """`mark`: the caller's OpportunityMark (read, starred); `recs`: the recommendations of it to them."""
    out = {"id": o.id, "title": o.title, "kind": o.kind, "organiser": o.organiser, "url": o.url,
           "deadline": o.deadline, "starts_on": o.starts_on, "ends_on": o.ends_on, "location": o.location,
           "funding": o.funding, "description": o.description, "tags": o.tag_list,
           "audience": o.audience_list, "fields": o.field_list, "status": o.status,
           "from_newsletter": o.from_newsletter, "source": o.source.name if o.source else None,
           "created_at": o.created_at}
    if o.status == "published":
        out |= {"read": bool(mark and mark.read_at), "starred": bool(mark and mark.starred),
                "recommended_by": [{"name": r.from_user.display_name if r.from_user else None,
                                    "team": r.team.name if r.team else None, "note": r.note} for r in recs or ()]}
    return out


@router.get("/opportunities")
async def list_opportunities(status: str = "pending", show: str = "all", db: AsyncSession = Depends(get_db),
                             user: User = Depends(scope("opportunities"))):
    """Opportunities by status: pending (the review queue), published or dismissed. Someone who isn't
    a reviewer sees the published ones, and of the others only those they added. Published ones say
    whether the caller has `read` / `starred` them and who `recommended_by`; `show` picks among them as
    the page does: `new` (open, not read), `starred`, `recommended` (to the caller, not yet "got"), `all`."""
    if status not in ("pending", "published", "dismissed"):
        raise HTTPException(status_code=400, detail="status is pending, published or dismissed")
    if show not in ("new", "starred", "recommended", "all"):
        raise HTTPException(status_code=400, detail="show is new, starred, recommended or all")
    query = select(Opportunity).where(Opportunity.status == status)
    if status != "published" and not user.can_review_opportunities:
        query = query.where(Opportunity.added_by_id == user.id)
    found = (await db.execute(query.order_by(Opportunity.id.desc()))).scalars().all()
    marks = await opps.marks_for(db, user)
    recs: dict[int, list] = {}
    for r in await opps.recommended_to(db, user):
        recs.setdefault(r.opportunity_id, []).append(r)
    today = date.today()
    if status == "published" and show == "new":
        found = [o for o in found if not (marks.get(o.id) and marks[o.id].read_at) and not opps.is_closed(o, today)]
    elif status == "published" and show == "starred":
        found = [o for o in found if marks.get(o.id) and marks[o.id].starred]
    elif status == "published" and show == "recommended":
        found = [o for o in found if o.id in recs]
    return {"opportunities": [_opportunity(o, marks.get(o.id), recs.get(o.id)) for o in found]}


def _ids(text: str) -> list[int]:
    try:
        return [int(x) for x in str(text or "").replace(" ", "").split(",") if x]
    except ValueError:
        raise HTTPException(status_code=400, detail="ids are numbers, comma-separated")


@router.get("/opportunities/similar")
async def similar_opportunities(title: str = "", organiser: str = "", url: str = "", exclude: int | None = None,
                                db: AsyncSession = Depends(get_db), user: User = Depends(scope("opportunities"))):
    """What is already here that a new opportunity may repeat, as beside the form: `same_link`, `alike` (similar titles)
    and `from_them` (the organiser's latest). Look before adding one; `exclude`: the id of the one being changed."""
    found = await opps.similar(db, user, title=title.strip(), organiser=organiser.strip(), url=url.strip(), exclude_id=exclude)
    return {k: [{"id": o.id, "title": o.title, "organiser": o.organiser, "url": o.url, "status": o.status,
                 "deadline": o.deadline, "starts_on": o.starts_on} for o in found[k]]
            for k in ("same_link", "alike", "from_them")}


def _digest(user: User) -> dict:
    return {"on": user.opportunity_digest, "fields": [k for k in (user.digest_fields or "").split(",") if k],
            "audience": [k for k in (user.digest_audience or "").split(",") if k], "email": user.email}


@router.get("/digest")
async def get_digest(user: User = Depends(scope("opportunities"))):
    """The key owner's weekly e-mail of new opportunities: whether it is `on`, and the `fields` and `audience` it
    brings (none: all)."""
    return _digest(user)


@router.post("/digest")
async def set_digest(on: bool | None = Form(None), fields: str | None = Form(None), audience: str | None = Form(None),
                     db: AsyncSession = Depends(get_db), user: User = Depends(scope("opportunities", "write"))):
    """Turn the key owner's weekly e-mail `on` or off, and choose its `fields` and `audience` (comma-separated keys;
    empty: all). It needs an e-mail address on their profile."""
    if fields is not None:
        user.digest_fields = _keys(fields, OPPORTUNITY_FIELDS, "fields")
    if audience is not None:
        user.digest_audience = _keys(audience, OPPORTUNITY_AUDIENCES, "audience")
    if on is not None:
        user.opportunity_digest = on
    await db.commit()
    return _digest(user)


@router.post("/opportunities/read")
async def read_opportunities(request: Request, db: AsyncSession = Depends(get_db),
                             user: User = Depends(scope("opportunities", "write"))):
    """Mark published opportunities read for the caller (`ids`, comma-separated), as "Mark these as
    read" on the page; `read=false` makes them unread again."""
    form = await request.form()
    n = await opps.set_read(db, user, _ids(form.get("ids")), read=str(form.get("read") or "true").lower() != "false")
    await db.commit()
    return {"ok": True, "marked": n}


def _keys(text: str, allowed: dict, name: str) -> str | None:
    given = [x.strip() for x in text.split(",") if x.strip()]
    if unknown := [x for x in given if x not in allowed]:
        raise HTTPException(status_code=400, detail=f"Unknown {name}: {', '.join(unknown)}. One or more of: {', '.join(allowed)}")
    return opportunity_routes.clean_keys(given, allowed)


OPPORTUNITY_TEXT = ("title", "organiser", "url", "location", "funding", "description", "tags",
                    "deadline", "starts_on", "ends_on")


@router.post("/opportunities")
async def add_opportunity(request: Request, db: AsyncSession = Depends(get_db),
                          user: User = Depends(scope("opportunities", "write"))):
    """A new opportunity, as one is added on the page: `title` (needed), `url`, `kind`
    (default other), `organiser`, `deadline`, `starts_on`, `ends_on` (YYYY-MM-DD),
    `location`, `funding`, `description` (Markdown), `audience` and `fields` (comma-separated keys), `tags`.
    A reviewer's is published at once unless `publish=false`; anyone else's waits for review. A link already here is refused
    (409) unless `duplicate_ok=true`."""
    form = await request.form()
    kind = str(form.get("kind") or "other")
    if kind not in OPPORTUNITY_KINDS:
        raise HTTPException(status_code=400, detail=f"kind is one of: {', '.join(OPPORTUNITY_KINDS)}")
    keys = {name: (_keys(str(form.get(name) or ""), allowed, name) or "").split(",")
            for name, allowed in (("audience", OPPORTUNITY_AUDIENCES), ("fields", OPPORTUNITY_FIELDS))}
    values = MultiDict([(k, str(form.get(k) or "")) for k in OPPORTUNITY_TEXT] + [("kind", kind)]
                       + [(name, k) for name, ks in keys.items() for k in ks if k])
    o = Opportunity(added_by_id=user.id)
    _, error = opportunity_routes._read(values, request, o, tr=_tr)
    if error:
        raise HTTPException(status_code=400, detail=error)
    if str(form.get("duplicate_ok") or "").lower() != "true" and (taken := await opps.link_taken(db, o.url)):
        raise HTTPException(status_code=409, detail=f"This link is already here: {taken.title} (id {taken.id}).")
    db.add(o)
    if user.can_review_opportunities and str(form.get("publish") or "true").lower() != "false":
        opportunity_routes._publish(db, user, o, note=via_api(request))
    await db.commit()
    await db.refresh(o)
    return _opportunity(o)


@router.post("/opportunities/{opportunity_id}")
async def edit_opportunity(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                           user: User = Depends(scope("opportunities", "write"))):
    """Change what is sent, as on the form: `title`, `url`, `kind`,
    `organiser`, `deadline` / `starts_on` / `ends_on` (YYYY-MM-DD), `location`, `funding`,
    `description` (Markdown), `audience` and `fields` (comma-separated keys: several may apply),
    `tags` (comma-separated). Each one sent replaces what was there (empty clears it, but a title
    is needed); what isn't sent stays. A link another opportunity has is refused (409) unless
    `duplicate_ok=true`. Reviewers can change any; others only their own while it waits for review."""
    o = await opportunity_routes._get(db, opportunity_id)
    if not opportunity_routes.can_edit(user, o):
        raise HTTPException(status_code=403, detail="Only the reviewers, or whoever added it while it waits, can change it.")
    form = await request.form()
    values = opportunity_routes._values(o)
    values.update({k: str(form[k]) for k in OPPORTUNITY_TEXT if k in form})
    if "kind" in form:
        if form["kind"] not in OPPORTUNITY_KINDS:
            raise HTTPException(status_code=400, detail=f"kind is one of: {', '.join(OPPORTUNITY_KINDS)}")
        values["kind"] = str(form["kind"])
    for name, allowed in (("audience", OPPORTUNITY_AUDIENCES), ("fields", OPPORTUNITY_FIELDS)):
        if name in form:
            values[name] = [k for k in (_keys(str(form[name]), allowed, name) or "").split(",") if k]
    lists = {name: values.pop(name) for name in ("audience", "fields")}
    old_url = o.url
    _, error = opportunity_routes._read(
        MultiDict(list(values.items()) + [(name, k) for name, ks in lists.items() for k in ks]), request, o, tr=_tr)
    if error:
        await db.rollback()
        raise HTTPException(status_code=400, detail=error)
    if (o.url != old_url and str(form.get("duplicate_ok") or "").lower() != "true"
            and (taken := await opps.link_taken(db, o.url, exclude_id=o.id))):
        detail = f"This link is already here: {taken.title} (id {taken.id})."
        await db.rollback()
        raise HTTPException(status_code=409, detail=detail)
    await db.commit()
    await db.refresh(o)
    return _opportunity(o)


@router.post("/opportunities/{opportunity_id}/publish")
async def publish_opportunity(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                              user: User = Depends(scope("opportunities", "write"))):
    """Publish it (reviewers only)."""
    _reviewer(user)
    o = await opportunity_routes._get(db, opportunity_id)
    if o.from_newsletter:
        raise HTTPException(status_code=400, detail="A newsletter isn't published as it is: make opportunities from it.")
    opportunity_routes._publish(db, user, o, note=via_api(request))
    await db.commit()
    return {"ok": True, "published": o.title}


@router.post("/opportunities/{opportunity_id}/dismiss")
async def dismiss_opportunity(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                              user: User = Depends(scope("opportunities", "write"))):
    """Dismiss it (reviewers only)."""
    _reviewer(user)
    o = await opportunity_routes._get(db, opportunity_id)
    opportunity_routes._dismiss(db, user, o, note=via_api(request))
    await db.commit()
    return {"ok": True, "dismissed": o.title}


async def _published_opportunity(db: AsyncSession, opportunity_id: int) -> Opportunity:
    o = await opportunity_routes._get(db, opportunity_id)
    if o.status != "published":
        raise HTTPException(status_code=404, detail="Only published opportunities are read, starred or recommended.")
    return o


@router.post("/opportunities/{opportunity_id}/read")
async def read_opportunity(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                           user: User = Depends(scope("opportunities", "write"))):
    """Mark one read for the caller (`read=false`: unread again)."""
    form = await request.form()
    o = await _published_opportunity(db, opportunity_id)
    await opps.set_read(db, user, [o.id], read=str(form.get("read") or "true").lower() != "false")
    await db.commit()
    return {"ok": True, "read": str(form.get("read") or "true").lower() != "false"}


@router.post("/opportunities/{opportunity_id}/star")
async def star_opportunity(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                           user: User = Depends(scope("opportunities", "write"))):
    """Star it for the caller (`starred=false` takes the star off; not sent: the other way round)."""
    form = await request.form()
    o = await _published_opportunity(db, opportunity_id)
    given = form.get("starred")
    starred = await opps.set_star(db, user, o.id, None if given is None else str(given).lower() != "false")
    await db.commit()
    return {"ok": True, "starred": starred}


@router.post("/opportunities/{opportunity_id}/seen")
async def seen_opportunity(opportunity_id: int, db: AsyncSession = Depends(get_db),
                           user: User = Depends(scope("opportunities", "write"))):
    """"Got it" on one recommended to the caller: no longer pinned, and read."""
    o = await _published_opportunity(db, opportunity_id)
    n = await opps.seen(db, user, o.id)
    await opps.set_read(db, user, [o.id])
    await db.commit()
    return {"ok": True, "recommendations": n}


@router.post("/opportunities/{opportunity_id}/recommend")
async def recommend_opportunity(opportunity_id: int, db: AsyncSession = Depends(get_db),
                                user: User = Depends(scope("opportunities", "write")),
                                users: str = Form(""), teams: str = Form(""), note: str = Form("")):
    """Recommend it, as on the page: to people (`users`, user ids) and teams (`teams`, team ids), both
    comma-separated, with a `note`. Pinned on their list and e-mailed; not to the caller, nor to someone
    it already waits for, nor to people without Opportunities. Returns who got it."""
    o = await _published_opportunity(db, opportunity_id)
    user_ids, team_ids = _ids(users), _ids(teams)
    if not user_ids and not team_ids:
        raise HTTPException(status_code=400, detail="Give users and/or teams (ids, comma-separated).")
    got = await opps.recommend(db, user, o, user_ids, team_ids, note)
    await db.commit()
    await opportunity_routes.send_recommendations(user, o, got, note.strip() or None)
    return {"ok": True, "recommended_to": [{"id": u.id, "name": u.display_name} for u in got]}


def _reviewer(user: User) -> None:
    if not user.can_review_opportunities:
        raise HTTPException(status_code=403, detail="Only the opportunity reviewers can do this.")


def _opportunity_source(source: OpportunitySource, published: int = 0) -> dict:
    return {"id": source.id, "name": source.name, "kind": source.kind, "url": source.url,
            "keywords": source.keyword_list, "active": source.active, "last_checked_at": source.last_checked_at,
            "last_error": source.last_error, "published": published}


@router.get("/opportunity-sources")
async def list_opportunity_sources(db: AsyncSession = Depends(get_db), user: User = Depends(scope("admin"))):
    """Where the logbook looks for opportunities, with each one's last error and how many it found were published."""
    sources = (await db.execute(select(OpportunitySource).order_by(OpportunitySource.name))).scalars().all()
    published = dict((await db.execute(select(Opportunity.source_id, func.count())
                                       .where(Opportunity.status == "published").group_by(Opportunity.source_id))).all())
    return {"sources": [_opportunity_source(x, published.get(x.id, 0)) for x in sources]}


@router.post("/opportunity-sources/{source_id}")
async def set_opportunity_source(request: Request, source_id: int, active: bool = Form(...),
                                 db: AsyncSession = Depends(get_db), user: User = Depends(scope("admin", "write"))):
    """Turn a source off (`active=false`: no longer checked, what it found stays) or back on."""
    source = await opportunity_routes._source(db, source_id)
    if source.active != active:
        source.active = active
        log_activity(db, user, "opportunity_source_on" if active else "opportunity_source_off", source.name[:200],
                     detail=via_api(request))
    await db.commit()
    return _opportunity_source(source)


# ── People and teams ─────────────────────────────────────────────────────────

async def _find_user(db: AsyncSession, ref: str) -> User:
    """A user by id or username (any case)."""
    ref = (ref or "").strip()
    user = (await db.get(User, int(ref)) if ref.isdigit() else
            (await db.execute(select(User).where(func.lower(User.username) == ref.lower()))).scalar_one_or_none())
    if user is None:
        raise HTTPException(status_code=404, detail=f"No user {ref or '?'} (give an id or a username)")
    return user


async def _find_team(db: AsyncSession, ref: str) -> Team:
    """A team by id or name (any case)."""
    ref = (ref or "").strip()
    team = (await db.get(Team, int(ref)) if ref.isdigit() else
            (await db.execute(select(Team).where(func.lower(Team.name) == ref.lower()))).scalar_one_or_none())
    if team is None:
        raise HTTPException(status_code=404, detail=f"No team {ref or '?'} (give an id or a name)")
    return team


def _team(team: Team | None) -> dict | None:
    return {"id": team.id, "name": team.name} if team else None


@router.get("/users")
async def list_users(db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples"))):
    """Everyone with an account (to share with, hand over to, name as performer): initials (the start of
    their sample IDs; none: no samples of their own), teams. Only admins also get e-mails and who is admin."""
    users = (await db.execute(select(User).options(selectinload(User.memberships).selectinload(TeamMember.team))
                              .order_by(User.username))).scalars().all()
    return {"users": [_person(u) | {"initials": u.initials,
                                    "teams": [_team(m.team) | {"coordinator": m.is_coordinator} for m in u.memberships]}
                      | ({"email": u.email, "is_admin": u.is_admin} if user.is_admin else {})
                      for u in users]}


@router.get("/teams")
async def list_teams(db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples"))):
    """The teams with their members and coordinators, and the ID prefix of samples the team owns."""
    teams = (await db.execute(select(Team).options(selectinload(Team.members)).order_by(Team.name))).scalars().all()
    return {"teams": [_team(t) | {"id_prefix": team_prefix(t),
                                  "members": [_person(m.user) | {"coordinator": m.is_coordinator} for m in t.members]}
                      for t in teams]}


# ── Owner, ID, visibility and shares of a sample ─────────────────────────────

def _access(s: Sample) -> dict:
    return {"id": s.id, "code": s.code, "owner": _person(s.owner), "team": _team(s.owner_team),
            "visibility": s.visibility,
            "shares": [{"user": _person(sh.user), "access": "edit" if sh.can_edit else "view"} for sh in s.shares],
            # given by someone who isn't an admin: waiting for the owner to confirm
            "waiting_for_confirmation_from": _person(s.owner) if s.requested_by_id else None}


async def _tell_recoded(admin: User, sample: Sample, old: str, codes: dict[str, str]) -> list[str]:
    """E-mail the owner about the new ID, as the page does; what went wrong, if anything."""
    owner = sample.owner
    if not owner or owner.id == admin.id or not settings.SMTP_PASSWORD:
        return []
    if not owner.email:
        return [f"{owner.display_name} has no email address, so tell them about the new ID."]
    try:
        await send_recoded_email(owner.email, admin.display_name, sample, old, codes)
    except Exception as exc:
        return [f"Couldn't email {owner.display_name} ({exc}); tell them about the new ID."]
    return []


async def _recode(request: Request, db: AsyncSession, admin: User, sample: Sample, new_code: str) -> dict:
    old = sample.code
    try:
        change = await recode.change(db, sample, new_code)
    except recode.RecodeError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    log_activity(db, admin, "sample_id", new_code, sample.owner_id, via_api(request, f"{old} → {new_code}"))
    await db.commit()
    return {"old": old, "new": new_code, "renamed": change.codes,
            "warnings": await _tell_recoded(admin, sample, old, change.codes)}


def _year(code: str | None) -> int | None:
    parts = (code or "").split("-")
    return int(parts[1]) if len(parts) >= 3 and parts[1].isdigit() else None


@router.get("/samples/{sample_id}/access")
async def sample_access(sample_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples"))):
    """Who owns the sample (a person or a team), its visibility and who it is shared with."""
    return _access(await _one(db, sample_id, user))


@router.post("/samples/{sample_id}/owner")
async def hand_over(request: Request, sample_id: int, user: str = Form(""), team: str = Form(""),
                    pieces: bool = Form(False), new_id: bool = Form(False, alias="recode"),
                    db: AsyncSession = Depends(get_db), admin: User = Depends(scope("samples", "write"))):
    """Give the sample to `user` (id or username) or to `team` (id or name), as the sample page does: an
    admin's goes at once and is logged; an owner's (or a team member's, for a team's sample) waits for the
    new owner to confirm, and they keep edit access meanwhile; a coordinator of the owner's team can give
    it to someone in their team, at once. Only admins give samples to a team, hand over pieces with it
    (`pieces=true`) or give it a new ID (`recode=true`: under the new owner's initials, or the team's
    prefix, same year; the old one stays reserved, and the pieces follow, ABC-2026-004-A)."""
    if bool(user.strip()) == bool(team.strip()):
        raise HTTPException(status_code=400, detail="Give the new owner as user (an id or username) or as team (an id or name).")
    sample = await _one(db, sample_id, admin, "owner")
    new_user = await _find_user(db, user) if user.strip() else None
    new_team = await _find_team(db, team) if team.strip() else None
    if not admin.is_admin:
        if new_team is not None or pieces or new_id:
            need_admin(admin)
        was_owner = sample.owner_id == admin.id or in_owner_team(admin, sample)
        team_admin = is_coordinator_of(admin, sample)
        if not (was_owner or (team_admin and coordinates_user(admin, new_user))):
            raise HTTPException(status_code=403, detail="You can't give this sample to them.")
        if new_user.id == sample.owner_id:
            raise HTTPException(status_code=400, detail=f"{new_user.display_name} already owns {sample.title}.")
        before = sample.researcher or "—"
        direct = team_admin and not was_owner
        pending = _hand_over(sample, new_user.id, admin.id, direct)
        if direct:
            log_activity(db, admin, "sample_owner", sample.title, new_user,
                         via_api(request, f"{before} → {new_user.display_name}"))
        await db.commit()
        if pending:
            await _ask_to_confirm(request, admin.display_name, new_user.display_name, new_user.email, [sample])
        await db.refresh(sample)
        return {"samples": [_access(sample)], "recoded": None, "waiting_for_confirmation": pending}
    name = new_user.display_name if new_user else f"the {new_team.name} team"
    new_code = None
    if new_id:
        prefix = new_user.initials if new_user else team_prefix(new_team)
        if not prefix:
            raise HTTPException(status_code=400, detail=(
                f"{name} has no initials for sample IDs" if new_user else
                f"The team name {new_team.name} can't be used for sample IDs (it needs 2 to 6 letters or digits)"))
        new_code = await next_code(db, prefix, _year(sample.code))
        try:
            await recode.plan(db, sample, new_code)   # can it be done? checked before anything changes
        except recode.RecodeError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    moved = [sample] + (await pieces_of(db, sample.id) if pieces else [])
    for s in moved:
        before = s.researcher or "—"
        if new_user:
            _hand_over(s, new_user.id, admin.id, True)
        else:
            s.owner_id, s.owner_team_id, s.requested_by_id = None, new_team.id, None
        log_activity(db, admin, "sample_owner", s.title, new_user, via_api(request, f"{before} → {name}"))
    await db.commit()
    recoded = await _recode(request, db, admin, sample, new_code) if new_code else None
    for s in moved:
        await db.refresh(s)
    return {"samples": [_access(s) for s in moved], "recoded": recoded, "waiting_for_confirmation": False}


@router.post("/samples/{sample_id}/recode")
async def recode_sample(request: Request, sample_id: int, code: str = Form(""), prefix: str = Form(""),
                        db: AsyncSession = Depends(get_db), admin: User = Depends(scope("admin", "write"))):
    """A new ID: `code` as given (ABC-2026-012), or the next free number under `prefix` (a person's
    initials, a project's code or a team's prefix) in the sample's year. Its pieces and folders follow;
    the old ID stays reserved. A piece can't be recoded on its own (recode the sample it was cut from)."""
    sample = await _one(db, sample_id, admin)
    code, prefix = code.strip().upper(), prefix.strip().upper()
    if bool(code) == bool(prefix):
        raise HTTPException(status_code=400, detail="Give the new ID as code, or a prefix to number it under.")
    if prefix and not re.fullmatch(r"[A-Z0-9]{2,6}", prefix):
        raise HTTPException(status_code=400, detail="A prefix is 2 to 6 capital letters or digits.")
    return await _recode(request, db, admin, sample, code or await next_code(db, prefix, _year(sample.code)))


@router.post("/samples/{sample_id}/visibility")
async def set_visibility(request: Request, sample_id: int, visibility: str = Form(...),
                         db: AsyncSession = Depends(get_db), admin: User = Depends(scope("samples", "write"))):
    """personal, team or public (its owner, a coordinator of the owner's team, an admin)."""
    if visibility not in VISIBILITY:
        raise HTTPException(status_code=400, detail=f"visibility is one of: {', '.join(VISIBILITY)}")
    sample = await _one(db, sample_id, admin, "owner")
    if sample.visibility != visibility:
        log_activity(db, admin, "sample_visibility", sample.title, sample.owner_id,
                     via_api(request, f"{sample.visibility} → {visibility}"))
        sample.visibility = visibility
        await db.commit()
    return _access(sample)


@router.post("/samples/{sample_id}/shares")
async def share_sample(request: Request, sample_id: int, user: str = Form(...), access: str = Form("view"),
                       db: AsyncSession = Depends(get_db), admin: User = Depends(scope("samples", "write"))):
    """Share it with `user` (id or username), `access` view or edit (replacing what they had); as its page,
    for its owner, a coordinator of the owner's team, an admin."""
    if access not in ("view", "edit"):
        raise HTTPException(status_code=400, detail="access is view or edit")
    sample = await _one(db, sample_id, admin, "owner")
    target = await _find_user(db, user)
    if target.id == sample.owner_id:
        raise HTTPException(status_code=400, detail=f"{target.display_name} owns {sample.title}.")
    _set_share(sample, target.id, access == "edit")
    log_activity(db, admin, "share_set", sample.title, sample.owner_id, via_api(request, f"{target.display_name}: {access}"))
    await db.commit()
    await db.refresh(sample)
    return _access(sample)


@router.post("/samples/{sample_id}/shares/{user}/delete")
async def unshare_sample(request: Request, sample_id: int, user: str, db: AsyncSession = Depends(get_db),
                         admin: User = Depends(scope("samples", "write"))):
    """Stop sharing it with `user` (id or username)."""
    sample = await _one(db, sample_id, admin, "owner")
    target = await _find_user(db, user)
    share = next((sh for sh in sample.shares if sh.user_id == target.id), None)
    if share is None:
        raise HTTPException(status_code=404, detail=f"{sample.title} isn't shared with {target.display_name}.")
    log_activity(db, admin, "share_removed", sample.title, sample.owner_id, via_api(request, target.display_name))
    sample.shares.remove(share)
    await db.commit()
    return _access(sample)


# ── The activity log ─────────────────────────────────────────────────────────

@router.get("/activity")
async def activity(action: str = "", target: str = "", actor: str = "", since: str = "", until: str = "",
                   limit: int = Query(100, ge=1, le=1000), db: AsyncSession = Depends(get_db),
                   user: User = Depends(scope("admin"))):
    """The activity log, newest first: `action` (a key, e.g. sample_owner), `target` (text in it, e.g. a
    sample ID), `actor` (id or username), `since` / `until` (YYYY-MM-DD, both days included)."""
    query = select(ActivityLog)
    if action:
        if action not in ACTIONS:
            raise HTTPException(status_code=400, detail=f"Unknown action. One of: {', '.join(ACTIONS)}")
        query = query.where(ActivityLog.action == action)
    if target.strip():
        query = query.where(ActivityLog.target.ilike(f"%{target.strip()}%"))
    if actor.strip():
        query = query.where(ActivityLog.actor_id == (await _find_user(db, actor)).id)
    for name, text, after in (("since", since, False), ("until", until, True)):
        if text:
            try:
                day = date.fromisoformat(text)
            except ValueError:
                raise HTTPException(status_code=400, detail=f"{name} is a date as YYYY-MM-DD")
            query = query.where(ActivityLog.created_at < day + timedelta(days=1) if after else ActivityLog.created_at >= day)
    rows = (await db.execute(query.order_by(ActivityLog.id.desc()).limit(limit))).scalars().all()
    return {"entries": [{"id": e.id, "at": e.created_at, "actor": e.actor_name, "actor_id": e.actor_id,
                         "action": e.action, "what": ACTIONS.get(e.action, e.action), "target": e.target,
                         "subject_user_id": e.subject_user_id, "detail": e.detail} for e in rows]}


# ── Studies ──────────────────────────────────────────────────────────────────

async def _study(db: AsyncSession, study_id: int, user: User, need: str = "view") -> Study:
    """The study, 404 if there's none, 403 if `user` can't see it (need "view") or isn't a co-owner ("owner")."""
    return await load_study(db, study_id, user, need)


async def _study_record(db: AsyncSession, study_id: int) -> dict:
    [(_, document)] = await study_documents(db, [study_id])
    return document


def _study_fields(study: Study, title, description, repo_url, visibility, status) -> None:
    """Set the fields sent (None: not sent, kept)."""
    if title is not None:
        if not title.strip():
            raise HTTPException(status_code=400, detail="The study needs a title.")
        study.title = title.strip()[:200]
    if description is not None:
        study.description = description.strip() or None
    if repo_url is not None:
        study.repo_url = study_routes._repo_url(repo_url)
    if visibility is not None:
        if visibility not in VISIBILITY:
            raise HTTPException(status_code=400, detail=f"visibility is one of: {', '.join(VISIBILITY)}")
        study.visibility = visibility
    if status is not None:
        if status not in STUDY_STATUS:
            raise HTTPException(status_code=400, detail=f"status is one of: {', '.join(STUDY_STATUS)}")
        study.status = status


@router.get("/studies")
async def list_studies(db: AsyncSession = Depends(get_db), user: User = Depends(scope("studies"))):
    """The studies you can see: title, status, visibility, co-owners and samples (those you can see; the
    whole record at /studies/{id})."""
    studies = await visible_studies(db, user)
    return {"studies": [{"id": st.id, "title": st.title, "status": st.status, "visibility": st.visibility,
                         "owners": [_person(o.user) for o in st.owners],
                         "samples": [l.sample.code for l in st.sample_links
                                     if l.sample is not None and can_view(user, l.sample)]} for st in studies]}


@router.get("/studies/{study_id}")
async def get_study(study_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("studies"))):
    """The study's whole record: the same document as its study.json."""
    await _study(db, study_id, user)
    return await _study_record(db, study_id)


@router.post("/studies")
async def create_study(title: str = Form(...), description: str = Form(""), repo_url: str = Form(""),
                       visibility: str = Form("team"), status: str = Form("ongoing"), owners: str = Form(""),
                       db: AsyncSession = Depends(get_db), admin: User = Depends(scope("studies", "write"))):
    """A new study: only `title` is needed; `repo_url`: the address of its code, e.g. on GitHub;
    `owners`: its co-owners, comma-separated ids or usernames (none: the key's owner).
    Someone who isn't an admin is always one of them."""
    study = Study(created_by_id=admin.id)
    _study_fields(study, title, description, repo_url, visibility, status)
    people = [await _find_user(db, x) for x in owners.split(",") if x.strip()] or [admin]
    if not admin.is_admin and admin.id not in {p.id for p in people}:
        people.insert(0, admin)
    study.owners = [StudyOwner(user_id=uid) for uid in dict.fromkeys(p.id for p in people)]
    db.add(study)
    await db.commit()
    return await _study_record(db, study.id)


@router.post("/studies/{study_id}")
async def edit_study(study_id: int, title: str | None = Form(None), description: str | None = Form(None),
                     repo_url: str | None = Form(None), visibility: str | None = Form(None),
                     status: str | None = Form(None), db: AsyncSession = Depends(get_db),
                     user: User = Depends(scope("studies", "write"))):
    """Change what is sent (title, description, repo_url, visibility, status: todo / ongoing / concluded).
    Co-owners (and admins) only, as on the page."""
    study = await _study(db, study_id, user, "owner")
    _study_fields(study, title, description, repo_url, visibility, status)
    await db.commit()
    return await _study_record(db, study_id)


@router.post("/studies/{study_id}/delete")
async def delete_study(request: Request, study_id: int, confirm: str = Form(""), db: AsyncSession = Depends(get_db),
                       admin: User = Depends(scope("studies", "write", delete=True))):
    """Delete the study with its notes, references and files (its samples stay). Send confirm=<its id>."""
    study = await _study(db, study_id, admin, "owner")
    if confirm.strip() != str(study.id):
        raise HTTPException(status_code=400, detail=f"Send confirm={study.id} to delete the study '{study.title}'.")
    await study_routes.delete_study(request, study_id, db, admin)
    return {"ok": True, "deleted": study_id}


@router.post("/studies/{study_id}/samples")
async def add_study_samples(study_id: int, samples: str = Form(...), db: AsyncSession = Depends(get_db),
                            admin: User = Depends(scope("studies", "write"))):
    """Add samples, comma-separated ids or IDs (codes); those already in are skipped, those you can't see
    are not found. Co-owners only."""
    study = await _study(db, study_id, admin, "owner")
    taken = {l.sample_id for l in study.sample_links}
    added, already, missing = [], [], []
    for ref in (x.strip() for x in samples.split(",")):
        if not ref:
            continue
        sample = await db.get(Sample, int(ref)) if ref.isdigit() else await study_routes._sample_by_code(db, ref)
        if sample is None or not can_view(admin, sample):
            missing.append(ref)
        elif sample.id in taken:
            already.append(sample.title)
        else:
            study.sample_links.append(StudySample(sample_id=sample.id, added_by_id=admin.id))
            taken.add(sample.id)
            added.append(sample.title)
    await db.commit()
    return {"added": added, "already_in": already, "not_found": missing}


@router.post("/studies/{study_id}/samples/{sample_id}/delete")
async def remove_study_sample(study_id: int, sample_id: int, db: AsyncSession = Depends(get_db),
                              user: User = Depends(scope("studies", "write"))):
    """Take a sample out of the study (the sample stays). Co-owners only."""
    study = await _study(db, study_id, user, "owner")
    link = next((l for l in study.sample_links if l.sample_id == sample_id), None)
    if link is None:
        raise HTTPException(status_code=404, detail="That sample isn't in this study.")
    study.sample_links.remove(link)
    await db.commit()
    return {"ok": True}


@router.post("/studies/{study_id}/owners")
async def add_study_owner(study_id: int, user: str = Form(...), db: AsyncSession = Depends(get_db),
                          me: User = Depends(scope("studies", "write"))):
    """Make `user` (id or username) a co-owner. Co-owners only."""
    study = await _study(db, study_id, me, "owner")
    person = await _find_user(db, user)
    if all(o.user_id != person.id for o in study.owners):
        study.owners.append(StudyOwner(user_id=person.id))
        await db.commit()
    return {"owners": [_person(await db.get(User, o.user_id)) for o in study.owners]}


@router.post("/studies/{study_id}/owners/{user}/delete")
async def remove_study_owner(study_id: int, user: str, db: AsyncSession = Depends(get_db),
                             me: User = Depends(scope("studies", "write"))):
    """`user` (id or username) is no longer a co-owner; a study keeps at least one. Co-owners only."""
    study = await _study(db, study_id, me, "owner")
    person = await _find_user(db, user)
    owner = next((o for o in study.owners if o.user_id == person.id), None)
    if owner is None:
        raise HTTPException(status_code=404, detail=f"{person.display_name} isn't a co-owner of this study.")
    if len(study.owners) == 1:
        raise HTTPException(status_code=400, detail="A study needs at least one co-owner.")
    study.owners.remove(owner)
    await db.commit()
    return {"owners": [_person(await db.get(User, o.user_id)) for o in study.owners]}


async def _note_or_404(db: AsyncSession, study: Study, note_id: int) -> StudyNote:
    note = await db.get(StudyNote, note_id)
    if note is None or note.study_id != study.id:
        raise HTTPException(status_code=404, detail="Note not found in this study")
    return note


def _about(note: StudyNote) -> str:
    """The note's `about` as the form gives it."""
    if note.reference_id:
        return f"reference:{note.reference_id}"
    if note.step_id:
        return f"step:{note.step_id}"
    if note.analysis_id:
        return f"analysis:{note.analysis_id}"
    return f"sample:{note.sample_id}" if note.sample_id else ""


@router.post("/studies/{study_id}/notes")
async def add_study_note(request: Request, study_id: int, noted_on: str = Form(""), title: str = Form(""),
                         text: str = Form(""), about: str = Form(""),
                         photos: list[UploadFile | str] = File([]), files: list[UploadFile | str] = File([]),
                         db: AsyncSession = Depends(get_db), admin: User = Depends(scope("studies", "write"))):
    """A note (co-owners only): `noted_on` (YYYY-MM-DD; placed in date order), `title`, `text` (Markdown; a photo sent as
    `photos` is shown where the text has ![alt](pasted:<its file name>)), `about`: sample:<id>, step:<id>,
    analysis:<id> (of the study's samples or their pieces) or reference:<id>; files as `photos` / `files`."""
    study = await _study(db, study_id, admin, "owner")
    if noted_on.strip() and parse_date(noted_on) is None:
        raise HTTPException(status_code=400, detail="noted_on is a date as YYYY-MM-DD")
    if not (title.strip() or text.strip() or chosen_files(photos) or chosen_files(files)):
        raise HTTPException(status_code=400, detail="The note is empty: send a title, text or files.")
    note = StudyNote(study_id=study.id, noted_on=parse_date(noted_on), title=title.strip() or None,
                     text=text.strip() or None, author_id=admin.id)
    await study_routes._set_about(request, db, admin, study, note, about.strip())
    db.add(note)
    await db.flush()
    await place_note(db, note)
    note.text = link_pasted(note.text, await study_routes._save_files(db, admin, NOTE_FILES, note.id, photos, files))
    await db.commit()
    return {"id": note.id, "study": await _study_record(db, study_id)}


@router.post("/studies/{study_id}/notes/{note_id}")
async def edit_study_note(request: Request, study_id: int, note_id: int, noted_on: str | None = Form(None),
                          title: str | None = Form(None), text: str | None = Form(None), about: str | None = Form(None),
                          photos: list[UploadFile | str] = File([]), files: list[UploadFile | str] = File([]),
                          db: AsyncSession = Depends(get_db), admin: User = Depends(scope("studies", "write"))):
    """Change what is sent (as for a new note; empty clears it) and add any files sent. Co-owners only."""
    study = await _study(db, study_id, admin, "owner")
    note = await _note_or_404(db, study, note_id)
    if noted_on and noted_on.strip() and parse_date(noted_on) is None:
        raise HTTPException(status_code=400, detail="noted_on is a date as YYYY-MM-DD")
    await study_routes.update_note(
        request, study_id, note_id,
        noted_on if noted_on is not None else (note.noted_on.isoformat() if note.noted_on else ""),
        title if title is not None else (note.title or ""), text if text is not None else (note.text or ""),
        about.strip() if about is not None else _about(note), "", photos, files, db, admin)
    return {"id": note_id, "study": await _study_record(db, study_id)}


@router.post("/studies/{study_id}/notes/{note_id}/delete")
async def delete_study_note(study_id: int, note_id: int, db: AsyncSession = Depends(get_db),
                            admin: User = Depends(scope("studies", "write", delete=True))):
    """Delete the note and its files. Co-owners only."""
    study = await _study(db, study_id, admin, "owner")
    await _note_or_404(db, study, note_id)
    await study_routes.delete_note(study_id, note_id, db, admin)
    return {"ok": True}


# ── Dropdown lists ───────────────────────────────────────────────────────────

@router.get("/lists")
async def dropdown_lists(db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue"))):
    """Every shared dropdown list (machines, targets, ions, places…): its fields and its values, with how many
    entries (or samples, for film material) use each."""
    return {"lists": [{"name": info.name,
                       "fields": [f"{label} ({type_name})" if type_name else label for label, type_name in info.labels],
                       "values": [{"value": opt.value, "used": used, "location": opt.location,
                                   "applies_to": opt.applies_to} for opt, used in info.values]}
                      for info in await list_values.lists(db)]}


@router.post("/lists/{list_name}/rename")
async def rename_list_value(request: Request, list_name: str, value: str = Form(...), new: str = Form(...),
                            db: AsyncSession = Depends(get_db), user: User = Depends(scope("admin", "write"))):
    """Rename `value` to `new` everywhere it is used; to another value of the list (any case), merge into it."""
    try:
        done = await list_values.rename(db, list_name, value, new)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=e.args[0].format(**e.args[1]))
    log_activity(db, user, "list_value_renamed", f"{list_name}: {done.old}",
                 detail=via_api(request, renamed_detail(done)))
    await db.commit()
    return {"ok": True, "old": done.old, "new": done.new, "merged": done.merged,
            "entries": done.entries, "other_uses": done.others}


@router.post("/lists/{list_name}/remove")
async def remove_list_value(request: Request, list_name: str, value: str = Form(...),
                            db: AsyncSession = Depends(get_db), user: User = Depends(scope("admin", "write", delete=True))):
    """Take an unused value off its list (a used one must be renamed into another instead)."""
    try:
        await list_values.remove(db, list_name, value)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=e.args[0].format(**e.args[1]))
    log_activity(db, user, "list_value_removed", f"{list_name}: {value}", detail=via_api(request))
    await db.commit()
    return {"ok": True, "removed": value}

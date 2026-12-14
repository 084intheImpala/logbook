"""The JSON API, for admins only: a program (an AI assistant preparing an import,
a script) works with the logbook in an admin's name. Every route needs an admin's
API key (backend/api_keys.py, made at /admin/api-keys), set once on the router
so none can be left open. What it does goes in the activity log as from the
pages, with the key's name in the detail.

Find samples, read one's whole record (its sample.json), check an import (a dry
run, nothing saved) and then run it, answer the approvals inbox, review
opportunities and turn their sources off or on, and get the link to a manifesto (sleeve sheet) of chosen samples.
"""
import shutil
from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import PlainTextResponse
from starlette.datastructures import MultiDict
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import approvals
from backend import opportunities as opps
from backend.activity import log as log_activity
from backend.api_keys import require_api_admin, via_api
from backend.config import settings
from backend.database import get_db
from backend.import_guide import guide
from backend.lineage import pieces_of
from backend.models import (OPPORTUNITY_AUDIENCES, OPPORTUNITY_FIELDS, OPPORTUNITY_KINDS, SAMPLE_CONDITIONS, Opportunity,
                            OpportunitySource, Sample, User)
from backend.routers import files as file_routes
from backend.routers import opportunities as opportunity_routes
from backend.routers import sample_import as import_routes
from backend.routers.samples import delete_one
from backend.routers.search import _search
from backend.routers.sleeve import MAX_SAMPLES
from backend.sample_backup import documents
from backend.sample_import import Problem, _english as _tr   # messages in English, the API's language
from backend.sample_update import run_import
from backend.params import parse_date
from backend.utils import chosen_files, save_upload

router = APIRouter(prefix="/api/v1", tags=["api"], dependencies=[Depends(require_api_admin)])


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
async def me(request: Request, user: User = Depends(require_api_admin)):
    return {"user": _person(user), "is_admin": user.is_admin, "key": request.state.api_key}


# ── Samples ──────────────────────────────────────────────────────────────────

@router.get("/samples")
async def find_samples(q: str = "", investigator: str = "", sample_type: str = "", material: str = "",
                       technique: str = "", tag: str = "", study: str = "",
                       db: AsyncSession = Depends(get_db), user: User = Depends(require_api_admin)):
    """As the Search tab: `q` is words found anywhere (ID, label, materials, tags, notes,
    parameters…); the others are exact (any case). `study` is a study's id."""
    results, _, _ = await _search(db, user, q, investigator, sample_type, material, technique, tag, study)
    results.sort(key=lambda s: s.code or "")
    return {"count": len(results), "samples": [_sample(s) for s in results]}


@router.get("/samples/options")
async def search_options(db: AsyncSession = Depends(get_db), user: User = Depends(require_api_admin)):
    """The values the filters of /samples can take: researchers, materials, techniques, tags, studies."""
    _, options, _ = await _search(db, user, "", "", "", "", "", "")
    return {"investigators": options["investigators"], "materials": options["materials"],
            "techniques": options["techniques"], "tags": options["tags"],
            "studies": [{"id": st.id, "title": st.title} for st in options["studies"]]}


@router.get("/samples/{sample_id}")
async def sample_record(sample_id: int, db: AsyncSession = Depends(get_db)):
    """The sample's whole record: the same document as its sample.json backup."""
    found = await documents(db, [sample_id])
    if not found:
        raise HTTPException(status_code=404, detail="Sample not found")
    return found[0][1]


# ── Corrections ──────────────────────────────────────────────────────────────
# Anything an import file can say is corrected with /import/check and /import/{token}
# ("update", matched by "code"); these do what a file can't.

async def _one(db: AsyncSession, sample_id: int) -> Sample:
    sample = await db.get(Sample, sample_id)
    if sample is None:
        raise HTTPException(status_code=404, detail="Sample not found")
    return sample


@router.post("/samples/{sample_id}/condition")
async def set_condition(request: Request, sample_id: int, condition: str = Form(""), condition_on: str = Form(""),
                        condition_note: str = Form(""), db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_api_admin)):
    """Mark the sample missing or destroyed (since `condition_on`, YYYY-MM-DD, default today; why), or
    there again (`condition` empty), as the sample page does."""
    sample = await _one(db, sample_id)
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
                        user: User = Depends(require_api_admin)):
    """Delete a sample, as its page does: its files go to the trash (unless shared); its ID is
    free again (only recoded IDs stay reserved). Refused while pieces cut from it are left (delete
    them first). `confirm` must be its ID."""
    sample = await _one(db, sample_id)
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
                       db: AsyncSession = Depends(get_db), user: User = Depends(require_api_admin)):
    """Attach `files` (kept as they are) and `photos` (may be downscaled) to the sample, or to one of its
    entries (`entity_type` step / analysis, `entity_id` its id, from the sample's record), as its page does."""
    await _one(db, sample_id)
    entity_id = sample_id if entity_type == "sample" else entity_id
    if entity_id is None:
        raise HTTPException(status_code=400, detail="entity_id is the step's or analysis' id")
    if await file_routes._entity_sample_id(db, entity_type, entity_id) != sample_id:
        raise HTTPException(status_code=400, detail="That entry isn't on this sample")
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
async def manifesto(ids: list[int] = Query([]), title: str = "", db: AsyncSession = Depends(get_db)):
    """The link to the manifesto of these samples, to open (logged in) and print or save as PDF.
    The sheet is laid out by the browser, so the API hands back the link."""
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise HTTPException(status_code=400, detail="Give the samples as ids=1&ids=2…")
    found = {s.id: s for s in (await db.execute(select(Sample).where(Sample.id.in_(ids)))).scalars()}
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
async def import_guide(db: AsyncSession = Depends(get_db), user: User = Depends(require_api_admin)):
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
                       user: User = Depends(require_api_admin)):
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
                    user: User = Depends(require_api_admin)):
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


# ── Approvals ────────────────────────────────────────────────────────────────

@router.get("/approvals")
async def approvals_inbox(db: AsyncSession = Depends(get_db), user: User = Depends(require_api_admin)):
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
    }


@router.post("/approvals/entries/{kind}/{entry_id}/approve")
async def approve_entry(request: Request, kind: str, entry_id: int, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_api_admin)):
    name, sample, proposer = await approvals.approve_entry(db, user, kind, entry_id, note=via_api(request))
    await approvals.tell_decision(request, proposer, user, sample, name, True)
    return {"ok": True, "approved": name, "sample": sample.code}


@router.post("/approvals/entries/{kind}/{entry_id}/reject")
async def reject_entry(request: Request, kind: str, entry_id: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_api_admin)):
    name, sample, proposer, is_author = await approvals.reject_entry(db, user, kind, entry_id, note=via_api(request))
    if not is_author:
        await approvals.tell_decision(request, proposer, user, sample, name, False)
    return {"ok": True, "declined": name, "sample": sample.code}


@router.post("/approvals/requests/{request_id}/approve")
async def approve_request(request: Request, request_id: int, db: AsyncSession = Depends(get_db),
                          user: User = Depends(require_api_admin)):
    req = await approvals.approve_request(db, user, request_id, note=via_api(request))
    what = "edit access" if req.level == "edit" else "view access"
    await approvals.tell_decision(request, req.user, user, req.sample, what, True)
    return {"ok": True, "user": req.user.username, "level": req.level, "sample": req.sample.code}


@router.post("/approvals/requests/{request_id}/deny")
async def deny_request(request: Request, request_id: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_api_admin)):
    req, _ = await approvals.deny_request(db, user, request_id, note=via_api(request), allow_requester=False)
    what = "edit access" if req.level == "edit" else "view access"
    await approvals.tell_decision(request, req.user, user, req.sample, what, False)
    return {"ok": True, "user": req.user.username, "level": req.level, "sample": req.sample.code}


# ── Opportunities ────────────────────────────────────────────────────────────

def _opportunity(o: Opportunity) -> dict:
    return {"id": o.id, "title": o.title, "kind": o.kind, "organiser": o.organiser, "url": o.url,
            "deadline": o.deadline, "starts_on": o.starts_on, "ends_on": o.ends_on, "location": o.location,
            "funding": o.funding, "description": o.description, "tags": o.tag_list,
            "audience": o.audience_list, "fields": o.field_list, "status": o.status,
            "from_newsletter": o.from_newsletter, "source": o.source.name if o.source else None,
            "created_at": o.created_at}


@router.get("/opportunities")
async def list_opportunities(status: str = "pending", db: AsyncSession = Depends(get_db)):
    """Opportunities by status: pending (the review queue), published or dismissed."""
    if status not in ("pending", "published", "dismissed"):
        raise HTTPException(status_code=400, detail="status is pending, published or dismissed")
    found = (await db.execute(select(Opportunity).where(Opportunity.status == status)
                              .order_by(Opportunity.id.desc()))).scalars()
    return {"opportunities": [_opportunity(o) for o in found]}


def _keys(text: str, allowed: dict, name: str) -> str | None:
    given = [x.strip() for x in text.split(",") if x.strip()]
    if unknown := [x for x in given if x not in allowed]:
        raise HTTPException(status_code=400, detail=f"Unknown {name}: {', '.join(unknown)}. One or more of: {', '.join(allowed)}")
    return opportunity_routes.clean_keys(given, allowed)


OPPORTUNITY_TEXT = ("title", "organiser", "url", "location", "funding", "description", "tags",
                    "deadline", "starts_on", "ends_on")


@router.post("/opportunities")
async def add_opportunity(request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(require_api_admin)):
    """A new opportunity, as an admin adds one on the page: `title` (needed), `url`, `kind` (one of
    OPPORTUNITY_KINDS; default other), `organiser`, `deadline`, `starts_on`, `ends_on` (YYYY-MM-DD),
    `location`, `funding`, `description` (Markdown), `audience` and `fields` (comma-separated keys), `tags`.
    Published at once unless `publish=false` (then it waits for review). A link already here is refused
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
    if str(form.get("publish") or "true").lower() != "false":
        opportunity_routes._publish(db, user, o, note=via_api(request))
    await db.commit()
    await db.refresh(o)
    return _opportunity(o)


@router.post("/opportunities/{opportunity_id}")
async def edit_opportunity(opportunity_id: int, kind: str | None = Form(None), audience: str | None = Form(None),
                           fields: str | None = Form(None), tags: str | None = Form(None),
                           db: AsyncSession = Depends(get_db), user: User = Depends(require_api_admin)):
    """Set its `kind` (one of OPPORTUNITY_KINDS), `audience` and `fields` (comma-separated keys:
    several may apply), and/or free `tags` (comma-separated). Each one sent replaces what was
    there (empty clears it); what isn't sent stays."""
    o = await opportunity_routes._get(db, opportunity_id)
    if kind is not None:
        if kind not in OPPORTUNITY_KINDS:
            raise HTTPException(status_code=400, detail=f"kind is one of: {', '.join(OPPORTUNITY_KINDS)}")
        o.kind = kind
    if audience is not None:
        o.audience = _keys(audience, OPPORTUNITY_AUDIENCES, "audience")
    if fields is not None:
        o.fields = _keys(fields, OPPORTUNITY_FIELDS, "fields")
    if tags is not None:
        o.tags = opportunity_routes.clean_tags(tags)
    await db.commit()
    return _opportunity(o)


@router.post("/opportunities/{opportunity_id}/publish")
async def publish_opportunity(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                              user: User = Depends(require_api_admin)):
    o = await opportunity_routes._get(db, opportunity_id)
    if o.from_newsletter:
        raise HTTPException(status_code=400, detail="A newsletter isn't published as it is: make opportunities from it.")
    opportunity_routes._publish(db, user, o, note=via_api(request))
    await db.commit()
    return {"ok": True, "published": o.title}


@router.post("/opportunities/{opportunity_id}/dismiss")
async def dismiss_opportunity(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                              user: User = Depends(require_api_admin)):
    o = await opportunity_routes._get(db, opportunity_id)
    opportunity_routes._dismiss(db, user, o, note=via_api(request))
    await db.commit()
    return {"ok": True, "dismissed": o.title}


def _opportunity_source(source: OpportunitySource, published: int = 0) -> dict:
    return {"id": source.id, "name": source.name, "kind": source.kind, "url": source.url,
            "keywords": source.keyword_list, "active": source.active, "last_checked_at": source.last_checked_at,
            "last_error": source.last_error, "published": published}


@router.get("/opportunity-sources")
async def list_opportunity_sources(db: AsyncSession = Depends(get_db)):
    """Where the logbook looks for opportunities, with each one's last error and how many it found were published."""
    sources = (await db.execute(select(OpportunitySource).order_by(OpportunitySource.name))).scalars().all()
    published = dict((await db.execute(select(Opportunity.source_id, func.count())
                                       .where(Opportunity.status == "published").group_by(Opportunity.source_id))).all())
    return {"sources": [_opportunity_source(x, published.get(x.id, 0)) for x in sources]}


@router.post("/opportunity-sources/{source_id}")
async def set_opportunity_source(request: Request, source_id: int, active: bool = Form(...),
                                 db: AsyncSession = Depends(get_db), user: User = Depends(require_api_admin)):
    """Turn a source off (`active=false`: no longer checked, what it found stays) or back on."""
    source = await opportunity_routes._source(db, source_id)
    if source.active != active:
        source.active = active
        log_activity(db, user, "opportunity_source_on" if active else "opportunity_source_off", source.name[:200],
                     detail=via_api(request))
    await db.commit()
    return _opportunity_source(source)

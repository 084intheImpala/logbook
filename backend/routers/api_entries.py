"""The API (see backend/routers/api.py for the rules every route follows): entries.

Process steps and analyses on a sample's timeline: read one, add one (to
several samples at once: a run), change it, mark a planned one done, delete
it, duplicate an analysis onto other samples, and reorder a sample's timeline.
Saving goes through the entry form's own code (entry_forms.save_entry) with a
form built from the fields sent on top of the entry's current values, so runs,
positions, dropdown lists, layers and performers behave as on the pages. Cut
and Devices made steps are made by their own routes, not here.
"""
import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import FormData

from backend import timeline as tl
from backend.activity import log as log_activity
from backend.api_keys import require_api_key, scope, via_api
from backend.auth import can_edit_entry, can_view, load_sample
from backend.database import get_db
from backend.deposition_rate import CONDITION_KEYS, DEPOSITION_TYPE_NAME, all_samples, last_rate
from backend.entry_forms import ANALYSIS, STEP, EntryError, Kind, run_entries, save_entry
from backend.lineage import SPECIAL_STEP_TYPES
from backend.models import Analysis, Attachment, ProcessStepType, Sample, User
from backend.params import parse_date, parse_form
from backend.routers.analyses import remove_analysis
from backend.routers.api import _find_user
from backend.routers.steps import remove_step
from backend.sample_backup import _attachment, _entry
from backend.sample_import import Checker, Report
from backend.utils import chosen_files

router = APIRouter(prefix="/api/v1", tags=["api"], dependencies=[Depends(require_api_key)])

KINDS = {"step": STEP, "process": STEP, "analysis": ANALYSIS}   # "process": as the pages call steps
SPECIAL_ROUTES = "make cuts with POST /api/v1/samples/{id}/cut and devices with POST /api/v1/samples/{id}/devices"


# ── Reading ──────────────────────────────────────────────────────────────────

def _brief(s: Sample) -> dict:
    return {"id": s.id, "code": s.code, "label": s.label}


async def _entry_or_404(db: AsyncSession, kind: Kind, entry_id: int, user: User, edit: bool = False):
    """The entry, 404 if there's none. 403 unless `user` may change it (`edit`: can edit the sample, performed
    it, or proposed it and it still waits), or else see it (that, or can see the sample and it isn't waiting)."""
    entry = await db.get(kind.model, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"No {kind.name} {entry_id}")
    sample = await load_sample(db, entry.sample_id, user, "summary")
    if not (can_edit_entry(user, sample, entry)
            or (not edit and entry.status != "pending" and can_view(user, sample))):
        raise HTTPException(status_code=403, detail=f"You don't have access to this {kind.name}.")
    return entry


async def _record(db: AsyncSession, kind: Kind, entry) -> dict:
    """The entry as in its sample's record (sample.json), with its sample, the
    other entries of its run (with their samples) and its files' ids."""
    await db.refresh(entry)
    entry_type = await db.get(kind.type_model, getattr(entry, kind.type_field))
    sample = await db.get(Sample, entry.sample_id)
    files = (await db.execute(select(Attachment).where(Attachment.entity_type == kind.name,
                                                       Attachment.entity_id == entry.id)
                              .order_by(Attachment.uploaded_at, Attachment.id))).scalars().all()
    return _entry(kind.name, entry, entry_type.name, {}) | {
        "type_id": entry_type.id, "sample": _brief(sample),
        "run": [{"id": e.id, "sample": _brief(s)} for e, s in await run_entries(db, kind, entry)],
        "files": [{"id": a.id} | _attachment(a) for a in files],
    }


@router.get("/steps/{entry_id}")
async def get_step(entry_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples"))):
    """A process step: type, date, position, parameters, notes, performer, place, procedure, run, files."""
    return await _record(db, STEP, await _entry_or_404(db, STEP, entry_id, user))


@router.get("/analyses/{entry_id}")
async def get_analysis(entry_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples"))):
    """An analysis, as a step, with the device it was measured on."""
    return await _record(db, ANALYSIS, await _entry_or_404(db, ANALYSIS, entry_id, user))


# ── Saving through the entry form ────────────────────────────────────────────

async def _find_type(db: AsyncSession, kind: Kind, ref: str):
    """A step or analysis type by id or name (any case)."""
    ref = ref.strip()
    found = (await db.get(kind.type_model, int(ref)) if ref.isdigit() else
             (await db.execute(select(kind.type_model)
                               .where(func.lower(kind.type_model.name) == ref.lower()))).scalar_one_or_none())
    if found is None:
        raise HTTPException(status_code=400, detail=f"No {kind.name} type {ref or '?'} (give an id or a name)")
    return found


def _flag(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def _ids(text: str, name: str) -> list[int]:
    parts = [p for p in text.replace(";", ",").replace(" ", ",").split(",") if p]
    if not all(p.isdigit() for p in parts):
        raise HTTPException(status_code=400, detail=f"{name} is a list of sample ids, comma-separated")
    return [int(p) for p in parts]


def _current(kind: Kind, src, whole: bool = True) -> dict:
    """The form's fields as `src` has them: the entry being edited or, not
    `whole`, the analysis being duplicated (as the page's Duplicate: type,
    place, procedure and performer; not its date, notes, device or planned)."""
    if src is None:
        return {}
    fields = {"type_id": str(getattr(src, kind.type_field)), "location": src.location or "",
              "procedure_id": str(src.procedure_id or ""),
              "performer": str(src.performer_id) if src.performer_id else "other" if src.performed_by else "",
              "performed_by": src.performed_by or ""}
    if whole:
        fields |= {"performed_at": src.performed_at.isoformat() if src.performed_at else "",
                   "notes": src.notes or "", "planned": "1" if src.planned else ""}
        if kind is ANALYSIS:
            fields["device_id"] = str(src.device_id or "")
        if kind is STEP:
            fields |= {"layer_on": "substrate" if src.on_substrate else str(src.on_step_id or ""),
                       "layer_partial": "1" if src.partial else ""}
    return fields


async def _save(request: Request, db: AsyncSession, kind: Kind, sample: Sample, entry, user: User, sent: dict,
                also_on: str = "", photos: list = (), files: list = (), copy_of=None,
                apply_to_run: bool = False) -> dict:
    """Save `sent` (the API's fields, None where not sent) on top of the entry's
    (or the duplicated analysis') values, through the entry form's code."""
    src = entry if entry is not None else copy_of
    fields = _current(kind, src, whole=copy_of is None)
    if sent["type"] is not None and sent["type"].strip():
        entry_type = await _find_type(db, kind, sent["type"])
        fields["type_id"] = str(entry_type.id)
    elif src is not None:
        entry_type = await db.get(kind.type_model, int(fields["type_id"]))
    else:
        raise HTTPException(status_code=400, detail=f"type is needed: a {kind.name} type's id or name")
    if kind is STEP and entry is None and entry_type.name in SPECIAL_STEP_TYPES:
        raise HTTPException(status_code=400, detail=f"{entry_type.name} steps aren't added here: {SPECIAL_ROUTES}")
    if sent["date"] is not None:
        try:
            parse_date(sent["date"].strip())
        except ValueError:
            raise HTTPException(status_code=400, detail="date is YYYY-MM-DD (or empty for none)")
        fields["performed_at"] = sent["date"].strip()
    for name in ("notes", "location"):
        if sent[name] is not None:
            fields[name] = sent[name]
    if sent["performed_by"] is not None:   # a name, for someone without an account
        fields["performed_by"] = sent["performed_by"]
        fields["performer"] = "other" if sent["performed_by"].strip() else ""
    if sent["performer"] is not None:
        fields["performer"] = str((await _find_user(db, sent["performer"])).id) if sent["performer"].strip() else ""
    if sent["planned"] is not None:
        fields["planned"] = "1" if _flag(sent["planned"]) else ""
    if sent["procedure_id"] is not None:
        chosen = sent["procedure_id"].strip()
        if chosen and not chosen.isdigit():
            raise HTTPException(status_code=400, detail="procedure_id is a procedure's id (or empty for none)")
        fields["procedure_id"] = chosen
    if kind is ANALYSIS and sent.get("device") is not None:
        ref = sent["device"].strip()
        device = next((d for d in sample.devices if ref and (str(d.id) == ref or d.label.lower() == ref.lower())), None)
        if ref and device is None:
            raise HTTPException(status_code=400, detail=f"{sample.title} has no device {ref}")
        fields["device_id"] = str(device.id) if device else ""
    if kind is STEP:
        if sent.get("layer_on") is not None:
            fields["layer_on"] = sent["layer_on"].strip()
        if sent.get("layer_partial") is not None:
            fields["layer_partial"] = "1" if _flag(sent["layer_partial"]) else ""

    # Parameters: a JSON object, checked against the type's fields as an import's are
    warnings = []
    if sent["parameters"] is not None:
        try:
            given = json.loads(sent["parameters"]) if sent["parameters"].strip() else {}
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"parameters isn't valid JSON ({exc})")
        if not isinstance(given, dict):
            raise HTTPException(status_code=400, detail="parameters is a JSON object: {key: value}")
        report = Report()
        parsed = Checker(report).params("parameters", given, entry_type.parameter_schema or [])
        if report.errors:
            raise HTTPException(status_code=400, detail="; ".join(report.errors))
        warnings = report.warnings
    elif src is not None and getattr(src, kind.type_field) == entry_type.id:
        parsed = (dict(src.parameters or {}), [])   # kept as they are
    else:
        parsed = ({}, [])   # a new entry, or a new type: none until sent

    targets = _ids(also_on, "samples" if copy_of is not None else "also_on")
    if copy_of is not None and not targets:
        raise HTTPException(status_code=400, detail="samples is needed: the ids of the samples to copy it to")
    for sid in targets:
        if await db.get(Sample, sid) is None:
            raise HTTPException(status_code=404, detail=f"Sample {sid} not found")
    items = list(fields.items()) + [("run_samples", str(sid)) for sid in targets]
    if apply_to_run:
        items.append(("apply_to_run", "1"))
    items += [("photos", f) for f in chosen_files(list(photos))] + [("files", f) for f in chosen_files(list(files))]
    try:
        saved = await save_entry(request, db, kind, sample, entry, user, FormData(items), parsed=parsed,
                                 copy_of=copy_of)
    except EntryError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    out = await _record(db, kind, saved.entry)
    out["saved_on"] = [{"id": e.id, "sample": _brief(s)} for e, s in saved.members]
    if saved.found:
        out["deposition_rate"] = saved.found
    if warnings:
        out["warnings"] = warnings
    return out


def _sent(type=None, date=None, parameters=None, notes=None, location=None, performer=None, performed_by=None,
          procedure_id=None, planned=None, **extra) -> dict:
    return {"type": type, "date": date, "parameters": parameters, "notes": notes, "location": location,
            "performer": performer, "performed_by": performed_by, "procedure_id": procedure_id,
            "planned": planned} | extra


@router.get("/deposition-rate")
async def last_known_rate(machine: str = "", target: str = "", atmosphere: str = "", gas_flow: str = "", power: str = "",
                          db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples"))):
    """The rate (nm/min) of the latest deposition with these conditions, among those you can see, as the Deposition
    form's "Use the last known rate": at least one of the conditions, spelled as in their lists; those not given match
    anything. `how`: measured or typed; `rate` null if there is none."""
    schema = (await db.execute(select(ProcessStepType.parameter_schema).where(
        ProcessStepType.name == DEPOSITION_TYPE_NAME))).scalar_one()
    given = dict(zip(CONDITION_KEYS, (machine, target, atmosphere, gas_flow, power)))
    params, _ = parse_form({f"p::{k}": v for k, v in given.items()}, [f for f in schema or [] if f["key"] in CONDITION_KEYS])
    if not params:
        raise HTTPException(status_code=400, detail=f"Give at least one of: {', '.join(CONDITION_KEYS)}.")
    point = last_rate(user, await all_samples(db), params)
    if point is None:
        return {"rate": None}
    return {"rate": point.rate, "how": "measured" if point.n else "typed", "measurements": point.n,
            "sample": point.sample.code, "sample_id": point.sample.id, "step_id": point.step.id,
            "performed_at": point.step.performed_at,
            "conditions": {k: v for k, v in (point.step.parameters or {}).items() if k in CONDITION_KEYS}}


@router.post("/samples/{sample_id}/steps")
async def add_step(request: Request, sample_id: int, type: str | None = Form(None), date: str | None = Form(None),
                   parameters: str | None = Form(None), notes: str | None = Form(None),
                   location: str | None = Form(None), performer: str | None = Form(None),
                   performed_by: str | None = Form(None), procedure_id: str | None = Form(None),
                   planned: str | None = Form(None), layer_on: str | None = Form(None),
                   layer_partial: str | None = Form(None), also_on: str = Form(""),
                   photos: list[UploadFile | str] = File([]), files: list[UploadFile | str] = File([]),
                   db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples", "write"))):
    """Add a process step, as the sample's "Add a step" form does: if you can edit the sample; someone in
    the owner's team who can't proposes it instead, and it waits for the owner's approval. `also_on`: the
    other samples of the run (those you can edit; ids).
    `type` (needed) is a step type's id or name (/types), `parameters` JSON text such as {"rate": 2.5}, with that
    type's keys; `performer` an id or username, or `performed_by` a name; `layer_on` / `layer_partial` for a Deposition."""
    sample = await load_sample(db, sample_id, user, "propose")
    sent = _sent(type, date, parameters, notes, location, performer, performed_by, procedure_id, planned,
                 layer_on=layer_on, layer_partial=layer_partial)
    return await _save(request, db, STEP, sample, None, user, sent, also_on, photos, files)


@router.post("/samples/{sample_id}/analyses")
async def add_analysis(request: Request, sample_id: int, type: str | None = Form(None),
                       date: str | None = Form(None), parameters: str | None = Form(None),
                       notes: str | None = Form(None), location: str | None = Form(None),
                       performer: str | None = Form(None), performed_by: str | None = Form(None),
                       procedure_id: str | None = Form(None), planned: str | None = Form(None),
                       device: str | None = Form(None), also_on: str = Form(""),
                       photos: list[UploadFile | str] = File([]), files: list[UploadFile | str] = File([]),
                       db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples", "write"))):
    """Add an analysis, as the sample's "Add an analysis" form does (who may, and the fields: as
    for a step); `device`: the one it was measured on."""
    sample = await load_sample(db, sample_id, user, "propose")
    sent = _sent(type, date, parameters, notes, location, performer, performed_by, procedure_id, planned,
                 device=device)
    return await _save(request, db, ANALYSIS, sample, None, user, sent, also_on, photos, files)


@router.post("/steps/{entry_id}")
async def edit_step(request: Request, entry_id: int, type: str | None = Form(None), date: str | None = Form(None),
                    parameters: str | None = Form(None), notes: str | None = Form(None),
                    location: str | None = Form(None), performer: str | None = Form(None),
                    performed_by: str | None = Form(None), procedure_id: str | None = Form(None),
                    planned: str | None = Form(None), layer_on: str | None = Form(None),
                    layer_partial: str | None = Form(None), also_on: str = Form(""), apply_to_run: bool = Form(False),
                    photos: list[UploadFile | str] = File([]), files: list[UploadFile | str] = File([]),
                    db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples", "write"))):
    """Change what is sent, as the step's edit form does."""
    entry = await _entry_or_404(db, STEP, entry_id, user, edit=True)
    sent = _sent(type, date, parameters, notes, location, performer, performed_by, procedure_id, planned,
                 layer_on=layer_on, layer_partial=layer_partial)
    return await _save(request, db, STEP, await db.get(Sample, entry.sample_id), entry, user, sent, also_on,
                       photos, files, apply_to_run=apply_to_run)


@router.post("/analyses/{entry_id}")
async def edit_analysis(request: Request, entry_id: int, type: str | None = Form(None),
                        date: str | None = Form(None), parameters: str | None = Form(None),
                        notes: str | None = Form(None), location: str | None = Form(None),
                        performer: str | None = Form(None), performed_by: str | None = Form(None),
                        procedure_id: str | None = Form(None), planned: str | None = Form(None),
                        device: str | None = Form(None), also_on: str = Form(""), apply_to_run: bool = Form(False),
                        photos: list[UploadFile | str] = File([]), files: list[UploadFile | str] = File([]),
                        db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples", "write"))):
    """Change what is sent, as the analysis' edit form does."""
    entry = await _entry_or_404(db, ANALYSIS, entry_id, user, edit=True)
    sent = _sent(type, date, parameters, notes, location, performer, performed_by, procedure_id, planned,
                 device=device)
    return await _save(request, db, ANALYSIS, await db.get(Sample, entry.sample_id), entry, user, sent, also_on,
                       photos, files, apply_to_run=apply_to_run)


async def _done(request: Request, db: AsyncSession, kind: Kind, entry_id: int, date: str | None,
                apply_to_run: bool, user: User) -> dict:
    entry = await _entry_or_404(db, kind, entry_id, user, edit=True)
    if not entry.planned:
        raise HTTPException(status_code=409, detail=f"This {kind.name} isn't planned: it's done already")
    return await _save(request, db, kind, await db.get(Sample, entry.sample_id), entry, user,
                       _sent(date=date, planned=""), apply_to_run=apply_to_run)


@router.post("/steps/{entry_id}/done")
async def step_done(request: Request, entry_id: int, date: str | None = Form(None), apply_to_run: bool = Form(False),
                    db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples", "write"))):
    """"Mark as done" on a planned step, with the day it was done if given."""
    return await _done(request, db, STEP, entry_id, date, apply_to_run, user)


@router.post("/analyses/{entry_id}/done")
async def analysis_done(request: Request, entry_id: int, date: str | None = Form(None),
                        apply_to_run: bool = Form(False), db: AsyncSession = Depends(get_db),
                        user: User = Depends(scope("samples", "write"))):
    """"Mark as done" on a planned analysis, with the day it was done if given."""
    return await _done(request, db, ANALYSIS, entry_id, date, apply_to_run, user)


@router.post("/analyses/{entry_id}/duplicate")
async def duplicate_analysis(request: Request, entry_id: int, samples: str = Form(""),
                             type: str | None = Form(None), date: str | None = Form(None),
                             parameters: str | None = Form(None), notes: str | None = Form(None),
                             location: str | None = Form(None), performer: str | None = Form(None),
                             performed_by: str | None = Form(None), procedure_id: str | None = Form(None),
                             planned: str | None = Form(None), db: AsyncSession = Depends(get_db),
                             user: User = Depends(scope("samples", "write"))):
    """A new analysis like this one on the `samples` given (those you can edit), as a run of their own
    (the page's Duplicate)."""
    entry = await _entry_or_404(db, ANALYSIS, entry_id, user)
    sent = _sent(type, date, parameters, notes, location, performer, performed_by, procedure_id, planned)
    return await _save(request, db, ANALYSIS, await db.get(Sample, entry.sample_id), None, user, sent, samples,
                       copy_of=entry)


# ── Deleting ─────────────────────────────────────────────────────────────────

async def _delete(request: Request, db: AsyncSession, kind: Kind, entry_id: int, user: User) -> dict:
    entry = await _entry_or_404(db, kind, entry_id, user, edit=True)
    sample = await db.get(Sample, entry.sample_id)
    type_name = (await db.get(kind.type_model, getattr(entry, kind.type_field))).name
    out = {"ok": True, "deleted": {"kind": kind.name, "id": entry_id, "type": type_name}, "sample": _brief(sample)}
    if kind is STEP:
        pieces = await remove_step(db, entry)
        if pieces:
            raise HTTPException(status_code=409, detail=f"{pieces} piece(s) were cut here and inherit the history "
                                                        "before it: delete them first")
    else:
        await remove_analysis(db, entry)
    log_activity(db, user, "entry_deleted", sample.title, sample.owner_id,
                 via_api(request, f"{type_name} ({kind.name} {entry_id})"))
    await db.commit()
    return out


@router.post("/steps/{entry_id}/delete")
async def delete_step(request: Request, entry_id: int, db: AsyncSession = Depends(get_db),
                      user: User = Depends(scope("samples", "write", delete=True))):
    """Delete the step from its sample (not from the run's other samples), as its page does."""
    return await _delete(request, db, STEP, entry_id, user)


@router.post("/analyses/{entry_id}/delete")
async def delete_analysis(request: Request, entry_id: int, db: AsyncSession = Depends(get_db),
                          user: User = Depends(scope("samples", "write", delete=True))):
    """Delete the analysis from its sample (not from the run's other samples), as its page does."""
    return await _delete(request, db, ANALYSIS, entry_id, user)


# ── The timeline's order ─────────────────────────────────────────────────────

async def _timeline(db: AsyncSession, sample_id: int) -> dict:
    entries = await tl.ordered_entries(db, sample_id)
    return {"ok": True, "order": [f"{'analysis' if isinstance(e, Analysis) else 'step'}:{e.id}" for e in entries]}


@router.post("/samples/{sample_id}/timeline")
async def reorder_timeline(sample_id: int, order: str = Form(...), db: AsyncSession = Depends(get_db),
                           user: User = Depends(scope("samples", "write"))):
    """Put the sample's own entries in this order: each once, as `step:12,analysis:5,…`."""
    await load_sample(db, sample_id, user, "edit")
    refs = []
    for part in (p.strip() for p in order.replace(";", ",").split(",")):
        kind, _, number = part.partition(":")
        if kind.strip().lower() not in KINDS or not number.strip().isdigit():
            raise HTTPException(status_code=400, detail=f"{part or '?'}: each entry is step:<id> or analysis:<id>")
        refs.append((KINDS[kind.strip().lower()].name, int(number)))
    if not await tl.put_in_order(db, sample_id, refs):
        raise HTTPException(status_code=400, detail="order must list each of the sample's own entries once "
                                                    "(those awaiting approval aside)")
    await db.commit()
    return await _timeline(db, sample_id)


@router.post("/samples/{sample_id}/timeline/sort-by-date")
async def sort_timeline(sample_id: int, db: AsyncSession = Depends(get_db),
                        user: User = Depends(scope("samples", "write"))):
    """Dated entries in date order; undated ones keep their places (the page's "Sort by date")."""
    await load_sample(db, sample_id, user, "edit")
    await tl.sort_by_date(db, sample_id)
    await db.commit()
    return await _timeline(db, sample_id)

"""The add/edit form shared by process steps and analyses.

Parameters follow the chosen type's schema (backend/params.py); dropdown
values come from the shared lists (backend/choices.py). An entry can be added
to several samples, when it's created or later: the copies share a `run_id`,
and editing one can update the others. Files from the main fields of a new
entry are stored once and attached to every copy; each sample in the run also
has its own file field, for its own data.

An analysis can also be duplicated (`copy_of`): the new-entry form starts
from its type, parameters, place, procedure and performer (not its date,
notes, files or device), and the copies go only on the samples ticked, as
a new run of their own.
"""
import uuid
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from backend import approvals
from backend.auth import can_edit, can_edit_entry, can_view
from backend.choices import LOCATION_LIST, option_lists, option_locations, option_methods, remember
from backend.config import settings
from backend.deposition_rate import DEPOSITION_TYPE_NAME, after_measurement
from backend.i18n import t
from backend.layers import stack as layer_stack
from backend.lineage import CUT_TYPE_NAME, MEMBRANES_TYPE_NAME, SPECIAL_STEP_TYPES, full_labels, load_family, load_sample_full
from backend.models import Analysis, AnalysisType, Attachment, Procedure, ProcessStep, ProcessStepType, Sample, User
from backend.params import (describe, extra_params, located_lists, located_methods, params_to_text, parse_date, parse_form,
                            parse_params, schema_keys, varied_params, vary_choices)
from backend.performers import apply_performer, tell_performer, users_for_form
from backend.procedures import chosen_for_entry, for_entry_form
from backend.templating import templates
from backend.timeline import place_new
from backend.utils import copy_attachment, save_upload


@dataclass(frozen=True)
class Kind:
    name: str             # "step" | "analysis" (also the attachments' entity_type)
    model: type
    type_model: type
    type_field: str       # e.g. "step_type_id"
    type_rel: str         # e.g. "step_type"
    path: str             # URL segment: "steps" | "analyses"


STEP = Kind("step", ProcessStep, ProcessStepType, "step_type_id", "step_type", "steps")
ANALYSIS = Kind("analysis", Analysis, AnalysisType, "analysis_type_id", "analysis_type", "analyses")


async def get_entry(db: AsyncSession, kind: Kind, sample_id: int, entry_id: int):
    entry = (await db.execute(
        select(kind.model).where(kind.model.id == entry_id, kind.model.sample_id == sample_id)
    )).scalar_one_or_none()
    if not entry:
        raise HTTPException(status_code=404, detail="Entry not found")
    return entry


async def run_entries(db: AsyncSession, kind: Kind, entry) -> list[tuple]:
    """The other entries of the same run, with their samples: [(entry, sample)]."""
    if not entry.run_id:
        return []
    rows = await db.execute(
        select(kind.model, Sample).join(Sample, Sample.id == kind.model.sample_id)
        .where(kind.model.run_id == entry.run_id, kind.model.id != entry.id).order_by(Sample.code))
    return list(rows.all())


async def _run_candidates(db: AsyncSession, user, sample, run, include_self: bool = False) -> list[tuple[Sample, str]]:
    """Samples the user could add the same entry to (they need edit access),
    leaving out those already in its run (and `sample` itself, unless
    `include_self`: a duplicate can go on it too), as (sample, group): first
    the siblings (cut from the same step), then the same researcher's, newest
    first, then the rest."""
    taken = (set() if include_self else {sample.id}) | {s.id for _, s in run}
    samples = (await db.execute(
        select(Sample).order_by(Sample.created_at.desc(), Sample.id.desc()))).scalars()

    def group(s):
        if sample.cut_step_id and s.cut_step_id == sample.cut_step_id:
            return "sibling"
        return "owner" if sample.owner_id and s.owner_id == sample.owner_id else "other"

    picked = [(s, group(s)) for s in samples if s.id not in taken and can_edit(user, s)]
    return sorted(picked, key=lambda p: ("sibling", "owner", "other").index(p[1]))   # stable: newest first


async def _layers_below(db: AsyncSession, sample, entry, user) -> list:
    """The layers a deposition can be put on (backend/layers.py): those on the
    sample's timeline (inherited and planned ones included) before `entry`, or
    all of them for a new one; inherited ones only if `user` can see them."""
    full = await load_sample_full(db, sample.id)
    items = (await load_family(db, full))["family"].timeline(full, planned=True)
    items = [i for i in items if i.source.id == full.id or can_view(user, i.source)]
    if entry is not None:
        at = next((n for n, i in enumerate(items) if i.kind == "process" and i.entry.id == entry.id), len(items))
        items = items[:at]
    return layer_stack(full, items)


async def _placement(db: AsyncSession, form, sample, entry, entry_type, user) -> tuple[int | None, bool, bool]:
    """(on_step_id, on_substrate, partial) from the form: only a Deposition has
    them, and only a layer below it on this sample's timeline can be picked."""
    if entry_type.name != DEPOSITION_TYPE_NAME:
        return None, False, False
    on, partial = form.get("layer_on", ""), bool(form.get("layer_partial"))
    if on == "substrate":
        return None, True, partial
    if on.isdigit() and (int(on) == getattr(entry, "on_step_id", None)
                         or int(on) in {l.step.id for l in await _layers_below(db, sample, entry, user)}):
        return int(on), False, partial
    return None, False, partial


async def _placement_for(db: AsyncSession, on_step_id: int | None, target_sample_id: int) -> int | None:
    """The layer the deposition goes on on `target_sample_id` (this sample or
    another of the run): the chosen deposition if it's on that sample's
    timeline (its own, or inherited from the sample it was cut from), else
    that sample's copy of it (same run), if it has one."""
    if on_step_id is None:
        return None
    chosen = await db.get(ProcessStep, on_step_id)
    if chosen is None:
        return None
    if chosen.sample_id == target_sample_id:
        return on_step_id
    if chosen.run_id:
        copy = (await db.execute(select(ProcessStep.id).where(
            ProcessStep.run_id == chosen.run_id, ProcessStep.sample_id == target_sample_id))).scalars().first()
        if copy is not None:
            return copy
    # inherited: a piece's timeline includes its parent's steps up to the cut
    target = await load_sample_full(db, target_sample_id)
    items = (await load_family(db, target))["family"].timeline(target, planned=True)
    return on_step_id if any(i.kind == "process" and i.entry.id == on_step_id for i in items) else None


async def form_page(request: Request, db: AsyncSession, kind: Kind, sample, entry, user,
                    error: str | None = None, status_code: int = 200, copy_of=None):
    """The form to add (entry=None) or edit an entry; with `copy_of` (and no
    entry), to add copies of that entry of `sample` to the samples ticked."""
    src = entry or copy_of   # where the fields' values come from
    types = (await db.execute(select(kind.type_model).order_by(kind.type_model.name))).scalars().all()
    current_type = next((ty for ty in types if src and ty.id == getattr(src, kind.type_field)), None)
    if kind is STEP:
        # Cuts are made with "Cut into pieces", which also creates the pieces. A
        # Cut stays a Cut when edited, and nothing else becomes one.
        # The same goes for Devices made.
        # Add membranes is listed on a new step, like any layer (a Deposition), but
        # choosing it opens its own form (`membranes_type_id`, form.html).
        special = current_type.name if current_type is not None and current_type.name in SPECIAL_STEP_TYPES else None
        offer_membranes = src is None and not request.query_params.get("planned")
        types = [ty for ty in types if (ty.name == special if special else ty.name not in SPECIAL_STEP_TYPES
                                        or (offer_membranes and ty.name == MEMBRANES_TYPE_NAME))]
    options = await option_lists(db)
    run = await run_entries(db, kind, entry) if entry else []
    attachments = []
    if entry:
        attachments = (await db.execute(
            select(Attachment).where(Attachment.entity_type == kind.name, Attachment.entity_id == entry.id)
            .order_by(Attachment.uploaded_at))).scalars().all()
    return templates.TemplateResponse("entries/form.html", {
        "request": request,
        "current_user": user,
        "kind": kind.name,
        "path": kind.path,
        "sample": sample,
        # Whoever only performed this entry sees the sample's ID and label, not its description
        "can_view_sample": can_view(user, sample),
        "entry": entry,
        "copy_of": copy_of,
        "src": src,
        "types": types,
        "params": (src.parameters or {}) if src else {},
        "extra_text": params_to_text(extra_params(src.parameters, current_type.parameter_schema
                                                  if current_type else None)) if src else "",
        "options": options,
        "places": await option_locations(db),
        "methods": await option_methods(db),
        "location_list": LOCATION_LIST,
        # A new entry's Where is filled in from the type chosen (its default_location), on the page
        "location": src.location if src else None,
        "users": await users_for_form(db),
        # "Procedure followed": the page shows the chosen type's (and general ones)
        "procedures": await for_entry_form(db, user, kind.name, src.procedure_id if src else None),
        "attachments": attachments,
        "run": run,
        "devices": sample.devices if kind is ANALYSIS and not copy_of else [],   # a copy's samples have their own
        # Single-value fields that can differ from sample to sample, per type
        "vary_fields": {ty.id: [{"key": f["key"], "label": t(request, f.get("label") or f["key"]),
                                 "unit": f.get("unit", ""), "options": options.get(f.get("list") or f["key"], [])
                                 if f.get("type") == "choice" else None, "when": when}
                                for f, when in vary_choices(ty.parameter_schema)] for ty in types},
        "run_candidates": await _run_candidates(db, user, sample, run, include_self=copy_of is not None),
        # Pieces show their sample's label too: sample › piece › sub-piece
        "full_labels": await full_labels(db),
        "photo_max_px": settings.PHOTO_MAX_PX,
        # Planned, not done yet: ticked on a new entry from "Plan a step" (?planned=1),
        # unticked by "Mark as done" (?done=1)
        "planned": (bool(entry.planned) and not request.query_params.get("done")) if entry
                   else bool(request.query_params.get("planned")),
        "marking_done": bool(entry and entry.planned and request.query_params.get("done")),
        # The duration calculator shows with this type's fields
        "deposition_type_id": next((ty.id for ty in types if ty.name == DEPOSITION_TYPE_NAME), None),
        # Choosing Add membranes on a new step goes to the membranes form
        "membranes_type_id": next((ty.id for ty in types if ty.name == MEMBRANES_TYPE_NAME and not src), None),
        # A deposition goes on everything so far, the substrate or a given layer, covering all or part of it
        "layers_below": await _layers_below(db, sample, entry, user) if kind is STEP else [],
        "error": error,
        # Back from "Save" next to Notes (the time is shown in the browser's clock)
        "saved": bool(entry and request.query_params.get("saved")),
    }, status_code=status_code)


def _uploads(form, name: str) -> list[UploadFile]:
    return [f for f in form.getlist(name) if isinstance(f, UploadFile) and f.filename]


class EntryError(Exception):
    """A form that can't be saved; the message is English (the page translates it)."""


@dataclass
class Saved:
    entry: object         # the main entry saved
    sample: Sample        # its sample (for a duplicate, the first sample ticked)
    entry_type: object
    members: list         # [(entry, sample)]: every entry of the run saved now
    found: dict | None    # after a thickness measurement: see deposition_rate.after_measurement


async def save(request: Request, db: AsyncSession, kind: Kind, sample, entry, user, copy_of=None):
    """Create (entry=None) or update an entry from the submitted form. With
    `copy_of` (an entry of `sample`), the new entry goes only on the samples
    ticked, not on `sample` unless it's ticked too."""
    form = await request.form()
    if kind is STEP and entry is None:   # a Cut is made with "Cut into pieces"
        type_id = form.get("type_id", "")
        chosen = await db.get(kind.type_model, int(type_id)) if type_id.isdigit() else None
        if chosen is not None and chosen.name == CUT_TYPE_NAME:
            return RedirectResponse(f"/samples/{sample.id}/cut", status_code=303)
    try:
        saved = await save_entry(request, db, kind, sample, entry, user, form, copy_of=copy_of)
    except EntryError as exc:
        return await form_page(request, db, kind, sample, entry, user, t(request, str(exc)), status_code=400,
                               copy_of=copy_of)
    sample, entry, found = saved.sample, saved.entry, saved.found
    if found and found["counted"] and found["rate"] is not None:
        request.session["flash"] = t(
            request, "Counted towards the deposition rate of {sample}: {rate} nm/min, the average of {n} measurement."
            if found["n"] == 1 else
            "Counted towards the deposition rate of {sample}: {rate} nm/min, the average of {n} measurements.",
            sample=found["source_title"], rate=f"{found['rate']:g}", n=found["n"])
    elif found and not found["counted"]:
        request.session["rate_prompt"] = found
    if form.get("stay") and can_edit_entry(user, sample, entry):
        # "Save" next to Notes: saved, and back on the form to go on writing (e.g. during an analysis)
        return RedirectResponse(f"/samples/{sample.id}/{kind.path}/{entry.id}/edit?saved=1#notes",
                                status_code=303)
    anchor = "pending" if entry.status == "pending" else f"{kind.name}-{entry.id}"
    return RedirectResponse(f"/samples/{sample.id}#{anchor}", status_code=303)


async def save_entry(request: Request, db: AsyncSession, kind: Kind, sample, entry, user, form,
                     parsed: tuple[dict, list] | None = None, copy_of=None) -> Saved:
    """Save the entry form `form` (the page's, or one the API builds with the
    same field names), commit, and tell the performer or the owner. `parsed`
    is (parameters, dropdown values picked) when they come already read (the
    API sends them as JSON) instead of as the form's p::… fields. Raises
    EntryError for a form that can't be saved, before anything changes."""
    type_id = str(form.get("type_id", ""))
    entry_type = await db.get(kind.type_model, int(type_id)) if type_id.isdigit() else None
    if entry_type is None:
        raise EntryError("Choose a type.")
    if kind is STEP:
        old_type = await db.get(ProcessStepType, entry.step_type_id) if entry else None
        if entry is None and entry_type.name in SPECIAL_STEP_TYPES:
            raise EntryError("Choose a type.")
        if old_type and (old_type.name in SPECIAL_STEP_TYPES or entry_type.name in SPECIAL_STEP_TYPES) \
                and old_type.name != entry_type.name:
            raise EntryError("A Cut or a Devices made step can't be changed to another type, or another step to one of them.")

    if parsed is None:
        params, picked = parse_form(form, entry_type.parameter_schema)
        params = parse_params(form.get("params_extra", "")) | params
    else:
        params, picked = dict(parsed[0]), list(parsed[1])
    if entry:  # keep nested values the form doesn't show (e.g. from an older schema)
        known = schema_keys(entry_type.parameter_schema)
        params |= {k: v for k, v in (entry.parameters or {}).items() if isinstance(v, dict) and k not in known}
    location = form.get("location", "").strip() or None
    if location:
        picked.append((LOCATION_LIST, location))
    fields = {
        kind.type_field: entry_type.id,
        "parameters": params or None,
        "notes": form.get("notes", "").strip() or None,
        "location": location,
        "planned": bool(form.get("planned")),
        "procedure_id": await chosen_for_entry(db, user, form.get("procedure_id", ""),
                                               entry.procedure_id if entry else None),
    }
    if kind is STEP:
        on_step_id, fields["on_substrate"], fields["partial"] = await _placement(db, form, sample, entry, entry_type, user)
    device_id = form.get("device_id", "")
    device = next((d for d in sample.devices if str(d.id) == device_id), None) if kind is ANALYSIS else None
    performed_at = parse_date(form.get("performed_at", ""))
    performer, performed_by = form.get("performer", ""), form.get("performed_by", "")

    async def apply(target):
        for name, value in fields.items():
            setattr(target, name, value)
        if kind is STEP:   # on the chosen layer, or on another sample of the run its copy there
            target.on_step_id = await _placement_for(db, on_step_id, target.sample_id)
        # What this sample has different from the others (new copies only)
        if target.sample_id in new_sample_ids:
            own, own_picked = varied_params(form, entry_type.parameter_schema, target.sample_id)
            if own:
                target.parameters = (params | own)
                picked.extend(own_picked)
        if kind is ANALYSIS and target.sample_id == sample.id:   # copies on other samples have their own devices
            target.device_id = device.id if device else None
        newly = await apply_performer(db, target, performer, performed_by)
        if performed_at != target.performed_at or target.position is None:
            target.performed_at = performed_at
            if target.status == "pending":   # not on the timeline until approved
                return newly
            if performed_at or target.position is None:  # re-dated or new: slot it by date
                await db.flush()
                await place_new(db, target)
        return newly

    newly_told = {}   # performer id → (user, [samples])

    def tell(newly, on_sample):
        if newly:
            newly_told.setdefault(newly.id, (newly, []))[1].append(on_sample)

    # Other samples ticked to get a copy too (for a new entry, or to extend a run)
    others = [int(i) for i in form.getlist("run_samples") if i.isdigit() and (copy_of or int(i) != sample.id)]
    extra_samples = [s for s in (await db.execute(select(Sample).where(Sample.id.in_(others))
                                                  .order_by(Sample.code))).scalars()
                     if can_edit(user, s)] if others else []
    if copy_of is not None:   # a duplicate: the first sample ticked gets the main entry, the others its run
        if not extra_samples:
            raise EntryError("Tick the samples to add the copy to.")
        sample, extra_samples, device = extra_samples[0], extra_samples[1:], None

    is_new = entry is None
    proposing = is_new and not can_edit(user, sample)   # a teammate's entry waits for the owner
    if proposing:
        extra_samples = []
    # Samples getting a new copy now (they may have their own values)
    new_sample_ids = {s.id for s in extra_samples} | ({sample.id} if is_new else set())
    if is_new:
        entry = kind.model(sample_id=sample.id)
        if proposing:
            entry.status, entry.proposed_by_id, entry.proposed_at = "pending", user.id, datetime.utcnow()
        db.add(entry)
        tell(await apply(entry), sample)   # fills it in, then flushes and slots it into the timeline
        members = [(entry, sample)]
    else:
        tell(await apply(entry), sample)
        members = [(entry, sample)] + [(o, s) for o, s in await run_entries(db, kind, entry)
                                       if can_edit_entry(user, s, o)]
        if form.get("apply_to_run"):
            for other, other_sample in members[1:]:
                tell(await apply(other), other_sample)
    if extra_samples:
        entry.run_id = entry.run_id or uuid.uuid4().hex
        for target_sample in extra_samples:
            copy = kind.model(sample_id=target_sample.id, run_id=entry.run_id)
            db.add(copy)
            tell(await apply(copy), target_sample)
            members.append((copy, target_sample))

    # Photos/files from the main fields: on a new entry they go to every copy
    # (stored once); when editing, to this sample's entry only.
    shared_to = [e for e, _ in members] if is_new else [entry]
    for upload_name, photo in (("photos", True), ("files", False)):
        for f in _uploads(form, upload_name):
            att = await save_upload(f, kind.name, shared_to[0].id, db, uploaded_by=user.username, photo=photo)
            for other in shared_to[1:]:
                copy_attachment(att, kind.name, other.id, db)
    # Files for one sample only (the field next to each sample of the run)
    for member, member_sample in members:
        for f in _uploads(form, f"files_for_{member_sample.id}"):
            await save_upload(f, kind.name, member.id, db, uploaded_by=user.username)

    await remember(db, picked, user.id, location, located_lists(entry_type.parameter_schema),
                   located_methods(entry_type.parameter_schema, params))
    await db.commit()
    if proposing:
        await approvals.tell_owner_of_proposal(request, sample, user, entry_type.name)
    else:
        for performer_user, samples in newly_told.values():
            await tell_performer(request, performer_user, user, samples, entry_type.name)
    # A measured thickness: it counts towards the deposition rate, or the rate is asked for
    found = await after_measurement(db, sample, entry, entry_type.name, user) if kind is ANALYSIS else None
    return Saved(entry, sample, entry_type, members, found)


# ── Warning before overwriting the other samples of a run ────────────────────

def _comparable(request: Request, type_name: str, schema, params, notes, location, performer, performed_at,
                procedure: str = "") -> dict:
    """An entry's values as {translated label: text}, for comparing copies."""
    values = {t(request, "Type"): type_name}
    for row in describe(params, schema):
        if "rows" in row:   # a mode, e.g. XRD's rocking curve
            prefix = f"{t(request, row['group'])}: {row['label']}" if row["group"] else row["label"]
            values |= {f"{prefix} / {t(request, sub['label'])}": sub["value"] for sub in row["rows"]}
        else:
            values[t(request, row["label"])] = row["value"]
    values |= {t(request, "Notes"): notes or "", t(request, "Where"): location or "",
               t(request, "Performed by"): performer or "",
               t(request, "Date"): performed_at.isoformat() if performed_at else "",
               t(request, "Procedure followed"): procedure or ""}
    return values


async def overwrite_check(request: Request, db: AsyncSession, kind: Kind, sample, entry, user) -> JSONResponse:
    """What saving this form with "apply to the others" ticked would overwrite:
    values the other copies have that differ from the form's. Filling in
    their empty fields isn't an overwrite. Nothing is saved."""
    form = await request.form()
    type_id = form.get("type_id", "")
    entry_type = await db.get(kind.type_model, int(type_id)) if type_id.isdigit() else None
    if entry_type is None:
        return JSONResponse({"conflicts": []})
    params, _ = parse_form(form, entry_type.parameter_schema)
    params = parse_params(form.get("params_extra", "")) | params
    performer = form.get("performer", "")
    performer_user = await db.get(User, int(performer)) if performer.isdigit() else None
    performer_name = (performer_user.display_name if performer_user
                      else form.get("performed_by", "").strip() if performer == "other" else "")
    chosen = form.get("procedure_id", "")
    procedure = await db.get(Procedure, int(chosen)) if chosen.isdigit() else None
    new = _comparable(request, entry_type.name, entry_type.parameter_schema, params,
                      form.get("notes", "").strip(), form.get("location", "").strip(), performer_name,
                      parse_date(form.get("performed_at", "")), procedure.title if procedure else "")
    conflicts = []
    for other, other_sample in await run_entries(db, kind, entry):
        if not can_edit_entry(user, other_sample, other):
            continue
        other_type = await db.get(kind.type_model, getattr(other, kind.type_field))
        old = _comparable(request, other_type.name, other_type.parameter_schema, other.parameters, other.notes,
                          other.location, other.performer_name, other.performed_at,
                          other.procedure.title if other.procedure else "")
        for label, value in old.items():
            if value and new.get(label, "") != value:
                conflicts.append({"sample": other_sample.title, "field": label, "old": value,
                                  "new": new.get(label) or "—"})
    return JSONResponse({"conflicts": conflicts})

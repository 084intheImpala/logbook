"""The API (see backend/routers/api.py for the rules every route follows): samples.

Create and edit a sample as the New Sample / Edit pages do, cut it into pieces, make its
devices ("Process done"), and answer a sample handed to the key's owner by someone else.
The work is done by the same functions as the pages (routers/samples.py, routers/devices.py).
"""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.activity import log as log_activity
from backend.api_keys import require_api_key, scope, via_api
from backend.auth import is_owner, load_sample
from backend.database import get_db
from backend.models import DEFAULT_VISIBILITY, SAMPLE_TYPES, VISIBILITY, Device, Project, Sample, Substrate, User
from backend.params import parse_date
from backend.routers.api import _find_team, _find_user, _person, _sample
from backend.routers.devices import _labels, add_devices, remove_devices
from backend.routers.samples import (_coded_by, _form_fields, add_sample, answer_hand_over, cut_into_pieces,
                                     parse_tags, set_fields, tell_declined)
from backend.sample_import import _english as _tr   # messages in English, the API's language

router = APIRouter(prefix="/api/v1", tags=["api"], dependencies=[Depends(require_api_key)])

MAX_PIECES = 50   # as many codes as the Cut page offers


def _full(s: Sample) -> dict:
    """api._sample plus the form's other fields and the devices."""
    return _sample(s) | {
        "description": s.description, "substrate_id": s.substrate_id, "substrate_dimensions": s.substrate_dimensions,
        "project": {"id": s.project.id, "code": s.project.code, "name": s.project.name} if s.project else None,
        "external_id": s.external_id, "devices": [{"id": d.id, "label": d.label} for d in s.devices],
        # given by someone who isn't an admin: waiting for the owner to confirm
        "waiting_for_confirmation_from": _person(s.owner) if s.requested_by_id else None}


async def _reloaded(db: AsyncSession, sample: Sample) -> dict:
    await db.refresh(sample)
    return _full(sample)


def _date(value: str):
    try:
        return parse_date(value.strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="Dates are YYYY-MM-DD")


async def _substrate_id(db: AsyncSession, ref: str) -> str:
    """A library substrate by id or name (any case), as the form's id string; "" for none."""
    ref = ref.strip()
    if not ref:
        return ""
    if ref.isdigit():
        found = [s] if (s := await db.get(Substrate, int(ref))) else []
    else:
        found = (await db.execute(select(Substrate).where(func.lower(Substrate.name) == ref.lower()))).scalars().all()
    if not found:
        raise HTTPException(status_code=404, detail=f"No substrate {ref} in the library (give an id or a name)")
    if len(found) > 1:
        raise HTTPException(status_code=400, detail=f"Several substrates are called {ref}: give one's id "
                                                    f"({', '.join(str(s.id) for s in found)})")
    return str(found[0].id)


async def _project_id(db: AsyncSession, ref: str) -> str:
    """A project by id or code (any case), as the form's id string; "" for none."""
    ref = ref.strip()
    if not ref:
        return ""
    project = (await db.get(Project, int(ref)) if ref.isdigit() else
               (await db.execute(select(Project).where(func.lower(Project.code) == ref.lower()))).scalar_one_or_none())
    if project is None:
        raise HTTPException(status_code=404, detail=f"No project {ref} (give an id or a code)")
    return str(project.id)


def _check(sample_type: str | None, visibility: str | None):
    if sample_type is not None and sample_type not in SAMPLE_TYPES:
        raise HTTPException(status_code=400, detail=f"sample_type is one of: {', '.join(SAMPLE_TYPES)}")
    if visibility is not None and visibility not in VISIBILITY:
        raise HTTPException(status_code=400, detail=f"visibility is one of: {', '.join(VISIBILITY)}")


# ── Create and edit ──────────────────────────────────────────────────────────

@router.post("/samples")
async def create_sample(sample_type: str = Form("thin_film"), label: str = Form(""), description: str = Form(""),
                        film_material: str = Form(""), substrate: str = Form(""), substrate_dimensions: str = Form(""),
                        project: str = Form(""), external_id: str = Form(""), tags: str = Form(""),
                        is_reference: bool = Form(False), owner: str = Form(""), team: str = Form(""),
                        visibility: str = Form(DEFAULT_VISIBILITY), db: AsyncSession = Depends(get_db),
                        admin: User = Depends(scope("samples", "write"))):
    """A new sample, as the New Sample form makes it, with the next ID under its owner's initials
    (a project sample: its project's code; a team's: the team's prefix). Made for someone else by
    someone who isn't an admin, it waits for them to confirm (you can edit it meanwhile); for a team,
    only admins and the team's members."""
    _check(sample_type, visibility)
    if owner.strip() and team.strip():
        raise HTTPException(status_code=400, detail="Give the owner as user or as team, not both.")
    fields = _form_fields(sample_type, label, await _substrate_id(db, substrate), await _project_id(db, project),
                          substrate_dimensions, film_material, external_id, "", description, tags)
    new_team = await _find_team(db, team) if team.strip() else None
    if new_team is not None and not admin.is_admin and new_team.id not in {m.team_id for m in admin.memberships}:
        raise HTTPException(status_code=403, detail=f"You aren't in the {new_team.name} team.")
    new_owner = None
    if new_team is None:
        new_owner = await _find_user(db, owner) if owner.strip() else admin
    sample, _, error = await add_sample(db, admin, fields, visibility, new_owner, _tr, new_team)
    if error:
        raise HTTPException(status_code=400, detail=error)
    sample.is_reference = is_reference
    await db.commit()
    return await _reloaded(db, sample)


@router.post("/samples/{sample_id}")
async def edit_sample(request: Request, sample_id: int, sample_type: str | None = Form(None),
                      label: str | None = Form(None), description: str | None = Form(None),
                      film_material: str | None = Form(None), substrate: str | None = Form(None),
                      substrate_dimensions: str | None = Form(None), project: str | None = Form(None),
                      external_id: str | None = Form(None), tags: str | None = Form(None),
                      add_tags: str = Form(""), remove_tags: str = Form(""), is_reference: bool | None = Form(None),
                      visibility: str | None = Form(None), db: AsyncSession = Depends(get_db),
                      admin: User = Depends(scope("samples", "write"))):
    """Change what the Edit page changes; fields not sent stay as they are (an empty one clears it).
    Fields the new type doesn't use are dropped, and the whole form is checked, as on the page (not when
    only is_reference or visibility is sent). The owner changes with /owner. If you can edit the sample;
    its visibility only its owner (a coordinator of the owner's team, an admin)."""
    sample = await load_sample(db, sample_id, admin, "edit")
    _check(sample_type, visibility)
    if visibility is not None and visibility != sample.visibility and not is_owner(admin, sample):
        raise HTTPException(status_code=403, detail="Only the sample's owner can change its visibility.")
    tag_list = (parse_tags(tags) or []) if tags is not None else list(sample.tags or [])
    for tag in parse_tags(add_tags) or []:
        if tag.lower() not in {t.lower() for t in tag_list}:
            tag_list.append(tag)
    dropped = {t.lower() for t in parse_tags(remove_tags) or []}
    tag_list = [t for t in tag_list if t.lower() not in dropped]

    def given(value: str | None, current: str | None) -> str:
        return (current or "") if value is None else value
    fields = _form_fields(
        given(sample_type, sample.sample_type), given(label, sample.label),
        await _substrate_id(db, substrate) if substrate is not None else str(sample.substrate_id or ""),
        await _project_id(db, project) if project is not None else str(sample.project_id or ""),
        given(substrate_dimensions, sample.substrate_dimensions), given(film_material, sample.film_material),
        given(external_id, sample.external_id), "", given(description, sample.description), ", ".join(tag_list))
    coded_by = _coded_by(sample)
    form_sent = any(v is not None for v in (sample_type, label, description, film_material, substrate,
                                            substrate_dimensions, project, external_id, tags)) or add_tags or remove_tags
    error = await set_fields(db, sample, fields, admin.id, _tr) if form_sent else None
    if error:
        await db.rollback()
        raise HTTPException(status_code=400, detail=error)
    if is_reference is not None:
        sample.is_reference = is_reference
    if visibility is not None and visibility != sample.visibility:
        log_activity(db, admin, "sample_visibility", sample.title, sample.owner_id,
                     via_api(request, f"{sample.visibility} → {visibility}"))
        sample.visibility = visibility
    await db.commit()
    out = await _reloaded(db, sample)
    if _coded_by(sample) != coded_by and sample.code and not sample.cut_step_id:
        out["note"] = (f"The ID {sample.code} was numbered under the old type's prefix: give it a new one "
                       f"with POST /api/v1/samples/{sample.id}/recode if wanted.")
    return out


# ── Cutting into pieces ──────────────────────────────────────────────────────

@router.post("/samples/{sample_id}/cut")
async def cut_sample(sample_id: int, piece_labels: list[str] = Form([]), piece_dimensions: list[str] = Form([]),
                     piece_owners: list[str] = Form([]), count: int = Form(0), keep_reference: bool = Form(False),
                     reference_label: str = Form(""), reference_dimensions: str = Form(""),
                     reference_owner: str = Form(""), method: str = Form(""), location: str = Form(""),
                     notes: str = Form(""), performed_at: str = Form(""), cut_by: str = Form(""),
                     db: AsyncSession = Depends(get_db), admin: User = Depends(scope("samples", "write"))):
    """A Cut step on the sample and a new sample per piece, as the Cut page does (if you can edit it):
    codes go on from the parent's (-A, -B… under a sample, -1, -2… under a piece; the reference piece -REF)."""
    parent = await load_sample(db, sample_id, admin, "edit")
    when = _date(performed_at)
    cutter = await _find_user(db, cut_by) if cut_by.strip() else admin
    n = max(len(piece_labels), len(piece_dimensions), len(piece_owners)) or max(count, 0)
    if n > MAX_PIECES:
        raise HTTPException(status_code=400, detail=f"At most {MAX_PIECES} pieces at a time")

    def nth(values: list[str], i: int) -> str:
        return values[i].strip() if i < len(values) else ""

    async def owner_id(ref: str) -> str:
        return str((await _find_user(db, ref)).id) if ref.strip() else ""
    pieces = [(nth(piece_labels, i), nth(piece_dimensions, i), False, await owner_id(nth(piece_owners, i)))
              for i in range(n)]
    if keep_reference:
        pieces.append((reference_label.strip(), reference_dimensions.strip(), True, await owner_id(reference_owner)))
    if not pieces:
        raise HTTPException(status_code=400, detail="Cut into at least one piece (piece_labels, or count).")
    cut, made, _, _ = await cut_into_pieces(db, parent, admin, cutter, pieces, method, location, notes, when)
    await db.commit()
    return {"cut_step": cut.id, "sample": await _reloaded(db, parent),
            "pieces": [await _reloaded(db, p) for p in made]}


# ── Devices ──────────────────────────────────────────────────────────────────

@router.post("/samples/{sample_id}/devices")
async def make_devices(sample_id: int, labels: str = Form(""), count: str = Form(""), performed_at: str = Form(""),
                       notes: str = Form(""), db: AsyncSession = Depends(get_db),
                       admin: User = Depends(scope("samples", "write"))):
    """"Process done: make devices": a "Devices made" step and the devices under it, named in `labels`
    (comma separated; names the sample already has are skipped) or `count` numbered on from the highest
    D-number (D1, D2…). Later steps apply to all of them. If you can edit the sample."""
    sample = await load_sample(db, sample_id, admin, "edit")
    when = _date(performed_at)
    names = _labels(sample, labels, count.strip())
    if not names:
        raise HTTPException(status_code=400,
                            detail="No new devices: give labels the sample doesn't have yet, or a count.")
    step = await add_devices(db, sample, names, admin.id, when, notes)
    made = [{"id": d.id, "label": d.label} for d in sample.devices if d.made_step_id == step.id]
    await db.commit()
    return {"step": step.id, "devices": made, "sample": await _reloaded(db, sample)}


@router.post("/samples/{sample_id}/devices/{device_id}/delete")
async def delete_device(request: Request, sample_id: int, device_id: int, db: AsyncSession = Depends(get_db),
                        admin: User = Depends(scope("samples", "write", delete=True))):
    """Delete one device; its analyses stay on the sample, no longer tied to a device. Logged."""
    sample = await load_sample(db, sample_id, admin, "edit")
    device = await db.get(Device, device_id)
    if device is None or device.sample_id != sample_id:
        raise HTTPException(status_code=404, detail="Device not found on this sample")
    label = device.label
    await remove_devices(db, Device.id == device_id)
    log_activity(db, admin, "device_deleted", f"{sample.title} {label}", sample.owner_id, via_api(request))
    await db.commit()
    return {"ok": True, "deleted": label, "sample": await _reloaded(db, sample)}


# ── Samples handed to the key's owner ────────────────────────────────────────

@router.get("/handovers")
async def handovers(db: AsyncSession = Depends(get_db), admin: User = Depends(scope("samples"))):
    """Samples someone (not an admin) gave the key's owner, waiting for them to confirm or decline."""
    waiting = (await db.execute(select(Sample).where(Sample.owner_id == admin.id, Sample.requested_by_id.is_not(None))
                                .order_by(Sample.code))).scalars().all()
    return {"samples": [_sample(s) | {"given_by": _person(s.requested_by)} for s in waiting]}


@router.post("/samples/{sample_id}/confirm")
async def confirm_handover(request: Request, sample_id: int, accept: bool = Form(...),
                           db: AsyncSession = Depends(get_db), admin: User = Depends(scope("samples", "write"))):
    """Confirm (`accept=true`) a sample given to the key's owner, or decline it: it goes back to whoever
    gave it (who is e-mailed; the decline is logged). Only the new owner answers, as on the page."""
    sample = await load_sample(db, sample_id, admin, "summary")
    if sample.owner_id != admin.id or not sample.requested_by_id:
        raise HTTPException(status_code=409, detail=f"{sample.title} isn't waiting for you to confirm it.")
    giver = answer_hand_over(sample, accept)
    if giver:
        log_activity(db, admin, "sample_owner", sample.title, giver,
                     via_api(request, f"{admin.display_name} → {giver.display_name} (declined)"))
    await db.commit()
    if giver:
        await tell_declined(giver, admin.display_name, sample)
    return await _reloaded(db, sample)

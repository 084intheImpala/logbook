"""The API (see backend/routers/api.py for the rules every route follows): catalogue.

The reference lists and the lab's shared things, kept as on their pages: the
substrate library and partner projects (neither deleted while a sample uses
it), the equipment and its bookings on the Calendar (no clashes, no weekends
where the equipment says so; changing someone else's booking tells them and is
logged), procedures with their co-owners and files, and the suggestions inbox.
"""
import re
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import MultiDict

from backend import bookings
from backend.activity import log as log_activity
from backend.api_keys import forbid, need_admin, require_api_key, scope, via_api
from backend.procedures import load_procedure, visible_procedures
from backend.database import get_db
from backend.images import is_photo
from backend.models import (POLISHING, SUGGESTION_KINDS, VISIBILITY, Attachment, Booking, Equipment, Procedure,
                            ProcedureOwner, Project, Sample, Substrate, Suggestion, User)
from backend.procedures import FILES as PROCEDURE_FILES, apply_technique
from backend.routers import calendar as calendar_routes
from backend.routers import equipment as equipment_routes
from backend.routers import procedures as procedure_routes
from backend.routers import projects as project_routes
from backend.routers import substrates as substrate_routes
from backend.routers import suggestions as suggestion_routes
from backend.routers.api import _base, _find_user, _person
from backend.sample_ids import PROJECT_CODE_RE, normalize_initials
from backend.sample_import import _english as _tr   # messages in English, the API's language
from backend.utils import chosen_files, delete_attachment, save_upload

router = APIRouter(prefix="/api/v1", tags=["api"], dependencies=[Depends(require_api_key)])


def _file(a: Attachment) -> dict:
    return {"id": a.id, "name": a.original_filename, "size": a.file_size, "photo": is_photo(a),
            "url": f"{_base()}/files/{a.id}"}


def _sent(value: str | None, current) -> str:
    """A form value for the pages' helpers: what was sent, else the current value (None: empty)."""
    if value is not None:
        return value
    return "" if current is None else str(current)


# ── Substrates ───────────────────────────────────────────────────────────────

def _substrate(s: Substrate, used: int = 0) -> dict:
    return {"id": s.id, "name": s.name, "material": s.material, "orientation": s.orientation,
            "thickness_um": s.thickness_um, "polishing": s.polishing, "size": s.size, "supplier": s.supplier,
            "batch_no": s.batch_no, "notes": s.notes, "added_by": _person(s.created_by), "samples_using": used,
            "url": f"{_base()}/substrates/{s.id}"}


async def _substrate_record(db: AsyncSession, substrate: Substrate) -> dict:
    samples = (await db.execute(select(Sample.code).where(Sample.substrate_id == substrate.id)
                                .order_by(Sample.code))).scalars().all()
    return _substrate(substrate, len(samples)) | {
        "samples": list(samples), "files": [_file(a) for a in await substrate_routes._attachments(db, substrate.id)]}


def _fill_substrate(substrate: Substrate, name, material, orientation, thickness_um, polishing, size, supplier,
                    batch_no, notes) -> None:
    """Set the fields sent (None: kept), with the page's form rules."""
    values = [_sent(v, getattr(substrate, k)) for k, v in (
        ("name", name), ("material", material), ("orientation", orientation), ("thickness_um", thickness_um),
        ("polishing", polishing), ("size", size), ("supplier", supplier), ("batch_no", batch_no), ("notes", notes))]
    if not values[0].strip() or not values[1].strip():
        raise HTTPException(status_code=400, detail="A substrate needs a name and a material.")
    if values[4] and values[4] not in POLISHING:
        raise HTTPException(status_code=400, detail=f"polishing is one of: {', '.join(POLISHING)}, or empty")
    if values[3].strip() and substrate_routes._parse_float(values[3]) is None:
        raise HTTPException(status_code=400, detail="thickness_um is a number (µm)")
    substrate_routes._apply_form(substrate, *values)


@router.get("/substrates")
async def list_substrates(db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue"))):
    """The substrate library, with how many samples use each."""
    found = (await db.execute(select(Substrate).order_by(Substrate.material, Substrate.name))).scalars().all()
    usage = await substrate_routes._usage(db)
    return {"substrates": [_substrate(s, usage.get(s.id, 0)) for s in found]}


@router.get("/substrates/{substrate_id}")
async def get_substrate(substrate_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue"))):
    """One substrate, with the IDs of the samples on it and its files."""
    return await _substrate_record(db, await substrate_routes._get(db, substrate_id))


@router.post("/substrates")
async def create_substrate(name: str = Form(...), material: str = Form(...), orientation: str = Form(""),
                           thickness_um: str = Form(""), polishing: str = Form(""), size: str = Form(""),
                           supplier: str = Form(""), batch_no: str = Form(""), notes: str = Form(""),
                           files: list[UploadFile | str] = File([]), db: AsyncSession = Depends(get_db),
                           admin: User = Depends(scope("catalogue", "write"))):
    """A new substrate (`polishing`: single / double / none; `thickness_um` in µm), with any `files` (datasheets).
    Anyone may add one; whoever added it, and admins, may change it."""
    substrate = Substrate(created_by_id=admin.id)
    _fill_substrate(substrate, name, material, orientation, thickness_um, polishing, size, supplier, batch_no, notes)
    db.add(substrate)
    await db.flush()
    for f in chosen_files(files):
        await save_upload(f, "substrate", substrate.id, db, uploaded_by=admin.username)
    await db.commit()
    return await _substrate_record(db, substrate)


@router.post("/substrates/{substrate_id}")
async def edit_substrate(substrate_id: int, name: str | None = Form(None), material: str | None = Form(None),
                         orientation: str | None = Form(None), thickness_um: str | None = Form(None),
                         polishing: str | None = Form(None), size: str | None = Form(None),
                         supplier: str | None = Form(None), batch_no: str | None = Form(None),
                         notes: str | None = Form(None), files: list[UploadFile | str] = File([]),
                         db: AsyncSession = Depends(get_db), admin: User = Depends(scope("catalogue", "write"))):
    """Change the fields sent (empty clears an optional one) and add any `files`. Whoever added it, or an admin."""
    substrate = await substrate_routes._get(db, substrate_id)
    if not substrate_routes.can_edit_substrate(admin, substrate):
        forbid("Only the person who added this substrate, or an admin, can change it.")
    _fill_substrate(substrate, name, material, orientation, thickness_um, polishing, size, supplier, batch_no, notes)
    for f in chosen_files(files):
        await save_upload(f, "substrate", substrate.id, db, uploaded_by=admin.username)
    await db.commit()
    return await _substrate_record(db, substrate)


@router.post("/substrates/{substrate_id}/delete")
async def delete_substrate(request: Request, substrate_id: int, db: AsyncSession = Depends(get_db),
                           admin: User = Depends(scope("catalogue", "write", delete=True))):
    """Delete the substrate and its files; refused (409) while a sample uses it. Whoever added it, or an admin."""
    substrate = await substrate_routes._get(db, substrate_id)
    if not substrate_routes.can_edit_substrate(admin, substrate):
        forbid("Only the person who added this substrate, or an admin, can delete it.")
    used = (await substrate_routes._usage(db)).get(substrate_id, 0)
    if used:
        raise HTTPException(status_code=409, detail=_tr(
            "Can't delete '{name}': 1 sample uses it." if used == 1 else "Can't delete '{name}': {n} samples use it.",
            name=substrate.name, n=used))
    log_activity(db, admin, "substrate_deleted", substrate.name, detail=via_api(request))
    await substrate_routes.remove(db, substrate)
    await db.commit()
    return {"ok": True, "deleted": substrate_id}


# ── Partners (collaboration projects) ────────────────────────────────────────

def _project(p: Project, used: int = 0) -> dict:
    return {"id": p.id, "name": p.name, "code": p.code, "institution": p.institution, "country": p.country,
            "contact_name": p.contact_name, "contact_email": p.contact_email, "notes": p.notes,
            "added_by": _person(p.created_by), "samples_from_it": used, "url": f"{_base()}/projects/{p.id}"}


async def _project_record(db: AsyncSession, project: Project) -> dict:
    samples = (await db.execute(select(Sample.code).where(Sample.project_id == project.id)
                                .order_by(Sample.code))).scalars().all()
    # The code is in its samples' IDs, which never change: it's fixed once used
    return _project(project, len(samples)) | {"samples": list(samples), "code_fixed": bool(samples)}


async def _check_code(db: AsyncSession, code: str, project_id: int | None = None) -> None:
    """400 for a malformed code, 409 for one taken (someone's initials, another project's code)."""
    error = await project_routes.code_error(_tr, db, code, project_id)
    if error:
        raise HTTPException(status_code=409 if PROJECT_CODE_RE.match(code) else 400, detail=error)


@router.get("/projects")
async def list_projects(db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue"))):
    """The partners' projects (Catalogue › Partners), with how many samples came from each."""
    found = (await db.execute(select(Project).order_by(Project.institution, Project.name))).scalars().all()
    usage = await project_routes._usage(db)
    return {"projects": [_project(p, usage.get(p.id, 0)) for p in found]}


@router.get("/projects/{project_id}")
async def get_project(project_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue"))):
    """One project, with the IDs of its samples."""
    return await _project_record(db, await project_routes._get(db, project_id))


@router.post("/projects")
async def create_project(name: str = Form(...), code: str = Form(...), institution: str = Form(""),
                         country: str = Form(""), contact_name: str = Form(""), contact_email: str = Form(""),
                         notes: str = Form(""), db: AsyncSession = Depends(get_db),
                         admin: User = Depends(scope("catalogue", "write"))):
    """A new project (anyone may add one; whoever added it, and admins, may change it); `code` (2–6 letters or digits) starts its samples' IDs, so it can't be anyone's initials
    or another project's code (409)."""
    if not name.strip():
        raise HTTPException(status_code=400, detail="The project needs a name.")
    project = Project(created_by_id=admin.id, code=normalize_initials(code))
    await _check_code(db, project.code)
    project_routes._apply_form(project, name, institution, country, contact_name, contact_email, notes)
    db.add(project)
    await db.commit()
    return await _project_record(db, project)


@router.post("/projects/{project_id}")
async def edit_project(project_id: int, name: str | None = Form(None), code: str | None = Form(None),
                       institution: str | None = Form(None), country: str | None = Form(None),
                       contact_name: str | None = Form(None), contact_email: str | None = Form(None),
                       notes: str | None = Form(None), db: AsyncSession = Depends(get_db),
                       user: User = Depends(scope("catalogue", "write"))):
    """Change the fields sent (empty clears an optional one). The code can't change once a sample has it (409).
    Whoever added it, or an admin."""
    project = await project_routes._get(db, project_id)
    if not project_routes.can_edit_project(user, project):
        forbid("Only the person who added this project, or an admin, can change it.")
    if name is not None and not name.strip():
        raise HTTPException(status_code=400, detail="The project needs a name.")
    if code is not None and normalize_initials(code) != project.code:
        if (await project_routes._usage(db)).get(project_id, 0):
            raise HTTPException(status_code=409, detail="The code is in its samples' IDs: it can't change any more.")
        await _check_code(db, normalize_initials(code), project_id)
        project.code = normalize_initials(code)
    project_routes._apply_form(project, *(_sent(v, getattr(project, k)) for k, v in (
        ("name", name), ("institution", institution), ("country", country), ("contact_name", contact_name),
        ("contact_email", contact_email), ("notes", notes))))
    await db.commit()
    return await _project_record(db, project)


@router.post("/projects/{project_id}/delete")
async def delete_project(request: Request, project_id: int, db: AsyncSession = Depends(get_db),
                         admin: User = Depends(scope("catalogue", "write", delete=True))):
    """Delete the project; refused (409) while a sample comes from it. Whoever added it, or an admin."""
    project = await project_routes._get(db, project_id)
    if not project_routes.can_edit_project(admin, project):
        forbid("Only the person who added this project, or an admin, can delete it.")
    used = (await project_routes._usage(db)).get(project_id, 0)
    if used:
        raise HTTPException(status_code=409, detail=_tr(
            "Can't delete '{name}': 1 sample comes from it." if used == 1 else
            "Can't delete '{name}': {n} samples come from it.", name=project.name, n=used))
    log_activity(db, admin, "project_deleted", f"{project.code} {project.name}", detail=via_api(request))
    await db.delete(project)
    await db.commit()
    return {"ok": True, "deleted": project_id}


# ── Equipment ────────────────────────────────────────────────────────────────

def _equipment(e: Equipment, booked: int = 0) -> dict:
    return {"id": e.id, "name": e.name, "location": e.location, "notes": e.notes, "colour": e.colour,
            "responsible": _person(e.responsible), "active": e.active, "weekends": e.weekends, "bookings": booked}


async def _booking_counts(db: AsyncSession) -> dict[int, int]:
    return dict((await db.execute(select(Booking.equipment_id, func.count()).group_by(Booking.equipment_id))).all())


async def _find_equipment(db: AsyncSession, ref: str) -> Equipment:
    """Equipment by id or name (any case)."""
    ref = (ref or "").strip()
    found = (await db.get(Equipment, int(ref)) if ref.isdigit() else (await db.execute(
        select(Equipment).where(func.lower(Equipment.name) == ref.lower()))).scalar_one_or_none())
    if found is None:
        raise HTTPException(status_code=404, detail=f"No equipment {ref or '?'} (give an id or a name)")
    return found


async def _fill_equipment(db: AsyncSession, equipment: Equipment, name, location, notes, colour, responsible,
                          active, weekends) -> None:
    """Set the fields sent (None: kept), through the page's form rules: 400 without a name, 409 for a name taken."""
    if colour is not None and colour.strip() and not re.fullmatch(r"#[0-9a-fA-F]{6}", colour.strip()):
        raise HTTPException(status_code=400, detail="colour is #rrggbb")
    if responsible is not None and responsible.strip():
        responsible = str((await _find_user(db, responsible)).id)
    form = {"name": _sent(name, equipment.name), "location": _sent(location, equipment.location),
            "notes": _sent(notes, equipment.notes), "colour": _sent(colour, equipment.colour).strip(),
            "responsible_id": _sent(responsible, equipment.responsible_id),
            "active": "1" if (equipment.active is not False if active is None else active) else "0",
            "weekends": "1" if (equipment.weekends is not False if weekends is None else weekends) else ""}
    error = await equipment_routes.fill(_tr, db, equipment, form)
    if error:
        raise HTTPException(status_code=409 if form["name"].strip() else 400, detail=error)


@router.get("/equipment")
async def list_equipment(db: AsyncSession = Depends(get_db), user: User = Depends(scope("calendar"))):
    """The equipment people book on the Calendar, retired ones too (`active` false), with how many bookings each has."""
    counts = await _booking_counts(db)
    return {"equipment": [_equipment(e, counts.get(e.id, 0)) for e in await bookings.all_equipment(db)]}


@router.post("/equipment")
async def add_equipment(request: Request, name: str = Form(...), location: str = Form(""), notes: str = Form(""),
                        colour: str = Form(""), responsible: str = Form(""), active: bool = Form(True),
                        weekends: bool = Form(True), db: AsyncSession = Depends(get_db),
                        admin: User = Depends(scope("admin", "write"))):
    """New equipment: `colour` #rrggbb (default: the next in turn), `responsible` a user (id or username; may
    change anyone's booking on it), `weekends` false: no booking may touch a Saturday or Sunday."""
    equipment = await equipment_routes.new(db)
    await _fill_equipment(db, equipment, name, location, notes, colour if colour.strip() else None, responsible,
                          active, weekends)
    db.add(equipment)
    log_activity(db, admin, "equipment_added", equipment.name, detail=via_api(request))
    await db.commit()
    return _equipment(await db.get(Equipment, equipment.id, populate_existing=True))


@router.post("/equipment/{equipment_id}")
async def change_equipment(request: Request, equipment_id: int, name: str | None = Form(None),
                           location: str | None = Form(None), notes: str | None = Form(None),
                           colour: str | None = Form(None), responsible: str | None = Form(None),
                           active: bool | None = Form(None), weekends: bool | None = Form(None),
                           db: AsyncSession = Depends(get_db), admin: User = Depends(scope("admin", "write"))):
    """Change the fields sent; `active` false retires it (kept with its bookings, can't be booked any more),
    `responsible` empty: nobody."""
    equipment = await equipment_routes._equipment(db, equipment_id)
    old = equipment.name
    await _fill_equipment(db, equipment, name, location, notes, colour, responsible, active, weekends)
    log_activity(db, admin, "equipment_changed", equipment.name,
                 detail=via_api(request, f"{old} → {equipment.name}" if old != equipment.name else None))
    await db.commit()
    return _equipment(await db.get(Equipment, equipment_id, populate_existing=True),
                      (await _booking_counts(db)).get(equipment_id, 0))


@router.post("/equipment/{equipment_id}/delete")
async def delete_equipment(request: Request, equipment_id: int, db: AsyncSession = Depends(get_db),
                           admin: User = Depends(scope("admin", "write", delete=True))):
    """Delete equipment nobody has booked; with bookings it's refused (409): retire it instead (active=false)."""
    equipment = await equipment_routes._equipment(db, equipment_id)
    if await equipment_routes.has_bookings(db, equipment_id):
        raise HTTPException(status_code=409, detail=_tr(
            "{name} has bookings: retire it instead, so they stay on the calendar.", name=equipment.name))
    log_activity(db, admin, "equipment_deleted", equipment.name, detail=via_api(request))
    await db.delete(equipment)
    await db.commit()
    return {"ok": True, "deleted": equipment_id}


# ── Bookings ─────────────────────────────────────────────────────────────────

def _booking(b: Booking) -> dict:
    return {"id": b.id, "equipment": {"id": b.equipment.id, "name": b.equipment.name}, "user": _person(b.user),
            "start": b.start.isoformat(timespec="minutes"), "end": b.end.isoformat(timespec="minutes"),
            "all_day": b.all_day, "purpose": b.purpose,
            "samples": [{"id": s.id, "code": s.code} for s in b.samples],
            "url": f"{_base()}/calendar/{b.id}"}


def _moment(text: str, name: str, end: bool = False) -> datetime:
    """YYYY-MM-DD[THH:MM]; a day alone as an `end` takes in the whole day."""
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{name} is YYYY-MM-DD or YYYY-MM-DDTHH:MM")
    return moment + timedelta(days=1) if end and len(text.strip()) == 10 else moment


async def _sample_codes(db: AsyncSession, refs: str) -> str:
    """Samples as the form takes them (their IDs, i.e. codes) from ids or codes, comma-separated."""
    codes = []
    for ref in refs.replace(",", " ").split():
        if ref.isdigit():
            sample = await db.get(Sample, int(ref))
            if sample is None or not sample.code:
                raise HTTPException(status_code=404, detail=f"No sample with id {ref}")
            ref = sample.code
        codes.append(ref)
    return " ".join(codes)


async def _booking_form(db: AsyncSession, booking: Booking | None, equipment, start, end, day, purpose, samples,
                        user) -> dict:
    """The calendar form's values from the API's: what was sent, else the booking's."""
    form = calendar_routes._values(booking) if booking is not None else {
        "equipment_id": "", "start": "", "end": "", "purpose": "", "samples": "", "all_day": "", "day": "",
        "user_id": ""}
    form = {k: str(v) for k, v in form.items()}
    if equipment is not None:
        form["equipment_id"] = str((await _find_equipment(db, equipment)).id)
    if day is not None and day.strip():
        form |= {"all_day": "1", "day": day.strip()}
    elif start is not None or end is not None:
        form["all_day"] = ""
        form["start"] = start if start is not None else form["start"]
        form["end"] = end if end is not None else form["end"]
    if purpose is not None:
        form["purpose"] = purpose
    if samples is not None:
        form["samples"] = await _sample_codes(db, samples)
    if user is not None and user.strip():
        form["user_id"] = str((await _find_user(db, user)).id)
    return form


async def _read_booking(db: AsyncSession, admin: User, booking: Booking | None, form: dict):
    """The calendar's checks: 409 on a clash with another booking, 400 for anything else."""
    values, equipment, start, end, samples, booker, error = await calendar_routes.read(_tr, db, admin, booking, form)
    if error:
        clash = (equipment is not None and start is not None and end is not None and end > start
                 and await bookings.clash(db, equipment.id, start, end, booking.id if booking else None))
        raise HTTPException(status_code=409 if clash else 400, detail=error)
    return values, equipment, start, end, samples, booker


@router.get("/bookings")
async def list_bookings(start: str = "", end: str = "", equipment: list[str] = Query([]), user: str = "",
                        db: AsyncSession = Depends(get_db), me: User = Depends(scope("calendar"))):
    """Bookings that overlap `start`–`end` (YYYY-MM-DD or YYYY-MM-DDTHH:MM; a day alone as `end` takes in that
    day; default: from today, a week), on the `equipment` given (repeat it; ids or names; none: all),
    and only `user`'s (id or username) if given."""
    since = _moment(start, "start") if start.strip() else datetime.combine(date.today(), datetime.min.time())
    until = _moment(end, "end", end=True) if end.strip() else since + timedelta(days=7)
    if until <= since:
        raise HTTPException(status_code=400, detail="end must be after start")
    ids = [(await _find_equipment(db, e)).id for e in equipment if e.strip()] or None
    found = await bookings.between(db, since, until, ids)
    if user.strip():
        person = await _find_user(db, user)
        found = [b for b in found if b.user_id == person.id]
    return {"start": since.isoformat(timespec="minutes"), "end": until.isoformat(timespec="minutes"),
            "bookings": [_booking(b) for b in found]}


@router.get("/bookings/{booking_id}")
async def get_booking(booking_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("calendar"))):
    """One booking."""
    return _booking(await calendar_routes._booking(db, booking_id))


@router.post("/bookings")
async def create_booking(request: Request, equipment: str = Form(...), start: str | None = Form(None),
                         end: str | None = Form(None), day: str | None = Form(None), purpose: str = Form(""),
                         samples: str = Form(""), user: str = Form(""), db: AsyncSession = Depends(get_db),
                         admin: User = Depends(scope("calendar", "write"))):
    """Book `equipment` (id or name) from `start` to `end` (YYYY-MM-DDTHH:MM, lab time), or all `day`
    (YYYY-MM-DD: 08:00–20:00), naming `samples` (ids or IDs, comma-separated). A clash is refused (409).
    Admins may book for `user` (id or username; default themselves: someone else is told by e-mail and
    it's logged)."""
    if user.strip() and not admin.is_admin:
        need_admin(admin)
    form = await _booking_form(db, None, equipment, start, end, day, purpose, samples, user)
    form["user_id"] = form["user_id"] or str(admin.id)
    values, eq, since, until, chosen, booker = await _read_booking(db, admin, None, form)
    booking = await calendar_routes.book(db, admin, booker, eq, since, until, values["purpose"], chosen,
                                         note=lambda d: via_api(request, d))
    await db.commit()
    return _booking(booking)


@router.post("/bookings/{booking_id}")
async def change_booking(request: Request, booking_id: int, equipment: str | None = Form(None),
                         start: str | None = Form(None), end: str | None = Form(None), day: str | None = Form(None),
                         purpose: str | None = Form(None), samples: str | None = Form(None),
                         user: str | None = Form(None), db: AsyncSession = Depends(get_db),
                         admin: User = Depends(scope("calendar", "write"))):
    """Change what is sent (as for a new booking; `samples` replaces the list, empty: none; `user`, admins
    only, gives it to someone else). Its booker, the equipment's responsible or an admin may. The booker,
    if not the key's owner, is told and it's logged."""
    booking = await calendar_routes._booking(db, booking_id)
    if not bookings.can_change(admin, booking):
        forbid("Only who booked it, the person responsible or an admin can change it.")
    if user is not None and user.strip() and not admin.is_admin:
        need_admin(admin)
    form = await _booking_form(db, booking, equipment, start, end, day, purpose, samples, user)
    values, eq, since, until, chosen, booker = await _read_booking(db, admin, booking, form)
    await calendar_routes.change(db, admin, booking, booker, eq, since, until, values["purpose"], chosen,
                                 note=lambda d: via_api(request, d))
    await db.commit()
    return _booking(booking)


@router.post("/bookings/{booking_id}/delete")
async def cancel_booking(request: Request, booking_id: int, db: AsyncSession = Depends(get_db),
                         admin: User = Depends(scope("calendar", "write", delete=True))):
    """Cancel the booking (its booker, the equipment's responsible or an admin); its booker, if not the key's
    owner, is told and it's logged."""
    booking = await calendar_routes._booking(db, booking_id)
    if not bookings.can_change(admin, booking):
        forbid("Only who booked it, the person responsible or an admin can cancel it.")
    await calendar_routes.cancel(db, admin, booking, note=lambda d: via_api(request, d))
    await db.commit()
    return {"ok": True, "cancelled": booking_id}


# ── Procedures ───────────────────────────────────────────────────────────────

def _procedure(p: Procedure) -> dict:
    return {"id": p.id, "title": p.title, "technique": p.technique, "technique_key": p.technique_key or None,
            "summary": p.summary, "visibility": p.visibility, "owners": [_person(o.user) for o in p.owners],
            "added_by": _person(p.created_by), "url": f"{_base()}/procedures/{p.id}"}


async def _procedure_or_404(db: AsyncSession, procedure_id: int, fresh: bool = False) -> Procedure:
    procedure = await db.get(Procedure, procedure_id, populate_existing=fresh)
    if procedure is None:
        raise HTTPException(status_code=404, detail="Procedure not found")
    return procedure


async def _procedure_record(db: AsyncSession, admin: User, procedure_id: int) -> dict:
    """The procedure with its text, files and the entries that followed it."""
    procedure = await _procedure_or_404(db, procedure_id, fresh=True)
    uses = (await procedure_routes._uses(db, admin, [procedure_id]))[procedure_id]
    return _procedure(procedure) | {
        "text": procedure.text,
        "files": [_file(a) for a in await procedure_routes._attachments(db, procedure_id)],
        "used_by": [{"sample": {"id": u["sample"].id, "code": u["sample"].code}, "kind": u["kind"], "id": u["id"],
                     "type": u["type"], "date": u["date"].isoformat() if u["date"] else None,
                     "planned": u["planned"]} for u in uses]}


async def _technique(db: AsyncSession, procedure: Procedure, key: str) -> None:
    await apply_technique(db, procedure, key.strip())
    if key.strip() and not procedure.technique_key:
        raise HTTPException(status_code=400, detail="technique is step:<type id> or analysis:<type id>, "
                                                    "or empty for a general procedure")


async def _save_procedure_files(db: AsyncSession, admin: User, procedure: Procedure, photos, files) -> None:
    """As the form does: photos may be downscaled, and ![alt](pasted:<a photo's name>) in the text shows it."""
    await procedure_routes._save_files(db, admin, procedure, MultiDict(
        [("photos", f) for f in photos] + [("files", f) for f in files]))


@router.get("/procedures")
async def list_procedures(db: AsyncSession = Depends(get_db), user: User = Depends(scope("procedures"))):
    """The procedures you can see, by technique then title (its text and files at /procedures/{id})."""
    return {"procedures": [_procedure(p) for p in await visible_procedures(db, user)]}


@router.get("/procedures/{procedure_id}")
async def get_procedure(procedure_id: int, db: AsyncSession = Depends(get_db),
                        admin: User = Depends(scope("procedures"))):
    """The procedure: its text (Markdown), files, and the steps and analyses that say they followed it."""
    await load_procedure(db, procedure_id, admin)
    return await _procedure_record(db, admin, procedure_id)


@router.post("/procedures")
async def create_procedure(title: str = Form(...), summary: str = Form(""), text: str = Form(""),
                           technique: str = Form(""), visibility: str = Form("team"), owners: str = Form(""),
                           photos: list[UploadFile | str] = File([]), files: list[UploadFile | str] = File([]),
                           db: AsyncSession = Depends(get_db), admin: User = Depends(scope("procedures", "write"))):
    """A new procedure: `text` in Markdown (a photo sent as `photos` is shown where it has
    ![alt](pasted:<its file name>)), `technique` step:<type id> / analysis:<type id> or empty (general),
    `owners` its co-owners (ids or usernames, comma-separated; none: the key's owner, who, if not an admin,
    is always one)."""
    if not title.strip():
        raise HTTPException(status_code=400, detail="The procedure needs a title.")
    if visibility not in VISIBILITY:
        raise HTTPException(status_code=400, detail=f"visibility is one of: {', '.join(VISIBILITY)}")
    procedure = Procedure(title=title.strip(), summary=summary.strip() or None, text=text.strip() or None,
                          visibility=visibility, created_by_id=admin.id)
    await _technique(db, procedure, technique)
    people = [await _find_user(db, x) for x in owners.split(",") if x.strip()] or [admin]
    if not admin.is_admin and admin.id not in {p.id for p in people}:
        people.insert(0, admin)
    procedure.owners = [ProcedureOwner(user_id=uid) for uid in dict.fromkeys(p.id for p in people)]
    db.add(procedure)
    await db.flush()
    await _save_procedure_files(db, admin, procedure, photos, files)
    await db.commit()
    return await _procedure_record(db, admin, procedure.id)


@router.post("/procedures/{procedure_id}")
async def edit_procedure(request: Request, procedure_id: int, title: str | None = Form(None),
                         summary: str | None = Form(None), text: str | None = Form(None),
                         technique: str | None = Form(None), visibility: str | None = Form(None),
                         photos: list[UploadFile | str] = File([]), files: list[UploadFile | str] = File([]),
                         db: AsyncSession = Depends(get_db), admin: User = Depends(scope("procedures", "write"))):
    """Change what is sent (empty clears summary, text or technique) and add any files sent.
    A change of visibility is logged. Co-owners (and admins)."""
    procedure = await load_procedure(db, procedure_id, admin, "owner")
    if title is not None:
        if not title.strip():
            raise HTTPException(status_code=400, detail="The procedure needs a title.")
        procedure.title = title.strip()
    if summary is not None:
        procedure.summary = summary.strip() or None
    if text is not None:
        procedure.text = text.strip() or None
    if technique is not None:
        await _technique(db, procedure, technique)
    if visibility is not None and visibility != procedure.visibility:
        if visibility not in VISIBILITY:
            raise HTTPException(status_code=400, detail=f"visibility is one of: {', '.join(VISIBILITY)}")
        log_activity(db, admin, "procedure_visibility", procedure.title,
                     detail=via_api(request, f"{procedure.visibility} → {visibility}"))
        procedure.visibility = visibility
    await _save_procedure_files(db, admin, procedure, photos, files)
    await db.commit()
    return await _procedure_record(db, admin, procedure_id)


@router.post("/procedures/{procedure_id}/delete")
async def delete_procedure(request: Request, procedure_id: int, confirm: str = Form(""),
                           db: AsyncSession = Depends(get_db),
                           admin: User = Depends(scope("procedures", "write", delete=True))):
    """Delete the procedure and its files (the entries that followed it stay, without it). Send confirm=<its id>.
    Co-owners (and admins)."""
    procedure = await load_procedure(db, procedure_id, admin, "owner")
    if confirm.strip() != str(procedure.id):
        raise HTTPException(status_code=400,
                            detail=f"Send confirm={procedure.id} to delete the procedure '{procedure.title}'.")
    log_activity(db, admin, "procedure_deleted", procedure.title, detail=via_api(request))
    await procedure_routes.remove(db, procedure)
    await db.commit()
    return {"ok": True, "deleted": procedure_id}


def _owners(procedure: Procedure) -> dict:
    return {"owners": [_person(o.user) for o in procedure.owners]}


@router.post("/procedures/{procedure_id}/owners")
async def add_procedure_owner(request: Request, procedure_id: int, user: str = Form(...),
                              db: AsyncSession = Depends(get_db), admin: User = Depends(scope("procedures", "write"))):
    """Make `user` (id or username) a co-owner: they may change it. Co-owners (and admins)."""
    procedure = await load_procedure(db, procedure_id, admin, "owner")
    person = await _find_user(db, user)
    if all(o.user_id != person.id for o in procedure.owners):
        procedure.owners.append(ProcedureOwner(user_id=person.id, user=person))
        log_activity(db, admin, "procedure_owner_added", procedure.title, person,
                     detail=via_api(request, person.username))
        await db.commit()
    return _owners(procedure)


@router.post("/procedures/{procedure_id}/owners/{user}/delete")
async def remove_procedure_owner(request: Request, procedure_id: int, user: str, db: AsyncSession = Depends(get_db),
                                 admin: User = Depends(scope("procedures", "write"))):
    """`user` (id or username) is no longer a co-owner; a procedure keeps at least one. Co-owners (and admins)."""
    procedure = await load_procedure(db, procedure_id, admin, "owner")
    person = await _find_user(db, user)
    owner = next((o for o in procedure.owners if o.user_id == person.id), None)
    if owner is None:
        raise HTTPException(status_code=404, detail=f"{person.display_name} isn't a co-owner of this procedure.")
    if len(procedure.owners) == 1:
        raise HTTPException(status_code=400, detail="A procedure needs at least one co-owner.")
    procedure.owners.remove(owner)
    log_activity(db, admin, "procedure_owner_removed", procedure.title, person,
                 detail=via_api(request, person.username))
    await db.commit()
    return _owners(procedure)


async def _procedure_files(db: AsyncSession, procedure_id: int) -> dict:
    return {"files": [_file(a) for a in await procedure_routes._attachments(db, procedure_id)]}


@router.get("/procedures/{procedure_id}/files")
async def procedure_files(procedure_id: int, db: AsyncSession = Depends(get_db),
                          user: User = Depends(scope("procedures"))):
    """The procedure's files."""
    await load_procedure(db, procedure_id, user)
    return await _procedure_files(db, procedure_id)


@router.post("/procedures/{procedure_id}/files")
async def upload_procedure_files(procedure_id: int, photos: list[UploadFile | str] = File([]),
                                 files: list[UploadFile | str] = File([]), db: AsyncSession = Depends(get_db),
                                 admin: User = Depends(scope("procedures", "write"))):
    """Add `files` (kept as they are) and `photos` (may be downscaled). Co-owners (and admins)."""
    procedure = await load_procedure(db, procedure_id, admin, "owner")
    if not chosen_files(photos) and not chosen_files(files):
        raise HTTPException(status_code=400, detail="Send the files as 'files' (or 'photos')")
    await _save_procedure_files(db, admin, procedure, photos, files)
    await db.commit()
    return await _procedure_files(db, procedure_id)


@router.post("/procedures/{procedure_id}/files/{attachment_id}/delete")
async def delete_procedure_file(procedure_id: int, attachment_id: int, db: AsyncSession = Depends(get_db),
                                user: User = Depends(scope("procedures", "write", delete=True))):
    """Delete one of the procedure's files. Co-owners (and admins)."""
    await load_procedure(db, procedure_id, user, "owner")
    attachment = await db.get(Attachment, attachment_id)
    if attachment is None or attachment.entity_type != PROCEDURE_FILES or attachment.entity_id != procedure_id:
        raise HTTPException(status_code=404, detail="That file isn't one of this procedure's")
    await delete_attachment(attachment, db)
    await db.commit()
    return await _procedure_files(db, procedure_id)


# ── Suggestions ──────────────────────────────────────────────────────────────

def _suggestion(s: Suggestion, replies: bool = False) -> dict:
    found = {"id": s.id, "kind": s.kind, "text": s.text, "page": s.page, "author": _person(s.user),
             "solved": s.solved, "solved_at": s.solved_at.isoformat() if s.solved_at else None,
             "created_at": s.created_at.isoformat() if s.created_at else None, "replies": len(s.replies)}
    if replies:
        found["replies"] = [{"id": r.id, "author": _person(r.user), "text": r.text,
                             "created_at": r.created_at.isoformat() if r.created_at else None} for r in s.replies]
    return found


async def _suggestion_or_404(db: AsyncSession, suggestion_id: int, fresh: bool = False,
                             user: User | None = None) -> Suggestion:
    """The suggestion; with `user`, 403 unless they are an admin or its author (as on the pages)."""
    suggestion = await db.get(Suggestion, suggestion_id, populate_existing=fresh)
    if suggestion is None:
        raise HTTPException(status_code=404, detail="Suggestion not found")
    if user is not None and not (user.is_admin or suggestion.user_id == user.id):
        forbid("Only admins and its author can see this suggestion.")
    return suggestion


@router.get("/suggestions")
async def suggestions_inbox(status: str = "open", db: AsyncSession = Depends(get_db),
                            user: User = Depends(scope("suggestions"))):
    """The admins' inbox (for anyone else, their own suggestions): `status` open (default), solved or all;
    newest first."""
    if status not in suggestion_routes.STATUS_FILTERS:
        raise HTTPException(status_code=400, detail=f"status is one of: {', '.join(suggestion_routes.STATUS_FILTERS)}")
    q = select(Suggestion).order_by(Suggestion.id.desc())
    counting = select(Suggestion.solved, func.count()).group_by(Suggestion.solved)
    if not user.is_admin:
        q, counting = q.where(Suggestion.user_id == user.id), counting.where(Suggestion.user_id == user.id)
    if status != "all":
        q = q.where(Suggestion.solved.is_(status == "solved"))
    counts = dict((await db.execute(counting)).all())
    return {"counts": {"open": counts.get(False, 0), "solved": counts.get(True, 0), "all": sum(counts.values())},
            "suggestions": [_suggestion(s) for s in (await db.execute(q)).scalars().all()]}


@router.get("/suggestions/{suggestion_id}")
async def get_suggestion(suggestion_id: int, db: AsyncSession = Depends(get_db),
                         user: User = Depends(scope("suggestions"))):
    """The suggestion with its thread of replies (admins, or its author)."""
    return _suggestion(await _suggestion_or_404(db, suggestion_id, user=user), replies=True)


@router.post("/suggestions")
async def send_suggestion(text: str = Form(...), kind: str = Form("idea"), page: str = Form(""),
                          db: AsyncSession = Depends(get_db), admin: User = Depends(scope("suggestions", "write"))):
    """A suggestion from the key's owner: `kind` idea / problem / question, `page` the path it's about."""
    if not text.strip():
        raise HTTPException(status_code=400, detail="Please write something before sending.")
    if kind not in SUGGESTION_KINDS:
        raise HTTPException(status_code=400, detail=f"kind is one of: {', '.join(SUGGESTION_KINDS)}")
    suggestion = Suggestion(user_id=admin.id, kind=kind, text=text.strip(), page=suggestion_routes._safe_page(page),
                            author_seen_at=func.now())
    db.add(suggestion)
    await db.commit()
    return _suggestion(await _suggestion_or_404(db, suggestion.id, fresh=True), replies=True)


@router.post("/suggestions/{suggestion_id}/reply")
async def reply_to_suggestion(request: Request, suggestion_id: int, text: str = Form(...),
                              db: AsyncSession = Depends(get_db), admin: User = Depends(scope("suggestions", "write"))):
    """Add the key's owner's reply to the thread (admins, or its author; the author sees it on their
    Suggestions page)."""
    await _suggestion_or_404(db, suggestion_id, user=admin)
    if not text.strip():
        raise HTTPException(status_code=400, detail="The reply is empty.")
    await suggestion_routes.reply(request, suggestion_id, text, "/suggestions", db, admin)
    return _suggestion(await _suggestion_or_404(db, suggestion_id, fresh=True), replies=True)


@router.post("/suggestions/{suggestion_id}/status")
async def suggestion_status(suggestion_id: int, solved: bool = Form(...), db: AsyncSession = Depends(get_db),
                            admin: User = Depends(scope("admin", "write"))):
    """Mark it solved (`solved` true) or open again (false)."""
    await _suggestion_or_404(db, suggestion_id)
    await suggestion_routes.set_status(suggestion_id, "1" if solved else "0", "/admin/suggestions", db, admin)
    return _suggestion(await _suggestion_or_404(db, suggestion_id, fresh=True), replies=True)

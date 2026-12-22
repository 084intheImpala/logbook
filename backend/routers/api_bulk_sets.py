"""The API (see backend/routers/api.py for the rules every route follows): bulk sets and membranes.

Bulk sets are the boxes of pieces of the substrate library (backend/bulk_sets.py): their details are the
catalogue topic; taking pieces out of the box, putting them back and adding membranes change samples,
so they are the samples topic. Each route calls the same code as the pages, with the same rights.
"""
import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import manifestos, bulk_sets, membranes
from backend.api_keys import forbid, require_api_key, scope
from backend.auth import in_owner_team, is_owner
from backend.choices import LOCATION_LIST, remember
from backend.database import get_db
from backend.lineage import MEMBRANES_TYPE_NAME
from backend.models import BulkSet, ProcessStep, ProcessStepType, Sample, Substrate, Team, User
from backend.params import parse_date
from backend.performers import apply_performer
from backend.routers import bulk_sets as bulk_set_routes
from backend.routers.api import _base, _find_user, _one, _person, _sample
from backend.sample_backup import bulk_set_documents
from backend.sample_import import _english as _tr   # messages in English, the API's language
from backend.utils import chosen_files, save_upload

router = APIRouter(prefix="/api/v1", tags=["api"], dependencies=[Depends(require_api_key)])


def _error(e) -> HTTPException:
    return HTTPException(status_code=400, detail=_tr(e.text, **e.values))


async def _record(db: AsyncSession, bulk_set: BulkSet) -> dict:
    (_, doc), = await bulk_set_documents(db, [bulk_set.id])
    doc.pop("format", None), doc.pop("written_at", None)
    return doc | {"url": f"{_base()}/bulk-sets/{bulk_set.id}"}


@router.get("/bulk-sets")
async def list_sets(db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue"))):
    """The bulk sets (boxes): code, the library substrate they hold, material, team, how many pieces they came
    with and how many are in the box."""
    counts = await bulk_sets.counts(db)
    sets = (await db.execute(select(BulkSet).order_by(BulkSet.code))).scalars().all()
    return {"bulk_sets": [{
        "id": s.id, "code": s.code, "substrate": s.substrate.name if s.substrate else None, "material": s.material, "orientation": s.orientation, "size": s.size, "storage": s.storage,
        "place": s.place.label if s.place else None, "storage_note": s.storage_note,
        "team": s.team.name if s.team else None, "initial_count": s.initial_count, "count_known": s.count_known, "missing": s.missing_count,
        "in_box": bulk_sets.in_box(s, counts.get(s.id, {}).get("out", 0)),
        "url": f"{_base()}/bulk-sets/{s.id}"} for s in sets]}


@router.get("/bulk-sets/find")
async def find_set(dopant: str = "", orientation: str = "", thickness_um: str = "", written: str = "",
                   db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue"))):
    """The sets a bulk piece you can't place could be from, best first, with why: what is known about it, at least one of
    `dopant` (e.g. Fe, undoped), `orientation`, `thickness_um` and `written` (what can be read on it or its box)."""
    if not any(x.strip() for x in (dopant, orientation, thickness_um, written)):
        raise HTTPException(status_code=400, detail="Give at least one of: dopant, orientation, thickness_um, written.")
    sets = list((await db.execute(select(BulkSet).order_by(BulkSet.code))).scalars())
    counts = await bulk_sets.counts(db)
    return {"matches": [{"id": s.id, "code": s.code, "material": s.material, "orientation": s.orientation,
                         "thickness_um": s.thickness_um, "why": why, "missing": s.missing_count,
                         "in_box": bulk_sets.in_box(s, counts.get(s.id, {}).get("out", 0)),
                         "can_use": bulk_sets.can_use(user, s)}
                        for s, why in bulk_sets.suggest(sets, dopant, orientation, thickness_um, written)]}


@router.post("/bulk-sets/find/new")
async def add_unplaced(dopant: str = Form(""), orientation: str = Form(""), thickness_um: str = Form(""),
                       written: str = Form(""), label: str = Form(""), db: AsyncSession = Depends(get_db),
                       user: User = Depends(scope("samples", "write"))):
    """A bulk piece none of the sets fits: a bulk sample of your team, tagged as from an unknown set, with what is known
    about it (as for /bulk-sets/find) in its description. Members of the team."""
    q = {"dopant": dopant.strip(), "orientation": orientation.strip(), "thickness_um": thickness_um.strip(),
         "written": written.strip()}
    sample, _, error = await bulk_set_routes.add_unplaced(db, user, q, label.strip(), _tr)
    if error:
        raise HTTPException(status_code=400, detail=error)
    await db.commit()
    return _sample(await _one(db, sample.id, user))


@router.post("/bulk-sets/{set_id}/found")
async def found_piece(set_id: int, label: str = Form(""), db: AsyncSession = Depends(get_db),
                      user: User = Depends(scope("samples", "write"))):
    """A piece that turned up is one of this set's: recorded as a bulk sample of the set's team, off the missing ones.
    Members of the set's team and admins."""
    bulk_set = await bulk_set_routes.get_set(db, set_id)
    if not bulk_sets.can_use(user, bulk_set):
        forbid("Only the set's team can add pieces to it.")
    try:
        piece = await bulk_sets.found(db, user, bulk_set)
    except bulk_sets.BulkError as e:
        await db.rollback()
        raise _error(e)
    piece.label = label.strip()[:200] or None
    await db.commit()
    return _sample(await _one(db, piece.id, user))


@router.get("/bulk-sets/{set_id}")
async def get_set(set_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue"))):
    """One set: its details, files, and its pieces in the logbook (out, or used and put back) with their owners."""
    return await _record(db, await bulk_set_routes.get_set(db, set_id))


async def _fields(request: Request, db: AsyncSession) -> dict:
    form = await request.form()
    data = {k: str(form[k]) for k in (*bulk_set_routes.FIELDS, "storage") if k in form and k != "team_id"}
    if "substrate" in form:   # the library kind the box holds: id or name; empty: none
        ref = str(form["substrate"]).strip()
        kind = ((await db.get(Substrate, int(ref)) if ref.isdigit() else
                 (await db.execute(select(Substrate).where(Substrate.name == ref))).scalar_one_or_none()) if ref else None)
        if ref and kind is None:
            raise HTTPException(status_code=404, detail=f"No substrate {ref}")
        data["substrate_id"] = str(kind.id) if kind else ""
    if "place" in form:   # id or label ("Marco Peres' office › Box A"); empty: none
        ref = str(form["place"]).strip()
        place = await manifestos.find_place(db, ref) if ref else None
        if ref and place is None:
            raise HTTPException(status_code=404, detail=f"No place {ref}")
        data["place_id"] = str(place.id) if place else ""
    return data


async def _team(db: AsyncSession, ref: str | None, data: dict) -> None:
    """`team`: a team's name or id (empty: none), as the form's team_id."""
    if ref is None:
        return
    ref = ref.strip()
    team = (await db.get(Team, int(ref)) if ref.isdigit() else
            (await db.execute(select(Team).where(Team.name == ref))).scalar_one_or_none()) if ref else None
    if ref and team is None:
        raise HTTPException(status_code=404, detail=f"No team {ref}")
    data["team_id"] = str(team.id) if team else ""


@router.post("/bulk-sets")
async def create_set(request: Request, team: str | None = Form(None), files: list[UploadFile | str] = File([]),
                     db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue", "write"))):
    """A new bulk set: `code` (as on the box; its pieces are <code>-1, -2…), `substrate` (the library kind it holds:
    name or id), `material` (exactly what is in it; default the substrate's), `initial_count`
    (pieces it came with), `team` (name or id: the box is theirs), and optionally `orientation`,
    `thickness_um`, `polishing`, `size`, `supplier`, `batch_no`, `place` (where the box is: a place from the list, id or label, e.g. "Marco Peres' office › Box A"),
    `storage_note` (where in it, e.g. "sleeve 010"; `storage` is taken as this too), `missing_count` (delivered but not in the box nor
    in the logbook), `count_known` (false: how many it came with isn't known, shown "of ?"), `received_on` (YYYY-MM-DD), `notes`, `files`."""
    data = await _fields(request, db)
    await _team(db, team, data)
    bulk_set = BulkSet(created_by_id=user.id)
    if (error := await bulk_sets.apply(db, bulk_set, data)) is not None:
        raise _error(error)
    db.add(bulk_set)
    await db.flush()
    for f in chosen_files(files):
        await save_upload(f, bulk_sets.FILES, bulk_set.id, db, uploaded_by=user.username)
    await db.commit()
    return await _record(db, bulk_set)


@router.post("/bulk-sets/{set_id}")
async def edit_set(request: Request, set_id: int, team: str | None = Form(None), files: list[UploadFile | str] = File([]),
                   db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue", "write"))):
    """Change the fields sent (as for a new set) and add any `files`. Its team, whoever added it, or an admin.
    The code can't change once pieces were taken out; the count can't drop below them."""
    bulk_set = await bulk_set_routes.get_set(db, set_id)
    if not bulk_sets.can_edit(user, bulk_set):
        forbid("Only the set's team, whoever added it, or an admin can change it.")
    data = await _fields(request, db)
    await _team(db, team, data)
    if (error := await bulk_sets.apply(db, bulk_set, data)) is not None:
        raise _error(error)
    for f in chosen_files(files):
        await save_upload(f, bulk_sets.FILES, bulk_set.id, db, uploaded_by=user.username)
    await db.commit()
    return await _record(db, bulk_set)


@router.post("/bulk-sets/{set_id}/delete")
async def delete_set(set_id: int, db: AsyncSession = Depends(get_db),
                     user: User = Depends(scope("catalogue", "write", delete=True))):
    """Delete the set and its files; refused (409) while any of its pieces is in the logbook."""
    bulk_set = await bulk_set_routes.get_set(db, set_id)
    if not bulk_sets.can_edit(user, bulk_set):
        forbid("Only the set's team, whoever added it, or an admin can delete it.")
    code = bulk_set.code
    if (error := await bulk_sets.remove(db, user, bulk_set)) is not None:
        raise HTTPException(status_code=409, detail=_tr(error.text, **error.values))
    await db.commit()
    return {"deleted": code}


@router.post("/bulk-sets/{set_id}/take")
async def take(set_id: int, count: int = Form(0), owner: str = Form(""), returned: str = Form(""),
               as_: str = Form("bulk", alias="as"),
               db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples", "write"))):
    """Take pieces out of the box: `count` unused ones (numbered on from the lowest free) and/or the used ones
    put back earlier named in `returned` (IDs, comma separated), for `owner` (id or username; "team" keeps
    them in the set's team; default you), `as` "bulk" (bulk samples <code>-<n>, the default) or "film" (to
    grow a film on: thin-film samples with the owner's usual ID, on the box's substrate). Members of the
    set's team and admins. Returns the pieces."""
    bulk_set = await bulk_set_routes.get_set(db, set_id)
    person = None if owner.strip() in ("", "team") else await _find_user(db, owner)
    wanted = {c.strip() for c in returned.split(",") if c.strip()}
    back = [p for p in await bulk_sets.pieces(db, set_id) if p.code in wanted]
    if len(back) != len(wanted):
        raise HTTPException(status_code=400, detail="returned: only IDs of this set's pieces that are back in the box")
    try:
        if as_ not in ("bulk", "film"):
            raise HTTPException(status_code=400, detail='as: "bulk" or "film"')
        made = await bulk_sets.take(db, user, bulk_set, count, person, keep_in_team=owner.strip() == "team",
                                    returned=back, film=as_ == "film")
    except bulk_sets.BulkError as e:
        if not bulk_sets.can_use(user, bulk_set):
            forbid(_tr(e.text, **e.values))
        raise _error(e)
    await db.commit()
    return {"pieces": [{"id": p.id, "code": p.code, "sample_type": p.sample_type, "piece": p.bulk_piece_no, "owner": _person(p.owner),
                        "owner_team": bulk_set.team.name if p.owner_id is None and bulk_set.team else None,
                        "url": f"{_base()}/samples/{p.id}"} for p in made]}


@router.post("/bulk-sets/{set_id}/link")
async def link(set_id: int, sample: str = Form(...), piece: str = Form(""), db: AsyncSession = Depends(get_db),
               user: User = Depends(scope("samples", "write"))):
    """Link a bulk sample already in the logbook (recorded before the set was added) to the set as one of its
    pieces: `sample` (its ID or id), `piece` (a number; default the lowest free). It keeps its ID, owner and
    history, and uses up one unused piece. Members of the set's team and admins, who can edit the sample."""
    bulk_set = await bulk_set_routes.get_set(db, set_id)
    found = await bulk_set_routes.find_sample(db, sample)
    if found is None:
        raise HTTPException(status_code=404, detail=f"No sample {sample.strip()}")
    found = await _one(db, found.id, user, "edit")
    try:
        n = await bulk_sets.link(db, user, bulk_set, found, int(piece) if piece.strip().isdigit() else None)
    except bulk_sets.BulkError as e:
        if not bulk_sets.can_use(user, bulk_set):
            forbid(_tr(e.text, **e.values))
        raise _error(e)
    await db.commit()
    return {"sample": found.code, "bulk_set": bulk_set.code, "piece": n, "url": f"{_base()}/samples/{found.id}"}


@router.post("/samples/{sample_id}/unlink")
async def unlink(sample_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("samples", "write"))):
    """Undo a link: the sample is no longer a piece of its bulk set (only linked samples, not pieces taken out
    of the box). Nothing else about it changes."""
    piece = await _one(db, sample_id, user, "edit")
    try:
        bulk_set = await bulk_sets.unlink(db, user, piece)
    except bulk_sets.BulkError as e:
        if piece.bulk_set and not bulk_sets.can_use(user, piece.bulk_set):
            forbid(_tr(e.text, **e.values))
        raise _error(e)
    await db.commit()
    return {"sample": piece.code, "unlinked_from": bulk_set.code}


@router.post("/samples/{sample_id}/put-back")
async def put_back(request: Request, sample_id: int, db: AsyncSession = Depends(get_db),
                   user: User = Depends(scope("samples", "write"))):
    """Put a piece back in its set's box, as its page does: if nothing was recorded on it, it is deleted
    (the key needs delete) and its number is free again; otherwise it stays, the set team's, marked in the box."""
    piece = await _one(db, sample_id, user, "view")
    if not (is_owner(user, piece) or in_owner_team(user, piece)):
        forbid("Only the piece's owner can put it back in the box.")
    if piece.bulk_set and not piece.in_box and not await bulk_sets.used(db, piece) \
            and not request.state.api_key_obj.can_delete:
        forbid("Nothing was recorded on this piece, so putting it back deletes it: this key can't delete.")
    code = piece.code
    try:
        what = await bulk_sets.put_back(db, user, piece)
    except bulk_sets.BulkError as e:
        if piece.bulk_set and not bulk_sets.can_use(user, piece.bulk_set):
            forbid(_tr(e.text, **e.values))
        raise _error(e)
    await db.commit()
    return {"code": code, "result": what}   # "deleted" | "kept"


async def _membranes(request: Request, db: AsyncSession, user: User, sample: Sample, step: ProcessStep | None,
                     sources: str, parameters: str, performed_at: str, notes: str, location: str, performer: str):
    found: dict[int, int] = {}
    for part in (p.strip() for p in sources.split(",") if p.strip()):
        code, _, n = part.rpartition(":")
        if not code or not n.strip().isdigit():
            raise HTTPException(status_code=400, detail='sources: "ID:count, ID:count" (e.g. "LN-24-03-4:3")')
        src = (await db.execute(select(Sample).where(Sample.code == code.strip()))).scalar_one_or_none()
        if src is None:
            raise HTTPException(status_code=404, detail=f"No sample {code.strip()}")
        found[src.id] = int(n)
    try:
        params = json.loads(parameters) if parameters.strip() else {}
        assert isinstance(params, dict)
    except (ValueError, AssertionError):
        raise HTTPException(status_code=400, detail='parameters: a JSON object, e.g. {"method": "Crystal ion slicing", "thickness": 600}')
    try:
        step = await membranes.save(db, user, sample, step, found, params, parse_date(performed_at), notes,
                                    location.strip())
    except membranes.MembraneError as e:
        raise _error(e)
    if performer.strip():
        await apply_performer(db, step, str((await _find_user(db, performer)).id), "")
    elif step.performer_id is None and not step.performed_by:
        step.performer_id = user.id
    picked = [(LOCATION_LIST, location.strip())]
    if params.get("method"):
        picked.append(("membrane_method", str(params["method"])))
    await remember(db, picked, user.id)
    await db.commit()
    rows = (await membranes.sources_of(db, [step.id])).get(step.id, [])
    return {"step_id": step.id, "sample": sample.code, "parameters": step.parameters, "performed_at": step.performed_at,
            "membranes_from": [{"sample": m.source.code if m.source else None, "count": m.count} for m in rows],
            "url": f"{_base()}/samples/{sample.id}#step-{step.id}"}


@router.post("/samples/{sample_id}/membranes")
async def add_membranes(request: Request, sample_id: int, sources: str = Form(...), parameters: str = Form(""),
                        performed_at: str = Form(""), notes: str = Form(""), location: str = Form(""),
                        performer: str = Form(""), db: AsyncSession = Depends(get_db),
                        user: User = Depends(scope("samples", "write"))):
    """An "Add membranes" step on the sample: `sources` "ID:count, …" (bulk samples you can see, e.g. implanted
    pieces of a bulk set), `parameters` as JSON (`method`, `thickness` in nm), `performed_at` YYYY-MM-DD, `notes`,
    `location`, `performer` (id or username; default you). Anyone who can edit the sample."""
    sample = await _one(db, sample_id, user, "edit")
    return await _membranes(request, db, user, sample, None, sources, parameters, performed_at, notes, location, performer)


@router.post("/samples/{sample_id}/membranes/{step_id}")
async def edit_membranes(request: Request, sample_id: int, step_id: int, sources: str = Form(...),
                         parameters: str = Form(""), performed_at: str = Form(""), notes: str = Form(""),
                         location: str = Form(""), performer: str = Form(""), db: AsyncSession = Depends(get_db),
                         user: User = Depends(scope("samples", "write"))):
    """Change an Add membranes step: everything is replaced by what is sent (as for a new one). Delete it as
    any step (`POST /api/v1/steps/{step_id}/delete`)."""
    sample = await _one(db, sample_id, user, "edit")
    step = await db.get(ProcessStep, step_id)
    name = (await db.execute(select(ProcessStepType.name).where(ProcessStepType.id == step.step_type_id))).scalar() \
        if step else None
    if step is None or step.sample_id != sample.id or name != MEMBRANES_TYPE_NAME:
        raise HTTPException(status_code=404, detail="No Add membranes step with that id on this sample")
    return await _membranes(request, db, user, sample, step, sources, parameters, performed_at, notes, location, performer)

"""Boxes of substrate pieces ("bulk sets"), listed under their kind on Catalogue → Substrates: a box's page, its
inventory (backend/bulk_sets.py)."""
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import manifestos, bulk_sets
from backend.auth import can_view, in_owner_team, is_owner, load_sample, require_login
from backend.database import get_db
from backend.i18n import t
from backend.models import POLISHING, Attachment, BulkSet, Sample, Substrate, Team, User
from backend.templating import templates
from backend.utils import chosen_files, save_upload

router = APIRouter(prefix="/bulk-sets", tags=["bulk sets"])

FIELDS = ("code", "substrate_id", "material", "orientation", "thickness_um", "polishing", "size", "supplier", "batch_no", "storage_note", "notes",
          "initial_count", "missing_count", "count_known", "received_on", "team_id")


async def get_set(db: AsyncSession, set_id: int) -> BulkSet:
    bulk_set = await db.get(BulkSet, set_id)
    if not bulk_set:
        raise HTTPException(status_code=404, detail="Bulk set not found")
    return bulk_set


async def _attachments(db: AsyncSession, set_id: int) -> list[Attachment]:
    return list((await db.execute(select(Attachment).where(Attachment.entity_type == bulk_sets.FILES,
                                                           Attachment.entity_id == set_id)
                                  .order_by(Attachment.uploaded_at))).scalars())


async def _teams(db: AsyncSession) -> list[Team]:
    return list((await db.execute(select(Team).order_by(Team.name))).scalars())


def _default_team(teams: list[Team], user: User) -> int | None:
    """WBS if there is such a team, else the user's first."""
    for team in teams:
        if team.name.upper() == "WBS":
            return team.id
    mine = [m.team_id for m in user.memberships]
    return mine[0] if mine else None


async def _page(request: Request, db: AsyncSession, user: User, bulk_set: BulkSet | None, error: str | None = None,
                status_code: int = 200, kind: int | None = None):
    teams = await _teams(db)
    pieces = await bulk_sets.pieces(db, bulk_set.id) if bulk_set and bulk_set.id else []
    out = [p for p in pieces if not p.in_box]
    return templates.TemplateResponse("bulk_sets/form.html", {
        "request": request, "current_user": user, "bulk_set": bulk_set, "error": error,
        "attachments": await _attachments(db, bulk_set.id) if bulk_set and bulk_set.id else [],
        "polishing": POLISHING, "teams": teams, "places": await manifestos.places(db), "default_team": _default_team(teams, user),
        "can_edit": bulk_set is None or not bulk_set.id or bulk_sets.can_edit(user, bulk_set),
        "can_use": bool(bulk_set and bulk_set.id and bulk_sets.can_use(user, bulk_set)),
        "out": out, "back": [p for p in pieces if p.in_box],
        "in_box": bulk_sets.in_box(bulk_set, len(out)) if bulk_set else 0,
        "fresh": bulk_sets.fresh(bulk_set, len(pieces)) if bulk_set else 0,
        "history": await bulk_sets.history(db, [p.id for p in pieces]),
        "viewable": {p.id for p in pieces if can_view(user, p)},
        "linked": {p.id for p in pieces if bulk_sets.linked(p)},
        "users": list((await db.execute(select(User).order_by(User.username))).scalars()),
        "substrates": list((await db.execute(select(Substrate).order_by(Substrate.material, Substrate.name))).scalars()),
        "kind": bulk_set.substrate_id if bulk_set else kind,
        "flash": request.session.pop("flash", None), "flash_error": request.session.pop("flash_error", None),
    }, status_code=status_code)


@router.get("/")
async def list_sets(current_user: User = Depends(require_login)):
    """The boxes are listed under their kind on the Substrates tab."""
    return RedirectResponse("/substrates/#boxes", status_code=303)


@router.get("/new", response_class=HTMLResponse)
async def new_form(request: Request, substrate: str = "", db: AsyncSession = Depends(get_db),
                   current_user: User = Depends(require_login)):
    """A new box, of the kind given (`substrate`: its id, from the kind's "Add box")."""
    return await _page(request, db, current_user, None, kind=int(substrate) if substrate.isdigit() else None)


async def _save(request: Request, db: AsyncSession, user: User, bulk_set: BulkSet, files) -> RedirectResponse | HTMLResponse:
    form = await request.form()
    data = {k: str(form.get(k, "")) for k in FIELDS}
    place = await manifestos.chosen_place(db, form.get("place"), form.get("sub_place"))
    data["place_id"] = str(place.id) if place else ""
    error = await bulk_sets.apply(db, bulk_set, data)
    if error is not None:   # nothing was changed yet
        return await _page(request, db, user, bulk_set if bulk_set.id else None, t(request, error.text, **error.values),
                           status_code=400, kind=int(data["substrate_id"]) if data["substrate_id"].isdigit() else None)
    if not bulk_set.id:
        db.add(bulk_set)
    await db.flush()
    for f in chosen_files(files):
        await save_upload(f, bulk_sets.FILES, bulk_set.id, db, uploaded_by=user.username)
    await db.commit()
    request.session["flash"] = t(request, "Box {code} saved.", code=bulk_set.code)
    return RedirectResponse(f"/bulk-sets/{bulk_set.id}", status_code=303)


@router.post("/new")
async def create(request: Request, files: list[UploadFile | str] = File([]), db: AsyncSession = Depends(get_db),
                 current_user: User = Depends(require_login)):
    return await _save(request, db, current_user, BulkSet(created_by_id=current_user.id), files)


# ── A piece that can't be placed ─────────────────────────────────────────────

FIND_FIELDS = ("dopant", "orientation", "thickness_um", "written")


@router.get("/find", response_class=HTMLResponse)
async def find(request: Request, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    """A bulk piece whose set isn't known: say what is known about it, see which sets it could be from,
    and record it as a piece of one, or, if none fits, as a bulk sample of the team, tagged."""
    q = {k: request.query_params.get(k, "").strip() for k in FIND_FIELDS}
    sets = list((await db.execute(select(BulkSet).order_by(BulkSet.code))).scalars())
    counts = await bulk_sets.counts(db)
    teams = await _teams(db)
    return templates.TemplateResponse("bulk_sets/find.html", {
        "request": request, "current_user": current_user, "q": q, "searched": any(q.values()),
        "matches": bulk_sets.suggest(sets, q["dopant"], q["orientation"], q["thickness_um"], q["written"])
                   if any(q.values()) else [],
        "in_box": {s.id: bulk_sets.in_box(s, counts.get(s.id, {}).get("out", 0)) for s in sets},
        "can_use": {s.id for s in sets if bulk_sets.can_use(current_user, s)},
        "team": next((t for t in teams if t.id == _default_team(teams, current_user)), None),
        "tag": bulk_sets.UNKNOWN_SET_TAG,
        "flash_error": request.session.pop("flash_error", None),
    })


@router.post("/{set_id}/found")
async def found(request: Request, set_id: int, label: str = Form(""), db: AsyncSession = Depends(get_db),
                current_user: User = Depends(require_login)):
    """It's a piece of this set: recorded as one of its pieces (off the missing ones), kept by the set's team."""
    bulk_set = await get_set(db, set_id)
    try:
        piece = await bulk_sets.found(db, current_user, bulk_set)
    except bulk_sets.BulkError as e:
        await db.rollback()
        request.session["flash_error"] = t(request, e.text, **e.values)
        return RedirectResponse(f"/bulk-sets/{set_id}#inventory", status_code=303)
    piece.label = label.strip()[:200] or None
    await db.commit()
    request.session["flash"] = t(request, "Recorded as {code}, a piece of {set}: add what was done to it on its page.",
                                 code=piece.code, set=bulk_set.code)
    return RedirectResponse(f"/samples/{piece.id}", status_code=303)


async def add_unplaced(db: AsyncSession, user: User, q: dict, label: str, tr) -> tuple[Sample | None, Team, str | None]:
    """No set fits: a bulk sample of the team (WBS), tagged, with what is known about it (`q`, FIND_FIELDS) in its
    description. (the sample, the team, why not); the caller commits. `tr` words the messages."""
    from backend.routers.samples import _form_fields, add_sample
    teams = await _teams(db)
    team = next((t for t in teams if t.id == _default_team(teams, user)), None)
    if team is None or not (user.is_admin or any(m.team_id == team.id for m in user.memberships)):
        raise HTTPException(status_code=403, detail="Only members of a team can add a bulk sample of their team here.")
    known = [f"{tr(k_label)}: {q[k]}" for k, k_label in (
        ("dopant", "Material / dopant"), ("orientation", "Orientation"), ("thickness_um", "Thickness (µm)"),
        ("written", "Written on it or its box")) if q[k]]
    description = "\n".join([tr("Bulk set not known: none fitted what was known about it.")] + known)
    sample, _, error = await add_sample(
        db, user, _form_fields("bulk", label, "", "", "", "", q["written"], "", description,
                                       bulk_sets.UNKNOWN_SET_TAG), "team", None, tr, team=team)
    return sample, team, error


@router.post("/find/new")
async def unplaced(request: Request, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    from backend.routers.samples import _tr
    form = await request.form()
    q = {k: str(form.get(k, "")).strip() for k in FIND_FIELDS}
    sample, team, error = await add_unplaced(db, current_user, q, str(form.get("label", "")).strip(), _tr(request))
    if error:
        request.session["flash_error"] = error
        return RedirectResponse("/bulk-sets/find?" + "&".join(f"{k}={v}" for k, v in q.items()), status_code=303)
    await db.commit()
    request.session["flash"] = t(request, "Added {code} for the {team} team, tagged “{tag}”: add what was done to it on its page.",
                                 code=sample.code, team=team.name, tag=bulk_sets.UNKNOWN_SET_TAG)
    return RedirectResponse(f"/samples/{sample.id}", status_code=303)


@router.get("/{set_id}", response_class=HTMLResponse)
async def detail(request: Request, set_id: int, db: AsyncSession = Depends(get_db),
                 current_user: User = Depends(require_login)):
    return await _page(request, db, current_user, await get_set(db, set_id))


@router.post("/{set_id}")
async def update(request: Request, set_id: int, files: list[UploadFile | str] = File([]),
                 db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    bulk_set = await get_set(db, set_id)
    if not bulk_sets.can_edit(current_user, bulk_set):
        raise HTTPException(status_code=403, detail="Only the set's team, whoever added it, or an admin can edit it.")
    return await _save(request, db, current_user, bulk_set, files)


@router.post("/{set_id}/delete")
async def delete(request: Request, set_id: int, db: AsyncSession = Depends(get_db),
                 current_user: User = Depends(require_login)):
    bulk_set = await get_set(db, set_id)
    if not bulk_sets.can_edit(current_user, bulk_set):
        raise HTTPException(status_code=403, detail="Only the set's team, whoever added it, or an admin can delete it.")
    code = bulk_set.code
    error = await bulk_sets.remove(db, current_user, bulk_set)
    if error is not None:
        request.session["flash_error"] = t(request, error.text, **error.values)
        return RedirectResponse(f"/bulk-sets/{set_id}", status_code=303)
    await db.commit()
    request.session["flash"] = t(request, "Box {code} deleted.", code=code)
    return RedirectResponse("/substrates/#boxes", status_code=303)


@router.post("/{set_id}/take")
async def take(request: Request, set_id: int, count: str = Form("0"), owner: str = Form(""),
               returned: list[int] = Form([]), as_: str = Form("bulk", alias="as"), db: AsyncSession = Depends(get_db),
               current_user: User = Depends(require_login)):
    """Take pieces out of the box: `count` new ones and the used ones ticked in `returned`, for `owner`
    (a user id, "team" to keep them in the set's team; default the person taking them), `as` "bulk" (used
    as they are: bulk samples <code>-<n>) or "film" (to grow a film on: thin-film samples with the owner's ID)."""
    bulk_set = await get_set(db, set_id)
    person = await db.get(User, int(owner)) if owner.isdigit() else None
    back = [s for s in await bulk_sets.pieces(db, set_id) if s.id in set(returned)]
    try:
        made = await bulk_sets.take(db, current_user, bulk_set, int(count) if count.strip().isdigit() else 0,
                                    person, keep_in_team=owner == "team", returned=back, film=as_ == "film")
    except bulk_sets.BulkError as e:
        await db.rollback()
        request.session["flash_error"] = t(request, e.text, **e.values)
        return RedirectResponse(f"/bulk-sets/{set_id}#inventory", status_code=303)
    await db.commit()
    request.session["flash"] = t(request, "Taken out of the box: {codes}.", codes=", ".join(p.code for p in made))
    return RedirectResponse(f"/bulk-sets/{set_id}#inventory", status_code=303)


async def find_sample(db: AsyncSession, ref: str) -> Sample | None:
    """A sample by its ID (code), or by its number in the logbook."""
    ref = (ref or "").strip()
    found = (await db.execute(select(Sample).where(func.upper(Sample.code) == ref.upper()))).scalar_one_or_none()
    if found is None and ref.isdigit():
        found = await db.get(Sample, int(ref))
    return found


@router.post("/{set_id}/link")
async def link(request: Request, set_id: int, sample: str = Form(""), piece: str = Form(""),
               db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    """Link a bulk sample already in the logbook to the set as one of its pieces (it keeps its ID):
    `sample` (its ID), `piece` (a number; default the lowest free). Needs edit rights on the sample."""
    bulk_set = await get_set(db, set_id)
    found = await find_sample(db, sample)
    if found is None or not can_view(current_user, found):
        request.session["flash_error"] = t(request, "No sample {sample}.", sample=sample.strip())
        return RedirectResponse(f"/bulk-sets/{set_id}#inventory", status_code=303)
    found = await load_sample(db, found.id, current_user, "edit")
    try:
        n = await bulk_sets.link(db, current_user, bulk_set, found,
                                 int(piece) if piece.strip().isdigit() else None)
    except bulk_sets.BulkError as e:
        await db.rollback()
        request.session["flash_error"] = t(request, e.text, **e.values)
        return RedirectResponse(f"/bulk-sets/{set_id}#inventory", status_code=303)
    await db.commit()
    request.session["flash"] = t(request, "{sample} is now piece {n} of {code}.", sample=found.code, n=n,
                                 code=bulk_set.code)
    return RedirectResponse(f"/bulk-sets/{set_id}#inventory", status_code=303)


@router.post("/pieces/{sample_id}/unlink")
async def unlink(request: Request, sample_id: int, db: AsyncSession = Depends(get_db),
                 current_user: User = Depends(require_login)):
    """Undo a link: the sample is no longer a piece of its set; nothing else changes."""
    piece = await load_sample(db, sample_id, current_user, "edit")
    set_id = piece.bulk_set_id
    try:
        bulk_set = await bulk_sets.unlink(db, current_user, piece)
    except bulk_sets.BulkError as e:
        await db.rollback()
        request.session["flash_error"] = t(request, e.text, **e.values)
        return RedirectResponse(f"/bulk-sets/{set_id}#inventory" if set_id else f"/samples/{sample_id}", status_code=303)
    await db.commit()
    request.session["flash"] = t(request, "{sample} is no longer a piece of {code}.", sample=piece.code, code=bulk_set.code)
    return RedirectResponse(f"/bulk-sets/{set_id}#inventory", status_code=303)


@router.post("/pieces/{sample_id}/put-back")
async def put_back(request: Request, sample_id: int, db: AsyncSession = Depends(get_db),
                   current_user: User = Depends(require_login)):
    """Put a piece back in its set's box (needs owner rights on it, and to be in the set's team)."""
    piece = await load_sample(db, sample_id, current_user, "view")
    if not (is_owner(current_user, piece) or in_owner_team(current_user, piece)):
        raise HTTPException(status_code=403, detail="Only the piece's owner can put it back in the box.")
    set_id, code = piece.bulk_set_id, piece.code
    try:
        what = await bulk_sets.put_back(db, current_user, piece)
    except bulk_sets.BulkError as e:
        await db.rollback()
        request.session["flash_error"] = t(request, e.text, **e.values)
        return RedirectResponse(f"/samples/{sample_id}", status_code=303)
    await db.commit()
    request.session["flash"] = (t(request, "{code} is back in the box; nothing was recorded on it, so it was deleted.",
                                  code=code) if what == "deleted" else
                                t(request, "{code} is back in the box, kept in the logbook with its history.", code=code))
    return RedirectResponse(f"/bulk-sets/{set_id}#inventory", status_code=303)

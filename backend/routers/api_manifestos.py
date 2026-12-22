"""The API (see backend/routers/api.py for the rules every route follows): manifestos, the catalogue topic.

A manifesto is the printed sheet filed with samples kept together, and where it is kept (backend/manifestos.py).
The routes call the same code as the pages: a sample already filed elsewhere moves only with `move`.
"""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import activity, manifestos
from backend.api_keys import require_api_key, scope, via_api
from backend.auth import can_view, load_sample
from backend.database import get_db
from backend.models import Manifesto, Sample, StoragePlace, User
from backend.routers.api import _base
from backend.routers.manifestos import get_manifesto
from backend.sample_import import _english as _tr   # messages in English, the API's language

router = APIRouter(prefix="/api/v1", tags=["api"], dependencies=[Depends(require_api_key)])


def _summary(m: Manifesto, count: int) -> dict:
    return {"id": m.id, "title": m.title, "storage": m.storage, "place_id": m.place_id, "notes": m.notes, "samples": count,
            "printed_at": m.printed_at, "outdated": m.outdated, "changed": m.changed, "status": m.status,
            "created_by": m.created_by.username if m.created_by else None, "url": f"{_base()}/manifestos/{m.id}"}


async def _record(db: AsyncSession, user: User, m: Manifesto) -> dict:
    ids = await manifestos.sample_ids(db, m.id)
    samples = {s.id: s for s in (await db.execute(select(Sample).where(Sample.id.in_(ids)))).scalars()} if ids else {}
    # Only the samples the key's owner may see are named; the others are counted
    shown = [{"id": i, "code": samples[i].code, "label": samples[i].label} for i in ids if can_view(user, samples[i])]
    return _summary(m, len(ids)) | {"sample_list": shown, "hidden_samples": len(ids) - len(shown)}


@router.get("/manifestos")
async def list_manifestos(place: str | None = None, db: AsyncSession = Depends(get_db),
                         user: User = Depends(scope("catalogue"))):
    """The manifestos: title, where kept, how many samples, when printed, `status`: not_printed, up_to_date, changed
    (only its title changed since printed: the paper's samples are still right) or outdated (its samples changed:
    print it again). `place` (an id or label from /storage-places): only those kept there or in its boxes / drawers."""
    counts = await manifestos.counts(db)
    items = sorted((await db.execute(select(Manifesto))).scalars(), key=lambda m: (m.storage.lower(), m.title.lower()))
    chosen = await _place(db, place)
    if chosen is not None:
        inside = manifestos.within(chosen.id, await manifestos.places(db))
        items = [m for m in items if m.place_id in inside]
    return {"manifestos": [_summary(m, counts.get(m.id, 0)) for m in items]}


@router.get("/manifestos/{manifesto_id}")
async def get_one(manifesto_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue"))):
    """One manifesto and its samples in order (those you can't see are only counted)."""
    return await _record(db, user, await get_manifesto(db, manifesto_id))


async def _place(db: AsyncSession, ref: str | None):
    """`place`: a place's id or its label ("Room 2.14 › Box A"); 404 if there's none such."""
    if ref is None or not ref.strip():
        return None
    place = await manifestos.find_place(db, ref)
    if place is None:
        raise HTTPException(status_code=404, detail=f"No place {ref} (GET /api/v1/storage-places lists them)")
    return place


async def _save(db: AsyncSession, user: User, manifesto: Manifesto | None, samples: list[int] | None, title: str | None,
                place, notes: str | None, move: bool, printed: bool) -> dict:
    ids = samples if samples else (await manifestos.sample_ids(db, manifesto.id) if manifesto else [])
    for sample in (await db.execute(select(Sample).where(Sample.id.in_(ids)))).scalars() if ids else []:
        if not can_view(user, sample):
            raise HTTPException(status_code=403, detail=f"You can't see sample {sample.id}")
    others = await manifestos.elsewhere(db, ids, manifesto.id if manifesto else None)
    if others and not move:
        raise HTTPException(status_code=409, detail={
            "message": "Some samples are already kept elsewhere: send move=true to move them here.",
            "elsewhere": [{"sample": o["sample"].code, "sample_id": o["sample"].id,
                           "manifesto_id": o["manifesto"].id if o["manifesto"] else None,
                           "manifesto": o["manifesto"].title if o["manifesto"] else None,
                           "storage": o["place"].label if o["place"] else ""} for o in others]})
    try:
        saved = await manifestos.save(db, user, ids, title if title is not None else (manifesto.title if manifesto else ""),
                                      place or (manifesto.place if manifesto else None),
                                      notes, manifesto, move=move, printed=printed)
    except manifestos.Problem as e:
        raise HTTPException(status_code=400, detail=_tr(e.text, **e.values))
    await db.commit()
    return await _record(db, user, saved)


@router.post("/manifestos")
async def create(samples: list[int] = Form([]), title: str = Form(""), place: str = Form(""), notes: str | None = Form(None),
                 move: bool = Form(False), printed: bool = Form(False),
                 db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue", "write"))):
    """A new manifesto: `samples` (ids, repeated, in the sheet's order), `place` (where they are kept: a place's id or
    label from /storage-places, e.g. "Room 2.14 › Box A"), `title`,
    `notes`; `printed` if its paper is already printed (else it is listed as not printed yet). Samples already in
    another manifesto: 409 listing them, unless `move` (they leave it; it is then marked outdated)."""
    return await _save(db, user, None, samples, title, await _place(db, place), notes, move, printed)


@router.post("/manifestos/{manifesto_id}")
async def edit(manifesto_id: int, samples: list[int] = Form([]), title: str | None = Form(None),
               place: str | None = Form(None), notes: str | None = Form(None), move: bool = Form(False),
               printed: bool = Form(False), db: AsyncSession = Depends(get_db),
               user: User = Depends(scope("catalogue", "write"))):
    """Change what is sent: `title`, `place`, `notes`, `samples` (replaces the list); `printed` when its paper
    was printed again (no longer outdated). `move` as on creating."""
    manifesto = await get_manifesto(db, manifesto_id)
    if not samples and not printed:   # only its details: its paper still lists the same samples
        new_place = await _place(db, place)
        if new_place is not None:
            manifesto.place_id, manifesto.place = new_place.id, new_place
        if title is not None:
            manifestos.retitle(manifesto, title)
        if notes is not None:
            manifesto.notes = notes.strip() or None
        await db.commit()
        return await _record(db, user, manifesto)
    return await _save(db, user, manifesto, samples or None, title, await _place(db, place), notes, move, printed)


@router.post("/manifestos/{manifesto_id}/delete")
async def delete(request: Request, manifesto_id: int, db: AsyncSession = Depends(get_db),
                 user: User = Depends(scope("catalogue", "write", delete=True))):
    """Delete it (whoever made it, or an admin): its samples are no longer filed anywhere."""
    manifesto = await get_manifesto(db, manifesto_id)
    if not manifestos.can_delete(user, manifesto):
        raise HTTPException(status_code=403, detail="Only whoever made it, or an admin, can delete it")
    activity.log(db, user, "manifesto_deleted", manifesto.title, detail=via_api(request, manifesto.storage))
    await manifestos.remove(db, manifesto)
    await db.commit()
    return {"ok": True}


@router.get("/storage-places")
async def list_places(db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue"))):
    """The places samples are kept in, each followed by its boxes / drawers: id, name, parent_id, label."""
    return {"places": [{"id": p.id, "name": p.name, "parent_id": p.parent_id, "label": p.label}
                       for p in await manifestos.places(db)]}


@router.get("/storage-places/{place_id}")
async def place_contents(place_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("catalogue"))):
    """What is kept in a place, as its box sheet: a section for the place, then one for each box or drawer in it, with
    the `bulk_sets` there (pieces in the box, IDs of those out), the `manifestos` and the loose `samples` (those you
    can't see only counted, `hidden`)."""
    place = await db.get(StoragePlace, place_id)
    if place is None:
        raise HTTPException(status_code=404, detail="Place not found")
    return {"id": place.id, "label": place.label, "url": f"{_base()}/manifestos/places/{place.id}", "sections": [{
        "place_id": s["place"].id, "label": s["place"].label,
        "bulk_sets": [{"id": r["set"].id, "code": r["set"].code, "storage_note": r["set"].storage_note,
                       "in_box": r["in_box"], "out": [p.code for p in r["out"]]} for r in s["sets"]],
        "manifestos": [{"id": r["manifesto"].id, "title": r["manifesto"].title, "samples": r["count"]} for r in s["manifestos"]],
        "samples": [{"id": x.id, "code": x.code, "label": x.label} for x in s["samples"]], "hidden": s["hidden"],
    } for s in await manifestos.contents(db, user, place)]}


@router.post("/storage-places")
async def add_place(name: str = Form(""), parent: str | None = Form(None), db: AsyncSession = Depends(get_db),
                    user: User = Depends(scope("catalogue", "write"))):
    """A new place: `name`, and `parent` (a place's id or name) for a box or drawer in it."""
    parent_place = await _place(db, parent)
    try:
        place = await manifestos.add_place(db, name, parent_place.id if parent_place else None)
    except manifestos.Problem as e:
        raise HTTPException(status_code=400, detail=_tr(e.text, **e.values))
    out = {"id": place.id, "name": place.name, "parent_id": place.parent_id, "label": place.label}
    await db.commit()
    return out


@router.post("/storage-places/{place_id}")
async def rename_place(place_id: int, name: str = Form(""), db: AsyncSession = Depends(get_db),
                       user: User = Depends(scope("catalogue", "write"))):
    """Rename a place: `name` (the manifestos kept there follow)."""
    place = await db.get(StoragePlace, place_id)
    if place is None:
        raise HTTPException(status_code=404, detail="Place not found")
    try:
        await manifestos.rename_place(db, place, name)
    except manifestos.Problem as e:
        raise HTTPException(status_code=400, detail=_tr(e.text, **e.values))
    out = {"id": place.id, "name": place.name, "parent_id": place.parent_id, "label": place.label}
    await db.commit()
    return out


@router.post("/storage-places/{place_id}/delete")
async def delete_place(place_id: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(scope("catalogue", "write", delete=True))):
    """Delete a place nothing is kept in."""
    place = await db.get(StoragePlace, place_id)
    if place is None:
        raise HTTPException(status_code=404, detail="Place not found")
    try:
        await manifestos.remove_place(db, place)
    except manifestos.Problem as e:
        raise HTTPException(status_code=409, detail=_tr(e.text, **e.values))
    await db.commit()
    return {"ok": True}


@router.post("/samples/{sample_id}/place")
async def keep_loose(sample_id: int, place: str = Form(""), db: AsyncSession = Depends(get_db),
                     user: User = Depends(scope("samples", "write"))):
    """Where a sample is kept without a manifesto: `place` (id or label; empty: not known). If it was filed with a
    manifesto it leaves it, which then needs printing again (`left_manifesto`). Anyone who can edit the sample."""
    sample = await load_sample(db, sample_id, user, "edit")
    chosen = await _place(db, place)
    left = await manifestos.keep_loose(db, user, sample, chosen)
    out = {"sample": sample.code, "place": chosen.label if chosen else None,
           "left_manifesto": left.id if left else None}
    await db.commit()
    return out

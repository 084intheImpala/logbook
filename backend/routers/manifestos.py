"""Catalogue → Manifestos: printed sheets of samples filed together, and where each is kept (backend/manifestos.py).
A manifesto is made on the sheet page (routers/sleeve.py) and saved when printed."""
from datetime import datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import activity, manifestos
from backend.auth import load_sample, require_login
from backend.database import get_db
from backend.i18n import t
from backend.models import POLISHING, BulkSet, Manifesto, Sample, StoragePlace, User
from backend.routers import sleeve
from backend.templating import templates

router = APIRouter(prefix="/manifestos", tags=["manifestos"])
sample_router = APIRouter(prefix="/samples", tags=["manifestos"])   # where one sample is kept


async def get_manifesto(db: AsyncSession, manifesto_id: int) -> Manifesto:
    manifesto = await db.get(Manifesto, manifesto_id)
    if not manifesto:
        raise HTTPException(status_code=404, detail="Manifesto not found")
    return manifesto


@router.get("/", response_class=HTMLResponse)
async def list_manifestos(request: Request, place: int | None = None, db: AsyncSession = Depends(get_db),
                         current_user: User = Depends(require_login)):
    """All the manifestos, or (`place`) those kept in a place or in one of its boxes / drawers."""
    items = sorted((await db.execute(select(Manifesto))).scalars(), key=lambda m: (m.storage.lower(), m.title.lower()))
    places = await manifestos.places(db)
    # The filter offers the places manifestos are kept in, with the place each box is in
    holding = {m.place_id for m in items}
    holding |= {p.parent_id for p in places if p.id in holding and p.parent_id}
    shown = [m for m in items if m.place_id in manifestos.within(place, places)] if place else items
    used = {m.place_id for m in items} | {p.parent_id for p in places if p.parent_id}
    for model in (Sample, BulkSet):   # loose samples and bulk sets' boxes kept there
        used |= set((await db.execute(select(model.place_id).where(model.place_id.is_not(None)))).scalars())
    return templates.TemplateResponse("manifestos/list.html", {
        "request": request, "current_user": current_user, "manifestos": shown, "total": len(items),
        "counts": await manifestos.counts(db), "places": places, "used_places": used,
        "filter_places": [p for p in places if p.id in holding], "place": place,
        "flash": request.session.pop("flash", None), "flash_error": request.session.pop("flash_error", None),
    })


@router.post("/save")
async def save(request: Request, ids: list[int] = Form([]), title: str = Form(""), place: str = Form(""),
               sub_place: str = Form(""), notes: str = Form(""), manifesto_id: int | None = Form(None), move: str = Form(""),
               db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    """Save the sheet (a new manifesto, or `manifesto_id`'s new list of samples) and print it."""
    editing = await get_manifesto(db, manifesto_id) if manifesto_id else None
    try:
        chosen = await manifestos.chosen_place(db, place, sub_place)
        manifesto = await manifestos.save(db, current_user, ids, title, chosen, notes or None, editing, move=bool(move))
    except manifestos.Problem as e:
        return await sleeve.unsaved(request, db, current_user, ids, title, chosen.id if chosen else None, manifesto_id, notes,
                                    error=t(request, e.text, **e.values), status_code=400)
    await db.commit()
    return RedirectResponse(f"/manifestos/{manifesto.id}?print=1", status_code=303)


@router.get("/{manifesto_id}", response_class=HTMLResponse)
async def show(request: Request, manifesto_id: int, print: int = 0, db: AsyncSession = Depends(get_db),
               current_user: User = Depends(require_login)):
    """The saved manifesto's sheet as it is now; `print=1` opens the print dialog (just saved or printed again)."""
    manifesto = await get_manifesto(db, manifesto_id)
    context = await sleeve.sheet(request, db, current_user, await manifestos.sample_ids(db, manifesto.id))
    return templates.TemplateResponse("samples/sleeve.html", context | {
        "manifesto": manifesto, "editing": None, "title": manifesto.title, "storage": manifesto.storage,
        "place": manifesto.place,
        "notes": manifesto.notes or "", "elsewhere": [], "error": None, "auto_print": bool(print),
        "printed_at": manifesto.printed_at or context["printed_at"],
        "can_delete": manifestos.can_delete(current_user, manifesto),
        "flash": request.session.pop("flash", None),
    })


@router.post("/{manifesto_id}/print")
async def print_again(manifesto_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    manifesto = await get_manifesto(db, manifesto_id)
    await manifestos.printed(db, manifesto)
    await db.commit()
    return RedirectResponse(f"/manifestos/{manifesto.id}?print=1", status_code=303)


@router.post("/{manifesto_id}/edit")
async def edit(request: Request, manifesto_id: int, title: str = Form(""), place: str = Form(""), sub_place: str = Form(""),
               notes: str = Form(""), db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    """Its title, where it is kept, notes (its samples: on the sheet page, "Change the samples")."""
    manifesto = await get_manifesto(db, manifesto_id)
    chosen = await manifestos.chosen_place(db, place, sub_place)
    if chosen is None:
        request.session["flash"] = t(request, "Choose where these samples will be kept.")
        return RedirectResponse(f"/manifestos/{manifesto.id}", status_code=303)
    manifestos.retitle(manifesto, title)   # the place and notes aren't printed
    manifesto.place_id, manifesto.place = chosen.id, chosen
    manifesto.notes = notes.strip() or None
    await db.commit()
    request.session["flash"] = t(request, "Saved.")
    return RedirectResponse(f"/manifestos/{manifesto.id}", status_code=303)


@router.post("/{manifesto_id}/delete")
async def delete(request: Request, manifesto_id: int, db: AsyncSession = Depends(get_db),
                 current_user: User = Depends(require_login)):
    manifesto = await get_manifesto(db, manifesto_id)
    if not manifestos.can_delete(current_user, manifesto):
        raise HTTPException(status_code=403, detail="Only whoever made it, or an admin, can delete it")
    activity.log(db, current_user, "manifesto_deleted", manifesto.title, detail=manifesto.storage)
    await manifestos.remove(db, manifesto)
    await db.commit()
    request.session["flash"] = t(request, "Manifesto “{title}” deleted.", title=manifesto.title)
    return RedirectResponse("/manifestos/", status_code=303)


@router.post("/places")
async def add_place(request: Request, name: str = Form(""), parent_id: str = Form(""), db: AsyncSession = Depends(get_db),
                    current_user: User = Depends(require_login)):
    """A new place to keep samples in, or a box / drawer in one (anyone)."""
    try:
        place = await manifestos.add_place(db, name, int(parent_id) if parent_id.isdigit() else None)
    except manifestos.Problem as e:
        request.session["flash_error"] = t(request, e.text, **e.values)
        return RedirectResponse("/manifestos/#places", status_code=303)
    label = place.label
    await db.commit()
    request.session["flash"] = t(request, "Place {place} added.", place=label)
    return RedirectResponse("/manifestos/#places", status_code=303)


@router.get("/places/{place_id}", response_class=HTMLResponse)
async def place_sheet(request: Request, place_id: int, db: AsyncSession = Depends(get_db),
                      current_user: User = Depends(require_login)):
    """The box sheet of a place: what is kept in it (bulk sets' boxes with their pieces, manifestos, loose samples),
    and in each of its boxes / drawers, each on its own printed page. Printed by the browser, not saved."""
    place = await db.get(StoragePlace, place_id)
    if place is None:
        raise HTTPException(status_code=404, detail="Place not found")
    sections = await manifestos.contents(db, current_user, place)
    return templates.TemplateResponse("manifestos/place_sheet.html", {
        "request": request, "current_user": current_user, "place": place, "sections": sections,
        "boxes": [s["place"] for s in sections[1:]], "parent": place.parent, "polishing": POLISHING,
        "printed_at": datetime.now(),
    })


@router.post("/places/{place_id}/edit")
async def rename_place(request: Request, place_id: int, name: str = Form(""), db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(require_login)):
    """Rename a place (anyone, as adding one)."""
    place = await db.get(StoragePlace, place_id)
    if place is None:
        raise HTTPException(status_code=404, detail="Place not found")
    try:
        await manifestos.rename_place(db, place, name)
    except manifestos.Problem as e:
        request.session["flash_error"] = t(request, e.text, **e.values)
        return RedirectResponse("/manifestos/#places", status_code=303)
    label = place.label
    await db.commit()
    request.session["flash"] = t(request, "Place renamed: {place}.", place=label)
    return RedirectResponse("/manifestos/#places", status_code=303)


@router.post("/places/{place_id}/delete")
async def delete_place(request: Request, place_id: int, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(require_login)):
    """Delete a place nothing is kept in (anyone: it is only a name on the list)."""
    place = await db.get(StoragePlace, place_id)
    if place is None:
        raise HTTPException(status_code=404, detail="Place not found")
    try:
        label = place.label
        await manifestos.remove_place(db, place)
    except manifestos.Problem as e:
        request.session["flash_error"] = t(request, e.text, **e.values)
        return RedirectResponse("/manifestos/#places", status_code=303)
    await db.commit()
    request.session["flash"] = t(request, "Place {place} deleted.", place=label)
    return RedirectResponse("/manifestos/#places", status_code=303)


@sample_router.post("/{sample_id}/place")
async def keep_loose(request: Request, sample_id: int, place: str = Form(""), sub_place: str = Form(""),
                     db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    """Where the sample is kept, without a manifesto (empty: not known). Anyone who can edit it."""
    sample = await load_sample(db, sample_id, current_user, "edit")
    chosen = await manifestos.chosen_place(db, place, sub_place)
    left = await manifestos.keep_loose(db, current_user, sample, chosen)
    label = chosen.label if chosen else None
    await db.commit()
    request.session["flash"] = (t(request, "Kept in {place}.", place=label) if label else
                                t(request, "Where it is kept: not known."))
    if left is not None:
        request.session["flash"] += " " + t(request, "It left manifesto “{title}”, which needs printing again.", title=left.title)
    return RedirectResponse(f"/samples/{sample_id}#kept-in", status_code=303)

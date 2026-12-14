"""Admin routes for the equipment people book on the Calendar tab
(backend/routers/calendar.py): add, change, retire, delete."""
import re
from functools import partial

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.activity import log as log_activity
from backend.bookings import COLOURS, all_equipment
from backend.choices import LOCATION_LIST, option_lists
from backend.database import get_db
from backend.i18n import t
from backend.models import Booking, Equipment, User
from backend.routers.admin import require_admin
from backend.templating import templates

router = APIRouter(prefix="/admin/equipment", tags=["equipment"])
BACK = "/admin/equipment"


@router.get("", response_class=HTMLResponse)
async def equipment_page(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    counts = dict((await db.execute(select(Booking.equipment_id, func.count()).group_by(Booking.equipment_id))).all())
    return templates.TemplateResponse("admin/equipment.html", {
        "request": request, "current_user": admin, "equipment": await all_equipment(db), "counts": counts,
        "users": list((await db.execute(select(User).order_by(User.name, User.username))).scalars()),
        "places": (await option_lists(db)).get(LOCATION_LIST, []), "colours": COLOURS,
        "flash": request.session.pop("flash", None), "flash_error": request.session.pop("flash_error", None),
    })


async def _read(request: Request, db: AsyncSession, equipment: Equipment) -> str | None:
    """Fill `equipment` from the form; the error, if any."""
    return await fill(partial(t, request), db, equipment, await request.form())


async def fill(tr, db: AsyncSession, equipment: Equipment, form) -> str | None:
    """Fill `equipment` from `form` (the page's fields, or the API's); the error, if any,
    put through `tr(text, **values)`."""
    name = (form.get("name") or "").strip()
    if not name:
        return tr("The equipment needs a name.")
    taken = await db.execute(select(Equipment.id).where(func.lower(Equipment.name) == name.lower(),
                                                        Equipment.id != (equipment.id or 0)))
    if taken.first():
        return tr("There is already equipment called {name}.", name=name)
    equipment.name = name
    equipment.location = (form.get("location") or "").strip() or None
    equipment.notes = (form.get("notes") or "").strip() or None
    colour = (form.get("colour") or "").strip()
    equipment.colour = colour if re.fullmatch(r"#[0-9a-fA-F]{6}", colour) else equipment.colour
    responsible = form.get("responsible_id") or ""
    equipment.responsible_id = int(responsible) if responsible.isdigit() else None
    equipment.active = form.get("active", "1") == "1"
    equipment.weekends = form.get("weekends") == "1"
    return None


async def new(db: AsyncSession) -> Equipment:
    """New equipment, not yet added, with the next colour in turn."""
    count = (await db.execute(select(func.count(Equipment.id)))).scalar_one()
    return Equipment(colour=COLOURS[count % len(COLOURS)])


async def has_bookings(db: AsyncSession, equipment_id: int) -> bool:
    return (await db.execute(select(Booking.id).where(Booking.equipment_id == equipment_id).limit(1))).first() is not None


@router.post("/new")
async def add_equipment(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    equipment = await new(db)
    error = await _read(request, db, equipment)
    if error:
        request.session["flash_error"] = error
    else:
        db.add(equipment)
        log_activity(db, admin, "equipment_added", equipment.name)
        await db.commit()
        request.session["flash"] = t(request, "{name} added.", name=equipment.name)
    return RedirectResponse(BACK, status_code=303)


async def _equipment(db: AsyncSession, equipment_id: int) -> Equipment:
    equipment = await db.get(Equipment, equipment_id)
    if equipment is None:
        raise HTTPException(status_code=404, detail="Equipment not found")
    return equipment


@router.post("/{equipment_id}")
async def change_equipment(request: Request, equipment_id: int, db: AsyncSession = Depends(get_db),
                           admin: User = Depends(require_admin)):
    equipment = await _equipment(db, equipment_id)
    old = equipment.name
    error = await _read(request, db, equipment)
    if error:
        await db.rollback()
        request.session["flash_error"] = error
    else:
        log_activity(db, admin, "equipment_changed", equipment.name,
                     detail=f"{old} → {equipment.name}" if old != equipment.name else None)
        await db.commit()
        request.session["flash"] = t(request, "{name} saved.", name=equipment.name)
    return RedirectResponse(BACK, status_code=303)


@router.post("/{equipment_id}/delete")
async def delete_equipment(request: Request, equipment_id: int, db: AsyncSession = Depends(get_db),
                           admin: User = Depends(require_admin)):
    """Only equipment nobody has booked: the rest is retired instead, to keep its bookings."""
    equipment = await _equipment(db, equipment_id)
    if await has_bookings(db, equipment_id):
        request.session["flash_error"] = t(
            request, "{name} has bookings: retire it instead, so they stay on the calendar.", name=equipment.name)
    else:
        log_activity(db, admin, "equipment_deleted", equipment.name)
        name = equipment.name
        await db.delete(equipment)
        await db.commit()
        request.session["flash"] = t(request, "{name} deleted.", name=name)
    return RedirectResponse(BACK, status_code=303)

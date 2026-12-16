"""Calendar tab: book time on equipment and see the week's bookings.
Rules in backend/bookings.py; the equipment list is kept by admins (backend/routers/equipment.py)."""
from datetime import date, datetime, time, timedelta
from functools import partial

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend import bookings
from backend.activity import log as log_activity
from backend.auth import can_view, require_login
from backend.config import settings
from backend.database import get_db
from backend.email_utils import send_booking_email
from backend.i18n import t
from backend.models import DAY_END, DAY_START, Booking, BookingSample, Equipment, User
from backend.performers import users_for_form
from backend.templating import templates

router = APIRouter(prefix="/calendar", tags=["calendar"])


def _week_of(text: str | None) -> date:
    try:
        return bookings.monday_of(date.fromisoformat(text)) if text else bookings.monday_of(date.today())
    except ValueError:
        return bookings.monday_of(date.today())


def _moment(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(text.strip()).replace(second=0, microsecond=0) if text and text.strip() else None
    except ValueError:
        return None


@router.get("/", response_class=HTMLResponse)
async def week(request: Request, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    monday = _week_of(request.query_params.get("week"))
    equipment = await bookings.all_equipment(db)
    # The ticked equipment is what is shown. No choice made (no ?pick, no ?eq): all, every box ticked.
    # The form sends pick=1, so unticking the last box shows nothing instead of everything.
    params = request.query_params
    picked = {int(i) for i in params.getlist("eq") if i.isdigit()}
    filtering = "pick" in params or bool(picked)
    chosen = picked if filtering else {e.id for e in equipment if e.active}
    shown = [e.id for e in equipment if e.id in chosen] if filtering else None
    start = datetime.combine(monday, datetime.min.time())
    found = await bookings.between(db, start, start + timedelta(days=7), shown)
    now = datetime.now().replace(second=0, microsecond=0)
    return templates.TemplateResponse("calendar/week.html", {
        "request": request, "current_user": current_user, "monday": monday, "today": date.today(),
        "prev_week": monday - timedelta(days=7), "next_week": monday + timedelta(days=7),
        "days": bookings.week_grid(monday, found), "hours": list(range(DAY_START, DAY_END)),
        "equipment": equipment, "chosen": chosen, "filtering": filtering,
        "eq_query": ("&pick=1" + "".join(f"&eq={i}" for i in sorted(chosen))) if filtering else "",
        "mine": await bookings.upcoming_of(db, current_user, now),
        "can_change": lambda b: bookings.can_change(current_user, b),
        "flash": request.session.pop("flash", None), "flash_error": request.session.pop("flash_error", None),
    })


async def _form(request, db, current_user, booking: Booking | None, values: dict, error=None, status_code=200):
    return templates.TemplateResponse("calendar/form.html", {
        "request": request, "current_user": current_user, "booking": booking, "values": values, "error": error,
        "equipment": await bookings.all_equipment(db, active_only=True),
        "editable": booking is None or bookings.can_change(current_user, booking),
        # Admins book for anyone, and can hand a booking to someone else
        "people": await users_for_form(db) if current_user.is_admin else [],
        "day_start": DAY_START, "day_end": DAY_END,
    }, status_code=status_code)


def _day(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text.strip()) if text and text.strip() else None
    except ValueError:
        return None


def _values(booking: Booking) -> dict:
    return {"equipment_id": booking.equipment_id, "start": booking.start.strftime("%Y-%m-%dT%H:%M"),
            "end": booking.end.strftime("%Y-%m-%dT%H:%M"), "purpose": booking.purpose or "",
            "samples": " ".join(s.code or "" for s in booking.samples),
            "all_day": "1" if booking.all_day else "", "day": booking.start.date().isoformat(),
            "user_id": booking.user_id}


async def _read(request: Request, db: AsyncSession, user: User, booking: Booking | None):
    return await read(partial(t, request), db, user, booking, await request.form())


async def read(tr, db: AsyncSession, user: User, booking: Booking | None, form):
    """The form's values (the page's, or the API's) and what they mean:
    (values, equipment, start, end, samples, booker, error), the error put through `tr(text, **values)`.
    The booker is who it is for: the user, unless an admin chose someone else
    ("user_id"; others can't, the field is ignored)."""
    values = {k: (form.get(k) or "").strip() for k in ("equipment_id", "start", "end", "purpose", "samples",
                                                       "all_day", "day", "user_id")}
    if not user.has_area("lab"):   # without Lab records there are no samples to name (backend/access.py)
        values["samples"] = ""
    booker = booking.user if booking is not None else user
    if user.is_admin and values["user_id"].isdigit():
        booker = await db.get(User, int(values["user_id"]))
    equipment = await db.get(Equipment, int(values["equipment_id"])) if values["equipment_id"].isdigit() else None
    if values["all_day"]:
        # The lab's whole day: DAY_START–DAY_END
        day = _day(values["day"])
        start = datetime.combine(day, time(DAY_START)) if day else None
        end = datetime.combine(day, time(DAY_END)) if day else None
    else:
        start, end = _moment(values["start"]), _moment(values["end"])
    samples, missing = await bookings.samples_by_codes(db, values["samples"])
    # Samples the user can't see are as good as not there
    missing += [s.code for s in samples if not can_view(user, s)]
    samples = [s for s in samples if can_view(user, s)]
    error = None
    keeps_old = booking is not None and equipment is not None and equipment.id == booking.equipment_id
    if booker is None:
        error = tr("Choose who it is for.")
    elif equipment is None or (not equipment.active and not keeps_old):
        error = tr("Choose the equipment.")
    elif start is None or end is None:
        error = tr("Give when the booking starts and ends.")
    elif end <= start:
        error = tr("The booking must end after it starts.")
    elif not equipment.weekends and bookings.on_weekend(start, end):
        error = tr("{equipment} can't be booked at weekends.", equipment=equipment.name)
    elif missing:
        error = tr("No sample you can see has the ID {codes}.", codes=", ".join(missing))
    else:
        other = await bookings.clash(db, equipment.id, start, end, booking.id if booking else None)
        if other is not None:
            error = tr("{equipment} is already booked by {name}: {when}.",
                      equipment=equipment.name, name=other.user.display_name if other.user else "?", when=other.when)
    return values, equipment, start, end, samples, booker, error


def _apply(booking: Booking, equipment: Equipment, start, end, purpose: str, samples) -> None:
    booking.equipment_id, booking.equipment = equipment.id, equipment
    booking.start, booking.end, booking.purpose = start, end, purpose or None
    booking.sample_links = [BookingSample(sample_id=s.id, sample=s) for s in samples]


def _back(booking: Booking) -> RedirectResponse:
    return RedirectResponse(f"/calendar/?week={booking.start:%Y-%m-%d}", status_code=303)


async def _tell_booker(db: AsyncSession, actor: User, booking: Booking, action: str, booker: User | None = None,
                       note=None):
    """Someone else made ("made"), changed or cancelled a booking of `booker`
    (default: the booking's): logged, and the booker told by e-mail. `note(detail)`
    adds to the log's detail (the API's key)."""
    booker = booker or booking.user
    if booker is None or booker.id == actor.id:
        return
    log_activity(db, actor, f"booking_{action}", booking.equipment.name, booker.id,
                 detail=note(booking.when) if note else booking.when)
    if settings.SMTP_PASSWORD and booker.email:
        try:
            await send_booking_email(booker.email, actor.display_name, booking, action)
        except Exception:
            pass


async def book(db: AsyncSession, actor: User, booker: User, equipment: Equipment, start, end, purpose: str,
               samples, note=None) -> Booking:
    """A new booking for `booker`, made by `actor` (checked by `read`); not yet committed."""
    booking = Booking(user_id=booker.id, user=booker)
    _apply(booking, equipment, start, end, purpose, samples)
    db.add(booking)
    await _tell_booker(db, actor, booking, "made", note=note)
    return booking


async def change(db: AsyncSession, actor: User, booking: Booking, booker: User, equipment: Equipment, start, end,
                 purpose: str, samples, note=None) -> None:
    """Change the booking as `actor` (checked by `read`); not yet committed."""
    # Samples already on it that this user can't see (or can't name: no Lab records) stay on it
    hidden = [link.sample for link in booking.sample_links
              if not actor.has_area("lab") or not can_view(actor, link.sample)]
    handed = booker.id != booking.user_id
    if handed:
        # Given to someone else (admins only): to the old booker it's cancelled, as it was
        await _tell_booker(db, actor, booking, "cancelled", note=note)
        booking.user_id, booking.user = booker.id, booker
    _apply(booking, equipment, start, end, purpose, samples + hidden)
    await _tell_booker(db, actor, booking, "made" if handed else "changed", note=note)


async def cancel(db: AsyncSession, actor: User, booking: Booking, note=None) -> None:
    """Cancel the booking as `actor`; not yet committed."""
    await _tell_booker(db, actor, booking, "cancelled", note=note)
    await db.delete(booking)


@router.get("/new", response_class=HTMLResponse)
async def new_booking_form(request: Request, db: AsyncSession = Depends(get_db),
                           current_user: User = Depends(require_login)):
    # ?equipment=3&start=2026-12-03T14:00 (clicked on the calendar) fills it in; an hour by default
    query = request.query_params
    start = _moment(query.get("start"))
    if start is None:
        start = (datetime.now() + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    return await _form(request, db, current_user, None, {
        "equipment_id": query.get("equipment", ""), "start": start.strftime("%Y-%m-%dT%H:%M"),
        "end": (start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"), "purpose": "",
        "samples": query.get("sample", ""), "all_day": "", "day": start.date().isoformat(),
        "user_id": current_user.id,
    })


@router.post("/new")
async def create_booking(request: Request, db: AsyncSession = Depends(get_db),
                         current_user: User = Depends(require_login)):
    values, equipment, start, end, samples, booker, error = await _read(request, db, current_user, None)
    if error:
        return await _form(request, db, current_user, None, values, error, status_code=400)
    booking = await book(db, current_user, booker, equipment, start, end, values["purpose"], samples)
    await db.commit()
    request.session["flash"] = t(request, "{equipment} booked.", equipment=equipment.name)
    return _back(booking)


async def _booking(db: AsyncSession, booking_id: int) -> Booking:
    booking = await db.get(Booking, booking_id)
    if booking is None:
        raise HTTPException(status_code=404, detail="Booking not found")
    return booking


@router.get("/{booking_id}", response_class=HTMLResponse)
async def booking_page(request: Request, booking_id: int, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(require_login)):
    """The booking's form: changed here by those who may, shown to everyone else."""
    booking = await _booking(db, booking_id)
    return await _form(request, db, current_user, booking, _values(booking))


@router.post("/{booking_id}")
async def update_booking(request: Request, booking_id: int, db: AsyncSession = Depends(get_db),
                         current_user: User = Depends(require_login)):
    booking = await _booking(db, booking_id)
    if not bookings.can_change(current_user, booking):
        raise HTTPException(status_code=403, detail="Only who booked it, the person responsible or an admin can change it.")
    values, equipment, start, end, samples, booker, error = await _read(request, db, current_user, booking)
    if error:
        return await _form(request, db, current_user, booking, values, error, status_code=400)
    await change(db, current_user, booking, booker, equipment, start, end, values["purpose"], samples)
    await db.commit()
    request.session["flash"] = t(request, "Booking saved.")
    return _back(booking)


@router.post("/{booking_id}/delete")
async def delete_booking(request: Request, booking_id: int, db: AsyncSession = Depends(get_db),
                         current_user: User = Depends(require_login)):
    booking = await _booking(db, booking_id)
    if not bookings.can_change(current_user, booking):
        raise HTTPException(status_code=403, detail="Only who booked it, the person responsible or an admin can cancel it.")
    back = _back(booking)
    await cancel(db, current_user, booking)
    await db.commit()
    request.session["flash"] = t(request, "Booking cancelled.")
    return back

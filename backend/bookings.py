"""Calendar tab: booking time on equipment (routes in backend/routers/calendar.py).

Times are lab time (Europe/Lisbon) stored without a zone. "All day" on the
form books DAY_START–DAY_END (08:00–20:00) of one day (`Booking.all_day`). Two bookings on
the same equipment may not overlap; one may start when the other ends.
Anyone logged in can book; admins can also book for someone else, or give a
booking to someone else. The booker, an admin or the person responsible for
the equipment can change or cancel a booking.

The calendar feeds (.ics) let a calendar app, e.g. the logbook's Google
Calendar, subscribe to the bookings: no login, a key made from SECRET_KEY
instead (`feed_key`).
"""
import hashlib
import hmac
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.models import DAY_END, DAY_START, Booking, BookingSample, Equipment, Sample, User

LAB_TZ = ZoneInfo("Europe/Lisbon")
# A new piece of equipment's colour on the calendar, in turn (also in migration 0027)
COLOURS = ["#2563eb", "#16a34a", "#d97706", "#dc2626", "#7c3aed", "#0891b2", "#db2777", "#65a30d"]
# DAY_START, DAY_END (models): the hours the week view shows (bookings outside them are
# clipped to its edges), and what an "All day" booking covers
FEED_PAST = timedelta(days=90)   # how far back a feed goes


def can_change(user: User | None, booking: Booking) -> bool:
    return user is not None and (user.is_admin or booking.user_id == user.id
                                 or booking.equipment.responsible_id == user.id)


def on_weekend(start: datetime, end: datetime) -> bool:
    """Whether start–end takes in any of a Saturday or Sunday (ending at
    Saturday 00:00 doesn't)."""
    day = start.date()
    while datetime.combine(day, datetime.min.time()) < end:
        if day.weekday() >= 5:
            return True
        day += timedelta(days=1)
    return False


async def clash(db: AsyncSession, equipment_id: int, start: datetime, end: datetime,
                exclude_id: int | None = None) -> Booking | None:
    """The first booking on the equipment that overlaps start–end, if any."""
    q = (select(Booking).where(Booking.equipment_id == equipment_id, Booking.start < end, Booking.end > start)
         .order_by(Booking.start).limit(1))
    if exclude_id is not None:
        q = q.where(Booking.id != exclude_id)
    return (await db.execute(q)).scalar_one_or_none()


async def all_equipment(db: AsyncSession, active_only: bool = False) -> list[Equipment]:
    q = select(Equipment).order_by(Equipment.name)
    if active_only:
        q = q.where(Equipment.active.is_(True))
    return list((await db.execute(q)).scalars())


async def between(db: AsyncSession, start: datetime, end: datetime,
                  equipment_ids: list[int] | None = None) -> list[Booking]:
    """Bookings that overlap start–end, on the given equipment (None: all)."""
    q = select(Booking).where(Booking.start < end, Booking.end > start).order_by(Booking.start)
    if equipment_ids is not None:
        q = q.where(Booking.equipment_id.in_(equipment_ids))
    return list((await db.execute(q)).scalars())


async def upcoming_of(db: AsyncSession, user: User, now: datetime) -> list[Booking]:
    return list((await db.execute(select(Booking).where(Booking.user_id == user.id, Booking.end > now)
                                  .order_by(Booking.start))).scalars())


async def of_sample(db: AsyncSession, sample_id: int) -> list[Booking]:
    """The bookings that name the sample, newest first."""
    return list((await db.execute(select(Booking).join(BookingSample, BookingSample.booking_id == Booking.id)
                                  .where(BookingSample.sample_id == sample_id)
                                  .order_by(Booking.start.desc()))).scalars())


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_grid(monday: date, bookings: list[Booking]) -> list[dict]:
    """The week's seven days, each with its bookings placed on the day's
    DAY_START–DAY_END strip: top and height in % of it, and a column (lane)
    so that bookings at the same time on different equipment sit side by side."""
    days = []
    span = (DAY_END - DAY_START) * 60
    for i in range(7):
        day = monday + timedelta(days=i)
        lo, hi = datetime.combine(day, datetime.min.time()) + timedelta(hours=DAY_START), \
            datetime.combine(day, datetime.min.time()) + timedelta(hours=DAY_END)
        placed = []
        for b in bookings:
            s, e = max(b.start, lo), min(b.end, hi)
            if s >= e:
                continue
            placed.append({"booking": b, "top": (s - lo).total_seconds() / 60 / span * 100,
                           "height": (e - s).total_seconds() / 60 / span * 100, "s": s, "e": e,
                           "before": b.start < lo, "after": b.end > hi})
        # Lanes: each booking takes the first lane free at its start; all of a
        # cluster of overlapping bookings share the cluster's lane count.
        placed.sort(key=lambda p: (p["s"], p["e"]))
        lane_ends: list[datetime] = []
        cluster: list[dict] = []
        cluster_end = None
        for p in placed:
            if cluster_end is not None and p["s"] >= cluster_end:
                for q in cluster:
                    q["lanes"] = len(lane_ends)
                cluster, lane_ends, cluster_end = [], [], None
            for n, lane_end in enumerate(lane_ends):
                if lane_end <= p["s"]:
                    p["lane"], lane_ends[n] = n, p["e"]
                    break
            else:
                p["lane"] = len(lane_ends)
                lane_ends.append(p["e"])
            cluster.append(p)
            cluster_end = max(cluster_end, p["e"]) if cluster_end else p["e"]
        for q in cluster:
            q["lanes"] = len(lane_ends)
        days.append({"date": day, "bookings": placed})
    return days


async def samples_by_codes(db: AsyncSession, text: str) -> tuple[list[Sample], list[str]]:
    """The samples named in `text` (IDs separated by commas, spaces or new
    lines), and the IDs not found."""
    codes = [c for c in text.replace(",", " ").split() if c]
    found, missing = [], []
    for code in dict.fromkeys(codes):
        sample = (await db.execute(select(Sample).where(Sample.code == code))).scalar_one_or_none()
        if sample is None:
            missing.append(code)
        else:
            found.append(sample)
    return found, missing


# ── Calendar feeds (.ics) ─────────────────────────────────────────────────────

def feed_key(scope: str) -> str:
    """The key in a feed's address; `scope` is "all" or an equipment id."""
    return hmac.new(settings.SECRET_KEY.encode(), f"calendar-feed:{scope}".encode(), hashlib.sha256).hexdigest()[:32]


def feed_url(scope: str) -> str:
    return f"{settings.BASE_URL.rstrip('/')}/calendar/feed/{scope}.ics?key={feed_key(scope)}"


def _utc(moment: datetime) -> str:
    return moment.replace(tzinfo=LAB_TZ).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _escape(text: str) -> str:
    return (text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", ""))


def _fold(line: str) -> str:
    """Lines longer than 75 octets go on continuation lines (RFC 5545 3.1)."""
    out, current = [], b""
    for ch in line:
        encoded = ch.encode()
        if len(current) + len(encoded) > (75 if not out else 74):
            out.append(current.decode())
            current = b""
        current += encoded
    out.append(current.decode())
    return "\r\n ".join(out)


def ics(bookings: list[Booking], name: str) -> str:
    host = settings.BASE_URL.split("://")[-1].split("/")[0].split(":")[0] or "logbook"
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//CTN Logbook//Calendar//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", f"X-WR-CALNAME:{_escape(name)}", "X-WR-TIMEZONE:Europe/Lisbon"]
    for b in bookings:
        who = b.user.display_name if b.user else ""
        description = [b.purpose or ""]
        if b.samples:
            description.append("Samples: " + ", ".join(s.code or s.label or str(s.id) for s in b.samples))
        description.append(f"{settings.BASE_URL.rstrip('/')}/calendar/{b.id}/edit")
        lines += ["BEGIN:VEVENT", f"UID:booking-{b.id}@{host}", f"DTSTAMP:{now}",
                  f"DTSTART:{_utc(b.start)}", f"DTEND:{_utc(b.end)}",
                  f"SUMMARY:{_escape(f'{b.equipment.name}: {who}')}",
                  f"DESCRIPTION:{_escape(chr(10).join(d for d in description if d))}"]
        if b.equipment.location:
            lines.append(f"LOCATION:{_escape(b.equipment.location)}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"

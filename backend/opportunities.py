"""Opportunities: schools, fellowships, funding calls and transnational access
people in the lab might apply to (Opportunities tab, routers/opportunities.py).

They come from the sources admins keep (opportunities_fetch.py), from
newsletters in the logbook's mailbox (inbox.py), or from people adding them.
All wait as `pending` until an admin publishes them (an admin's own go
straight up). Users who ask for it get a weekly e-mail of what was published.

`loop` runs for as long as the app does: every hour it reads the mailbox and
checks the sources not checked for SOURCE_EVERY; on Monday mornings it sends
the digest of what was published since the last one.
"""
import asyncio
import logging
from datetime import date, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import inbox, opportunities_fetch
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import Opportunity, OpportunitySource, User

log = logging.getLogger("uvicorn.error")

EVERY = timedelta(hours=1)
SOURCE_EVERY = timedelta(hours=12)
SOON_DAYS = 14   # a deadline this close is highlighted, and listed in the digest


# ── Sources ───────────────────────────────────────────────────────────────────

async def check_source(db: AsyncSession, source: OpportunitySource, today: date | None = None) -> int:
    """Read one source and add what is new as pending opportunities; how many. Commits."""
    result = await asyncio.to_thread(opportunities_fetch.fetch, source.kind, source.url, source.keyword_list,
                                     source.page_hash, today)
    source.last_checked_at = datetime.now()
    source.last_error = result.error
    if result.page_hash:
        source.page_hash = result.page_hash
    known = set((await db.execute(select(Opportunity.external_id).where(
        Opportunity.source_id == source.id, Opportunity.external_id.in_([f.external_id for f in result.found])
    ))).scalars()) if result.found else set()
    added = 0
    for item in result.found:
        if item.external_id in known:
            continue
        known.add(item.external_id)
        db.add(Opportunity(
            title=item.title or f"{source.name}: the page changed", kind=item.kind or "other", status="pending",
            organiser=item.organiser or source.name, url=item.url, description=item.description,
            location=item.location, starts_on=item.starts_on, ends_on=item.ends_on, deadline=item.deadline,
            source_id=source.id, external_id=item.external_id))
        added += 1
    await db.commit()
    return added


async def check_sources(db: AsyncSession, due_only: bool = True) -> int:
    """Check the active sources (only those not checked for SOURCE_EVERY, with `due_only`)."""
    query = select(OpportunitySource).where(OpportunitySource.active.is_(True))
    if due_only:
        query = query.where(or_(OpportunitySource.last_checked_at.is_(None),
                                OpportunitySource.last_checked_at < datetime.now() - SOURCE_EVERY))
    added = 0
    for source in (await db.execute(query.order_by(OpportunitySource.id))).scalars().all():
        try:
            added += await check_source(db, source)
        except Exception:
            log.exception("Could not check the opportunity source %s", source.name)
            await db.rollback()
    return added


# ── Who reviews ──────────────────────────────────────────────────────────────

async def responsible(db: AsyncSession) -> list[User]:
    """Who is responsible for reviewing: the chosen reviewers, or every admin if nobody is chosen."""
    chosen = (await db.execute(select(User).where(User.reviews_opportunities.is_(True))
                               .order_by(User.name, User.username))).scalars().all()
    return list(chosen) or list((await db.execute(select(User).where(User.is_admin.is_(True))
                                                  .order_by(User.name, User.username))).scalars().all())


# ── Listing ───────────────────────────────────────────────────────────────────

def is_closed(o: Opportunity, today: date) -> bool:
    """Past its deadline, or (with none) over."""
    if o.deadline:
        return o.deadline < today
    end = o.ends_on or o.starts_on
    return bool(end and end < today)


def order_key(o: Opportunity):
    """Soonest deadline first, then those without one by when they start, newest added last."""
    return (o.deadline is None, o.deadline or date.max, o.starts_on or date.max, -(o.id or 0))


# ── Weekly e-mail ─────────────────────────────────────────────────────────────

async def digest_contents(db: AsyncSession, today: date) -> tuple[list[Opportunity], list[Opportunity]]:
    """(published since the last digest, other published ones with a deadline in the next SOON_DAYS)."""
    published = (await db.execute(select(Opportunity).where(Opportunity.status == "published"))).scalars().all()
    new = sorted((o for o in published if o.in_digest_at is None and not is_closed(o, today)), key=order_key)
    soon = sorted((o for o in published if o.in_digest_at is not None and o.deadline
                   and today <= o.deadline <= today + timedelta(days=SOON_DAYS)), key=order_key)
    return new, soon


def _line(o: Opportunity, deadline_word: str) -> str:
    bits = [o.title]
    if o.deadline:
        bits.append(f"{deadline_word} {o.deadline:%Y-%m-%d}")
    if o.location:
        bits.append(o.location)
    return " — ".join(bits)


def digest_text(new: list[Opportunity], soon: list[Opportunity]) -> str:
    from backend.email_utils import _bilingual
    link = f"{settings.BASE_URL.rstrip('/')}/opportunities/"

    def part(lang: str) -> str:
        pt = lang == "pt"
        word = "prazo" if pt else "deadline"
        lines = ["Novas oportunidades no logbook:" if pt else "New opportunities in the logbook:", ""]
        for o in new:
            lines.append(f"• {_line(o, word)}")
            if o.funding:
                lines.append(f"  {o.funding}")
            if o.url:
                lines.append(f"  {o.url}")
        if soon:
            lines += ["", "Prazos a terminar em breve:" if pt else "Deadlines coming up:", ""]
            lines += [f"• {_line(o, word)}" for o in soon]
        lines += ["", (f"Todas as oportunidades: {link}" if pt else f"All opportunities: {link}"),
                  ("Para deixar de receber este e-mail, desligue-o nessa página."
                   if pt else "To stop getting this e-mail, turn it off on that page.")]
        return "\n".join(lines)
    return _bilingual(part("pt"), part("en"))


async def send_digest(db: AsyncSession, today: date | None = None) -> int:
    """E-mail what was published since the last digest to everyone who asked; how many got it.
    Nothing new, nothing sent. The opportunities sent are marked, so none goes out twice."""
    from backend.email_utils import send_email
    today = today or date.today()
    new, soon = await digest_contents(db, today)
    if not new:
        return 0
    readers = (await db.execute(select(User).where(User.opportunity_digest.is_(True), User.email.is_not(None)))).scalars().all()
    body = digest_text(new, soon)
    subject = f"Oportunidades / Opportunities ({len(new)})"
    sent = 0
    if settings.SMTP_PASSWORD:
        for reader in readers:
            try:
                await send_email(reader.email, subject, body)
                sent += 1
            except Exception as exc:
                log.warning("Could not send the opportunities digest to %s: %s", reader.username, exc)
    now = datetime.now()
    for o in new:
        o.in_digest_at = now
    await db.commit()
    return sent


# ── For as long as the app runs ───────────────────────────────────────────────

async def run_once(now: datetime | None = None) -> None:
    now = now or datetime.now()
    async with AsyncSessionLocal() as db:
        await inbox.check(db)
    async with AsyncSessionLocal() as db:
        await check_sources(db)
    if now.weekday() == 0 and now.hour >= 8:   # Monday morning, once
        async with AsyncSessionLocal() as db:
            last = (await db.execute(select(func.max(Opportunity.in_digest_at)))).scalar()
            if last is None or last < now - timedelta(days=6):
                await send_digest(db, now.date())


async def loop() -> None:
    if not settings.OPPORTUNITIES_FETCH:
        return
    await asyncio.sleep(60)   # let the app finish starting
    while True:
        try:
            await run_once()
        except Exception:
            log.exception("Could not look for opportunities")
        await asyncio.sleep(EVERY.total_seconds())

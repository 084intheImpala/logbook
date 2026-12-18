"""Opportunities: schools, fellowships, funding calls and transnational access
people in the lab might apply to (Opportunities tab, routers/opportunities.py).

They come from the sources admins keep (opportunities_fetch.py), from
newsletters in the logbook's mailbox (inbox.py), or from people adding them.
All wait as `pending` until an admin publishes them (an admin's own go
straight up). Users who ask for it get a weekly e-mail of what was published.

Each person marks what they have read (their New list is what they haven't) and stars what
interests them; anyone can recommend one to people or a team (pinned on the recipients' list,
e-mailed, and featured in their next weekly e-mail with their starred ones that close soon).

`loop` runs for as long as the app does: every hour it reads the mailbox and
checks the sources not checked for SOURCE_EVERY; on Monday mornings it sends
the digest of what was published since the last one.
"""
import asyncio
import logging
import re
import urllib.parse
from datetime import date, datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import inbox, opportunities_fetch
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import (Opportunity, OpportunityMark, OpportunityRecommendation, OpportunitySource, Team,
                            TeamMember, User)

log = logging.getLogger("uvicorn.error")

EVERY = timedelta(hours=1)
SOURCE_EVERY = timedelta(hours=12)
SOON_DAYS = 14   # a deadline this close is highlighted, and listed in the digest


# ── Sources ───────────────────────────────────────────────────────────────────

# ── Duplicates ────────────────────────────────────────────────────────────────

def same_link_key(url: str | None) -> str | None:
    """A link, written so the same page compares equal: no scheme, www., fragment,
    tracking parameters or trailing slash; lower-case host."""
    if not url:
        return None
    parts = urllib.parse.urlsplit(url.strip())
    if not parts.netloc:
        return None
    query = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(parts.query)
                                    if not k.lower().startswith(("utm_", "mc_")) and k.lower() not in ("fbclid", "gclid")])
    host = parts.netloc.lower().removeprefix("www.")
    return f"{host}{parts.path.rstrip('/')}" + (f"?{query}" if query else "")


_COMMON = {"the", "and", "for", "with", "from", "school", "call", "calls", "workshop", "course", "training",
           "conference", "meeting", "international", "joint", "new", "open", "programme", "program", "edition"}


def words(text: str | None) -> set[str]:
    """The words that tell titles apart (three letters or more, not the commonest ones)."""
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) >= 3 and w not in _COMMON}


def looks_alike(a: str, b: str) -> bool:
    """Titles sharing most of their telling words."""
    wa, wb = words(a), words(b)
    if len(wa) < 2 or len(wb) < 2:
        return False
    return len(wa & wb) / min(len(wa), len(wb)) >= 0.6


async def link_taken(db: AsyncSession, url: str | None, exclude_id: int | None = None) -> Opportunity | None:
    """Another opportunity (not a newsletter) with the same link, if any."""
    key = same_link_key(url)
    if not key:
        return None
    others = (await db.execute(select(Opportunity).where(
        Opportunity.url.is_not(None), Opportunity.from_newsletter.is_(False),
        Opportunity.id != (exclude_id or 0)))).scalars()
    return next((o for o in others if same_link_key(o.url) == key), None)


async def similar(db: AsyncSession, user: User, title: str = "", organiser: str = "", url: str = "",
                  exclude_id: int | None = None, latest: int = 8) -> dict:
    """What is already here that the opportunity being written may repeat: the same link,
    similar titles, and the latest from the same organiser (matched on its words, in the
    organiser, the source's name or the title). Reviewers see everything; anyone else the
    published ones and their own."""
    query = select(Opportunity).where(Opportunity.from_newsletter.is_(False), Opportunity.id != (exclude_id or 0))
    if not user.can_review_opportunities:
        query = query.where(or_(Opportunity.status == "published", Opportunity.added_by_id == user.id))
    candidates = (await db.execute(query.order_by(Opportunity.id.desc()))).scalars().all()
    key = same_link_key(url)
    same_link = [o for o in candidates if key and same_link_key(o.url) == key]
    shown = {o.id for o in same_link}
    alike = [o for o in candidates if o.id not in shown and title and looks_alike(title, o.title)][:latest]
    shown |= {o.id for o in alike}
    who = {w for w in re.findall(r"[a-z0-9]+", organiser.lower()) if len(w) >= 3 or organiser.strip().isupper()}
    who = who or {w.lower() for w in re.findall(r"\b[A-Z][A-Z0-9-]{2,}\b", title)}   # e.g. IAEA in the title

    def by(o: Opportunity) -> bool:
        text = " ".join(filter(None, (o.organiser, o.source.name if o.source else None, o.title))).lower()
        found = set(re.findall(r"[a-z0-9]+", text))
        return bool(who) and who <= found
    from_them = [o for o in candidates if o.id not in shown and by(o)][:latest]
    return {"same_link": same_link, "alike": alike, "from_them": from_them, "who": " ".join(sorted(who)).upper()}


async def check_source(db: AsyncSession, source: OpportunitySource, today: date | None = None) -> int:
    """Read one source and add what is new as pending opportunities; how many. Commits.
    An entry whose link is already here (added by hand, or by another source) is left out."""
    result = await asyncio.to_thread(opportunities_fetch.fetch, source.kind, source.url, source.keyword_list,
                                     source.page_hash, today)
    source.last_checked_at = datetime.now()
    source.last_error = result.error
    if result.page_hash:
        source.page_hash = result.page_hash
    known = set((await db.execute(select(Opportunity.external_id).where(
        Opportunity.source_id == source.id, Opportunity.external_id.in_([f.external_id for f in result.found])
    ))).scalars()) if result.found else set()
    links = {same_link_key(u) for u in (await db.execute(
        select(Opportunity.url).where(Opportunity.url.is_not(None), Opportunity.from_newsletter.is_(False))
    )).scalars()} if result.found else set()
    added = 0
    for item in result.found:
        if item.external_id in known:
            continue
        known.add(item.external_id)
        link = same_link_key(item.url) if source.kind != "page" else None
        if link and link in links:
            continue
        links.add(link)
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


# ── Read, starred, recommended (each person's own) ───────────────────────────

def open_clause(today: date):
    """SQL for "not closed" (`is_closed`): deadline still to come; or, with none, not over."""
    end = func.coalesce(Opportunity.ends_on, Opportunity.starts_on)
    return or_(Opportunity.deadline >= today, and_(Opportunity.deadline.is_(None), or_(end.is_(None), end >= today)))


async def marks_for(db: AsyncSession, user: User, ids=None) -> dict[int, OpportunityMark]:
    """The user's marks by opportunity id (only those in `ids`, if given)."""
    query = select(OpportunityMark).where(OpportunityMark.user_id == user.id)
    if ids is not None:
        ids = list(ids)
        if not ids:
            return {}
        query = query.where(OpportunityMark.opportunity_id.in_(ids))
    return {m.opportunity_id: m for m in (await db.execute(query)).scalars()}


async def _mark(db: AsyncSession, user: User, opportunity_id: int, marks: dict) -> OpportunityMark:
    mark = marks.get(opportunity_id)
    if mark is None:
        mark = marks[opportunity_id] = OpportunityMark(user_id=user.id, opportunity_id=opportunity_id, starred=False)
        db.add(mark)
    return mark


async def published_ids(db: AsyncSession, ids) -> list[int]:
    """Those of `ids` that are published (only those can be marked or recommended)."""
    ids = {int(i) for i in ids}
    if not ids:
        return []
    return list((await db.execute(select(Opportunity.id).where(
        Opportunity.id.in_(ids), Opportunity.status == "published"))).scalars())


async def set_read(db: AsyncSession, user: User, ids, read: bool = True) -> int:
    """Mark these published opportunities read (or unread again); how many. The caller commits."""
    ids = await published_ids(db, ids)
    marks = await marks_for(db, user, ids)
    now = datetime.now()
    for i in ids:
        mark = await _mark(db, user, i, marks)
        mark.read_at = (mark.read_at or now) if read else None
    return len(ids)


async def set_star(db: AsyncSession, user: User, opportunity_id: int, starred: bool | None = None) -> bool:
    """Star it (or not; None: the other way round from now); whether it is starred. The caller commits."""
    marks = await marks_for(db, user, [opportunity_id])
    mark = await _mark(db, user, opportunity_id, marks)
    mark.starred = (not mark.starred) if starred is None else starred
    return mark.starred


async def unread_count(db: AsyncSession, user: User, today: date | None = None) -> int:
    """Published, open opportunities the user hasn't read (closed ones never count)."""
    today = today or date.today()
    read = select(OpportunityMark.opportunity_id).where(
        OpportunityMark.user_id == user.id, OpportunityMark.read_at.is_not(None))
    return (await db.execute(select(func.count()).select_from(Opportunity).where(
        Opportunity.status == "published", open_clause(today), Opportunity.id.not_in(read)))).scalar() or 0


async def badge_count(db: AsyncSession, user: User, today: date | None = None) -> int:
    """The sidebar's count: unread open ones, plus those recommended to the user they have already read."""
    today = today or date.today()
    read = select(OpportunityMark.opportunity_id).where(
        OpportunityMark.user_id == user.id, OpportunityMark.read_at.is_not(None))
    recommended = select(OpportunityRecommendation.opportunity_id).where(
        OpportunityRecommendation.to_user_id == user.id, OpportunityRecommendation.seen_at.is_(None))
    return (await db.execute(select(func.count()).select_from(Opportunity).where(
        Opportunity.status == "published",
        or_(and_(open_clause(today), Opportunity.id.not_in(read)), Opportunity.id.in_(recommended))))).scalar() or 0


async def recommended_to(db: AsyncSession, user: User) -> list[OpportunityRecommendation]:
    """What was recommended to the user and they haven't said "Got it" to, newest first (published only)."""
    return list((await db.execute(
        select(OpportunityRecommendation).join(Opportunity, Opportunity.id == OpportunityRecommendation.opportunity_id)
        .where(OpportunityRecommendation.to_user_id == user.id, OpportunityRecommendation.seen_at.is_(None),
               Opportunity.status == "published")
        .order_by(OpportunityRecommendation.id.desc()))).scalars())


async def recommendable(db: AsyncSession, sender: User) -> tuple[list[User], list[Team]]:
    """Who the sender can recommend to: everyone else who uses Opportunities; and the teams."""
    people = [u for u in (await db.execute(select(User).order_by(User.name, User.username))).scalars()
              if u.id != sender.id and u.has_area("opportunities")]
    teams = list((await db.execute(select(Team).order_by(Team.name))).scalars())
    return people, teams


async def recommend(db: AsyncSession, sender: User, o: Opportunity, user_ids=(), team_ids=(),
                    note: str | None = None) -> list[User]:
    """Recommend `o` to these people and the members of these teams who use Opportunities, but not to the
    sender, nor to someone it is already waiting for. Returns who gets it (to e-mail). The caller commits."""
    note = (note or "").strip()[:2000] or None
    chosen: dict[int, int | None] = {int(i): None for i in user_ids}   # user id → the team it came through
    for team_id in team_ids:
        for (member_id,) in (await db.execute(select(TeamMember.user_id).where(TeamMember.team_id == int(team_id)))).all():
            chosen.setdefault(member_id, int(team_id))
    chosen.pop(sender.id, None)
    if not chosen:
        return []
    waiting = set((await db.execute(select(OpportunityRecommendation.to_user_id).where(
        OpportunityRecommendation.opportunity_id == o.id, OpportunityRecommendation.seen_at.is_(None)))).scalars())
    people = (await db.execute(select(User).where(User.id.in_(list(chosen))))).scalars().all()
    got = [u for u in people if u.id not in waiting and u.has_area("opportunities")]
    for u in got:
        db.add(OpportunityRecommendation(opportunity_id=o.id, from_user_id=sender.id, to_user_id=u.id,
                                         team_id=chosen[u.id], note=note))
    return got


async def seen(db: AsyncSession, user: User, opportunity_id: int) -> int:
    """The user said "Got it": the recommendations of it to them stop being pinned. The caller commits."""
    recs = (await db.execute(select(OpportunityRecommendation).where(
        OpportunityRecommendation.to_user_id == user.id, OpportunityRecommendation.opportunity_id == opportunity_id,
        OpportunityRecommendation.seen_at.is_(None)))).scalars().all()
    for r in recs:
        r.seen_at = datetime.now()
    return len(recs)


async def featured(db: AsyncSession, reader: User, today: date) -> tuple[list[OpportunityRecommendation], list[Opportunity]]:
    """For the reader's weekly e-mail: recommendations to them not yet in one (open ones), and their
    starred opportunities whose deadline is in the next SOON_DAYS."""
    recs = [r for r in (await db.execute(
        select(OpportunityRecommendation).join(Opportunity, Opportunity.id == OpportunityRecommendation.opportunity_id)
        .where(OpportunityRecommendation.to_user_id == reader.id, OpportunityRecommendation.in_digest_at.is_(None),
               Opportunity.status == "published", open_clause(today))
        .order_by(OpportunityRecommendation.id))).scalars()]
    starred = (await db.execute(
        select(Opportunity).join(OpportunityMark, OpportunityMark.opportunity_id == Opportunity.id)
        .where(OpportunityMark.user_id == reader.id, OpportunityMark.starred.is_(True),
               Opportunity.status == "published", Opportunity.deadline >= today,
               Opportunity.deadline <= today + timedelta(days=SOON_DAYS)))).scalars().all()
    return recs, sorted(starred, key=order_key)


# ── Weekly e-mail ─────────────────────────────────────────────────────────────

async def digest_contents(db: AsyncSession, today: date) -> tuple[list[Opportunity], list[Opportunity]]:
    """(published since the last digest, other published ones with a deadline in the next SOON_DAYS)."""
    published = (await db.execute(select(Opportunity).where(Opportunity.status == "published"))).scalars().all()
    new = sorted((o for o in published if o.in_digest_at is None and not is_closed(o, today)), key=order_key)
    soon = sorted((o for o in published if o.in_digest_at is not None and o.deadline
                   and today <= o.deadline <= today + timedelta(days=SOON_DAYS)), key=order_key)
    return new, soon


def wanted(reader: User, o: Opportunity) -> bool:
    """Whether `o` goes in `reader`'s weekly e-mail: one of its fields among the reader's, and for one of
    the reader's audiences. Nothing chosen (or nothing said on the opportunity) lets it through."""
    fields, audience = reader.digest_field_list, reader.digest_audience_list
    if fields and o.field_list and not set(fields) & set(o.field_list):
        return False
    if audience and o.audience_list and not set(audience) & set(o.audience_list):
        return False
    return True


def _line(o: Opportunity, deadline_word: str) -> str:
    bits = [o.title]
    if o.deadline:
        bits.append(f"{deadline_word} {o.deadline:%Y-%m-%d}")
    if o.location:
        bits.append(o.location)
    return " — ".join(bits)


def digest_text(new: list[Opportunity], soon: list[Opportunity], chosen: bool = False,
                recs: list[OpportunityRecommendation] = (), starred: list[Opportunity] = ()) -> str:
    """`chosen`: the reader picked fields or audiences (said at the end, with where to change it).
    `recs` (recommended to the reader) and `starred` (theirs, closing soon) come first, as "Featured for you"."""
    from backend.email_utils import _bilingual
    link = f"{settings.BASE_URL.rstrip('/')}/opportunities/"

    def part(lang: str) -> str:
        pt = lang == "pt"
        word = "prazo" if pt else "deadline"
        lines = []
        if recs or starred:
            lines += ["Em destaque para si:" if pt else "Featured for you:", ""]
            for r in recs:
                lines.append(f"• {_line(r.opportunity, word)}")
                who = r.from_user.display_name if r.from_user else ("alguém" if pt else "someone")
                said = f": {r.note}" if r.note else ""
                lines.append(f"  {'Recomendada por' if pt else 'Recommended by'} {who}{said}")
                if r.opportunity.url:
                    lines.append(f"  {r.opportunity.url}")
            for o in starred:
                lines.append(f"• {_line(o, word)}")
                lines.append(f"  {'Marcou-a com estrela; o prazo está a chegar.' if pt else 'You starred it; the deadline is near.'}")
                if o.url:
                    lines.append(f"  {o.url}")
            lines.append("")
        if new:
            lines += ["Novas oportunidades no logbook:" if pt else "New opportunities in the logbook:", ""]
        for o in new:
            lines.append(f"• {_line(o, word)}")
            if o.funding:
                lines.append(f"  {o.funding}")
            if o.url:
                lines.append(f"  {o.url}")
        if soon:
            lines += ["", "Prazos a terminar em breve:" if pt else "Deadlines coming up:", ""]
            lines += [f"• {_line(o, word)}" for o in soon]
        if chosen:
            lines += ["", ("Só as das áreas e para quem escolheu; pode mudar isso na página abaixo."
                           if pt else "Only those in the fields and for whom you chose; change that on the page below.")]
        lines += ["", (f"Todas as oportunidades: {link}" if pt else f"All opportunities: {link}"),
                  ("Para deixar de receber este e-mail, desligue-o nessa página."
                   if pt else "To stop getting this e-mail, turn it off on that page.")]
        return "\n".join(lines)
    return _bilingual(part("pt"), part("en"))


async def send_digest(db: AsyncSession, today: date | None = None) -> int:
    """E-mail what was published since the last digest to everyone who asked, each only what they
    want (`wanted`), with what is featured for them (`featured`: recommended to them, their starred
    ones closing soon); how many got it. Nothing new nor recommended for someone, nothing sent to them
    (their starred ones only come along: they carry no mark, so alone they would go out every hour).
    The new opportunities and the recommendations sent are marked, so none goes out twice."""
    from backend.email_utils import send_email
    today = today or date.today()
    new, soon = await digest_contents(db, today)
    readers = (await db.execute(select(User).where(User.opportunity_digest.is_(True), User.email.is_not(None)))).scalars().all()
    sent = 0
    now = datetime.now()
    if settings.SMTP_PASSWORD:
        for reader in readers:
            recs, starred = await featured(db, reader, today)
            shown = {r.opportunity_id for r in recs} | {o.id for o in starred}
            theirs = [o for o in new if wanted(reader, o) and o.id not in shown]
            if not theirs and not recs:   # starred ones closing soon only come along with something else
                continue
            body = digest_text(theirs, [o for o in soon if wanted(reader, o) and o.id not in shown],
                               chosen=bool(reader.digest_field_list or reader.digest_audience_list),
                               recs=recs, starred=starred)
            subject = f"Oportunidades / Opportunities ({len(theirs) + len(recs) + len(starred)})"
            try:
                await send_email(reader.email, subject, body)
                sent += 1
            except Exception as exc:
                log.warning("Could not send the opportunities digest to %s: %s", reader.username, exc)
                continue
            for r in recs:
                r.in_digest_at = now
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
            stamps = [(await db.execute(select(func.max(Opportunity.in_digest_at)))).scalar(),
                      (await db.execute(select(func.max(OpportunityRecommendation.in_digest_at)))).scalar()]
            last = max((x for x in stamps if x), default=None)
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

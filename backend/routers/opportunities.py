"""Opportunities tab: schools, fellowships, calls and access programmes
(backend/opportunities.py). Everyone sees the published ones and can add one
(an admin publishes it); admins review what the sources and the mailbox found,
and keep the list of sources."""
import re
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend import inbox
from backend import opportunities as opps
from backend.activity import log as log_activity
from backend.auth import require_login
from backend.config import settings
from backend.database import get_db
from backend.i18n import t
from backend.models import (OPPORTUNITY_AUDIENCES, OPPORTUNITY_FIELDS, OPPORTUNITY_KINDS, SOURCE_KINDS, Opportunity,
                            OpportunitySource, User)
from backend.opportunities_fetch import safe_url
from backend.routers.admin import require_admin
from backend.templating import templates

router = APIRouter(prefix="/opportunities", tags=["opportunities"])
admin_router = APIRouter(prefix="/admin/opportunities", tags=["opportunities"])


def _flash(request: Request) -> dict:
    return {"flash": request.session.pop("flash", None), "flash_error": request.session.pop("flash_error", None)}


def error_text(request: Request, error: str) -> str:
    """A source's or the mailbox's error: its message translated, the details as they are."""
    message, _, details = error.partition(": ")
    return t(request, message) + (f": {details}" if details else "")


async def require_reviewer(user: User = Depends(require_login)) -> User:
    """The review queue: the chosen reviewers, and admins."""
    if not user.can_review_opportunities:
        raise HTTPException(status_code=403, detail="Only the opportunity reviewers")
    return user


def can_edit(user: User, o: Opportunity) -> bool:
    return user.can_review_opportunities or (o.added_by_id == user.id and o.status == "pending")


async def _get(db: AsyncSession, opportunity_id: int) -> Opportunity:
    o = await db.get(Opportunity, opportunity_id)
    if o is None:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    return o


# ── The list ──────────────────────────────────────────────────────────────────

SHOWS = ("new", "starred", "all")   # the list's views: not read yet (the default), starred, everything


@router.get("/", response_class=HTMLResponse)
async def opportunity_list(request: Request, db: AsyncSession = Depends(get_db),
                           current_user: User = Depends(require_login)):
    q = (request.query_params.get("q") or "").strip()
    kind = request.query_params.get("kind") or ""
    tag = (request.query_params.get("tag") or "").strip()
    audience = request.query_params.get("audience") or ""
    field = request.query_params.get("field") or ""
    show = request.query_params.get("show") or "new"
    if show not in SHOWS:
        show = "new"
    today = date.today()
    published = (await db.execute(select(Opportunity).where(Opportunity.status == "published"))).scalars().all()
    tags = sorted({x for o in published for x in o.tag_list}, key=str.lower)
    marks = await opps.marks_for(db, current_user)
    # Recommended to the user: pinned at the top (one card each, with everyone who sent it), not repeated below
    pinned: dict[int, list] = {}
    for r in await opps.recommended_to(db, current_user):
        pinned.setdefault(r.opportunity_id, []).append(r)

    def read(o: Opportunity) -> bool:
        return bool(marks.get(o.id) and marks[o.id].read_at)

    def starred(o: Opportunity) -> bool:
        return bool(marks.get(o.id) and marks[o.id].starred)

    def shown(o: Opportunity) -> bool:
        if o.id in pinned:
            return False
        if show == "new" and read(o) or show == "starred" and not starred(o):
            return False
        if kind and o.kind != kind:
            return False
        if tag and tag.lower() not in (x.lower() for x in o.tag_list):
            return False
        if audience and audience not in o.audience_list:
            return False
        if field and field not in o.field_list:   # one of its fields
            return False
        if q:
            text = " ".join(filter(None, (o.title, o.organiser, o.location, o.funding, o.description, o.tags))).lower()
            return all(word in text for word in q.lower().split())
        return True
    found = sorted((o for o in published if shown(o)), key=opps.order_key)
    open_ones = [o for o in found if not opps.is_closed(o, today)]
    mine_waiting = (await db.execute(select(Opportunity).where(
        Opportunity.added_by_id == current_user.id, Opportunity.status == "pending")
        .order_by(Opportunity.id.desc()))).scalars().all()
    people, teams = await opps.recommendable(db, current_user)
    by_id = {o.id: o for o in published}
    query = str(request.url.query)
    return templates.TemplateResponse("opportunities/list.html", {
        "request": request, "current_user": current_user, "today": today, "soon_days": opps.SOON_DAYS,
        "open": open_ones,
        "past": [] if show == "new" else [o for o in found if opps.is_closed(o, today)][::-1],
        "pinned": [(by_id[i], recs) for i, recs in pinned.items() if i in by_id],
        "show": show, "read": read, "starred": starred,
        "counts": {"new": sum(1 for o in published if not read(o) and not opps.is_closed(o, today)),
                   "starred": sum(1 for o in published if starred(o))},
        "back": "/opportunities/" + (f"?{query}" if query else ""),
        "people": people, "teams": teams,
        "mine_waiting": mine_waiting, "kinds": OPPORTUNITY_KINDS, "tags": tags,
        "audiences": OPPORTUNITY_AUDIENCES, "fields": OPPORTUNITY_FIELDS,
        "q": q, "kind": kind, "tag": tag, "audience": audience, "field": field,
        "filtered": bool(q or kind or tag or audience or field),
        "can_edit": lambda o: can_edit(current_user, o), **_flash(request),
    })


def _list_back(form, anchor: str = "") -> RedirectResponse:
    """Back to the list as it was (`back`: its address, filters and view included), at `anchor`."""
    back = str(form.get("back") or "")
    if not back.startswith("/opportunities/") or "\\" in back:
        back = "/opportunities/"
    return RedirectResponse(back.split("#")[0] + anchor, status_code=303)


async def _published(db: AsyncSession, opportunity_id: int) -> Opportunity:
    o = await _get(db, opportunity_id)
    if o.status != "published":
        raise HTTPException(status_code=404)
    return o


@router.post("/read")
async def mark_read(request: Request, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    """"Mark these as read" at the bottom of New: exactly the ids that were shown (`ids`), so one
    published in the meantime stays new."""
    form = await request.form()
    ids = [int(x) for x in form.getlist("ids") if str(x).isdigit()]
    n = await opps.set_read(db, current_user, ids)
    await db.commit()
    request.session["flash"] = t(request, "{n} marked as read.", n=n)
    return _list_back(form)


@router.post("/{opportunity_id}/read")
async def mark_one(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                   current_user: User = Depends(require_login)):
    """One card's ✓: `read=1` marks it read, `read=0` unread again."""
    form = await request.form()
    o = await _published(db, opportunity_id)
    await opps.set_read(db, current_user, [o.id], read=form.get("read") != "0")
    await db.commit()
    return _list_back(form, f"#o{o.id}")


@router.post("/{opportunity_id}/star")
async def star(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
               current_user: User = Depends(require_login)):
    """Star it, or take the star off (`starred=1|0`; not sent: the other way round)."""
    form = await request.form()
    o = await _published(db, opportunity_id)
    given = form.get("starred")
    await opps.set_star(db, current_user, o.id, None if given is None else given == "1")
    await db.commit()
    return _list_back(form, f"#o{o.id}")


@router.post("/{opportunity_id}/seen")
async def got_it(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                 current_user: User = Depends(require_login)):
    """"Got it" on one recommended to the user: no longer pinned, and read."""
    form = await request.form()
    o = await _published(db, opportunity_id)
    await opps.seen(db, current_user, o.id)
    await opps.set_read(db, current_user, [o.id])
    await db.commit()
    return _list_back(form)


async def send_recommendations(sender: User, o: Opportunity, people: list[User], note: str | None) -> None:
    """E-mail each recipient who has an address (shared with the API)."""
    if not settings.SMTP_PASSWORD:
        return
    from backend.email_utils import send_opportunity_recommendation_email
    for u in people:
        if u.email:
            try:
                await send_opportunity_recommendation_email(u.email, sender.display_name, o, note)
            except Exception as exc:
                opps.log.warning("Could not e-mail a recommendation to %s: %s", u.username, exc)


@router.post("/{opportunity_id}/recommend")
async def recommend(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                    current_user: User = Depends(require_login)):
    """Recommend it to people (`users`) and teams (`teams`), with a `note`: pinned on their list and e-mailed."""
    form = await request.form()
    o = await _published(db, opportunity_id)
    users = [x for x in form.getlist("users") if str(x).isdigit()]
    teams = [x for x in form.getlist("teams") if str(x).isdigit()]
    note = str(form.get("note") or "")
    if not users and not teams:
        request.session["flash_error"] = t(request, "Choose someone or a team to recommend it to.")
        return _list_back(form, f"#o{o.id}")
    got = await opps.recommend(db, current_user, o, users, teams, note)
    await db.commit()
    await send_recommendations(current_user, o, got, note.strip() or None)
    request.session["flash"] = (t(request, "Recommended to: {names}.", names=", ".join(u.display_name for u in got)) if got else
                                t(request, "Nobody new to recommend it to: they already have it waiting, or don't use Opportunities."))
    return _list_back(form, f"#o{o.id}")


def _digest_back(form) -> str:
    """The weekly e-mail is also chosen on the profile page, which sends back=/profile."""
    return "/profile#settings" if form.get("back") == "/profile" else "/opportunities/"


@router.post("/digest")
async def toggle_digest(request: Request, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(require_login)):
    form = await request.form()
    current_user.opportunity_digest = form.get("on") == "1"
    await db.commit()
    if current_user.opportunity_digest and not current_user.email:
        request.session["flash_error"] = t(request, "You will get the weekly e-mail once your profile has an e-mail address.")
    else:
        request.session["flash"] = t(request, "You will get the weekly e-mail of new opportunities." if current_user.opportunity_digest
                                     else "You won't get the weekly e-mail any more.")
    return RedirectResponse(_digest_back(form), status_code=303)


@router.post("/digest/choice")
async def digest_choice(request: Request, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(require_login)):
    """Which fields and for whom the weekly e-mail brings (several of each; none ticked = all)."""
    form = await request.form()
    current_user.digest_fields = clean_keys(form.getlist("fields"), OPPORTUNITY_FIELDS)
    current_user.digest_audience = clean_keys(form.getlist("audience"), OPPORTUNITY_AUDIENCES)
    await db.commit()
    request.session["flash"] = t(request, "Your weekly e-mail choice is saved.")
    return RedirectResponse(_digest_back(form), status_code=303)


# ── Adding and changing one ───────────────────────────────────────────────────

def _values(o: Opportunity) -> dict:
    return {k: getattr(o, k) or "" for k in ("title", "kind", "organiser", "url", "location", "funding",
                                             "description", "tags")} | {
        k: getattr(o, k).isoformat() if getattr(o, k) else "" for k in ("deadline", "starts_on", "ends_on")} | {
        "audience": o.audience_list, "fields": o.field_list}


def clean_keys(given, allowed: dict) -> str | None:
    """Ticked keys of a fixed list (audience, fields) as stored: known ones only, in the list's order."""
    return ",".join(k for k in allowed if k in set(given)) or None


def _day(text: str) -> date | None:
    try:
        return date.fromisoformat(text.strip()) if text and text.strip() else None
    except ValueError:
        return None


def clean_tags(text: str) -> str | None:
    """Comma-separated tags as stored: trimmed, each once, in the order given."""
    return ", ".join(dict.fromkeys(x.strip() for x in text.split(",") if x.strip()))[:300] or None


def _read(form, request: Request, o: Opportunity, tr=None) -> tuple[dict, str | None]:
    """Fill `o` from the form; (what was typed, the error if any, put through `tr`: the page's language by default)."""
    tr = tr or (lambda text, **values: t(request, text, **values))
    values = {k: (form.get(k) or "").strip() for k in ("title", "kind", "organiser", "url", "location", "funding",
                                                       "description", "tags", "deadline", "starts_on", "ends_on")}
    values["audience"], values["fields"] = form.getlist("audience"), form.getlist("fields")
    if not values["title"]:
        return values, tr("The opportunity needs a title.")
    url = values["url"]
    if url and not re.match(r"^[a-z][a-z0-9+.-]*:", url, re.IGNORECASE):   # "example.org/x"
        url = f"https://{url}"
    if url and not safe_url(url):
        return values, tr("The link must be a web address (http or https).")
    days = {k: _day(values[k]) for k in ("deadline", "starts_on", "ends_on")}
    for k in days:
        if values[k] and days[k] is None:
            return values, tr("A date isn't valid.")
    if days["starts_on"] and days["ends_on"] and days["ends_on"] < days["starts_on"]:
        return values, tr("It can't end before it starts.")
    o.title = values["title"][:300]
    o.kind = values["kind"] if values["kind"] in OPPORTUNITY_KINDS else "other"
    o.organiser = values["organiser"][:200] or None
    o.url = safe_url(url)
    o.location = values["location"][:200] or None
    o.funding = values["funding"][:300] or None
    o.description = values["description"] or None
    o.tags = clean_tags(values["tags"])
    o.audience = clean_keys(values["audience"], OPPORTUNITY_AUDIENCES)
    o.fields = clean_keys(values["fields"], OPPORTUNITY_FIELDS)
    o.deadline, o.starts_on, o.ends_on = days["deadline"], days["starts_on"], days["ends_on"]
    return values, None


def _form(request, current_user, o: Opportunity | None, values: dict, error=None, newsletter=None, status_code=200,
          duplicate: Opportunity | None = None):
    return templates.TemplateResponse("opportunities/form.html", {
        "request": request, "current_user": current_user, "o": o, "values": values, "error": error,
        "kinds": OPPORTUNITY_KINDS, "audiences": OPPORTUNITY_AUDIENCES, "fields": OPPORTUNITY_FIELDS,
        "newsletter": newsletter, "duplicate": duplicate,
    }, status_code=status_code)


@router.get("/similar", response_class=HTMLResponse)
async def similar(request: Request, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    """The side panel of the form: what is already here that this may repeat."""
    params = request.query_params
    exclude = params.get("exclude") or ""
    found = await opps.similar(db, current_user, title=(params.get("title") or "").strip(),
                               organiser=(params.get("organiser") or "").strip(), url=(params.get("url") or "").strip(),
                               exclude_id=int(exclude) if exclude.isdigit() else None)
    return templates.TemplateResponse("opportunities/_similar.html", {
        "request": request, "current_user": current_user, "today": date.today(), **found})


async def _duplicate(db: AsyncSession, form, o: Opportunity) -> Opportunity | None:
    """Another opportunity with the same link, unless the form says to save it anyway."""
    if form.get("duplicate_ok") == "1":
        return None
    return await opps.link_taken(db, o.url, exclude_id=o.id)


@router.get("/new", response_class=HTMLResponse)
async def new_form(request: Request, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    """`?from=<id>`: an admin making an opportunity out of a newsletter, shown beside the form."""
    newsletter, values = None, {"kind": "school"}
    source_id = request.query_params.get("from") or ""
    if current_user.can_review_opportunities and source_id.isdigit():
        newsletter = await db.get(Opportunity, int(source_id))
        if newsletter is not None:
            values = {"kind": "other", "organiser": newsletter.organiser or ""}
    return _form(request, current_user, None, values, newsletter=newsletter)


@router.post("/new")
async def add(request: Request, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_login)):
    form = await request.form()
    o = Opportunity(added_by_id=current_user.id)
    values, error = _read(form, request, o)
    newsletter = None
    if current_user.can_review_opportunities and str(form.get("from") or "").isdigit():
        newsletter = await db.get(Opportunity, int(form["from"]))
    if error:
        return _form(request, current_user, None, values, error, newsletter=newsletter, status_code=422)
    if duplicate := await _duplicate(db, form, o):
        return _form(request, current_user, None, values, t(request, "This link is already here: {title}.", title=duplicate.title),
                     newsletter=newsletter, status_code=409, duplicate=duplicate)
    if current_user.can_review_opportunities:
        o.status, o.reviewed_by_id, o.published_at = "published", current_user.id, datetime.now()
        request.session["flash"] = t(request, "{title} published.", title=o.title)
    else:
        request.session["flash"] = t(request, "Thank you! {title} will be shown once it has been reviewed.", title=o.title)
    db.add(o)
    await db.commit()
    if newsletter is not None:
        return RedirectResponse(f"/opportunities/new?from={newsletter.id}#newsletter", status_code=303)
    return RedirectResponse("/opportunities/", status_code=303)


@router.get("/{opportunity_id}/edit", response_class=HTMLResponse)
async def edit_form(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                    current_user: User = Depends(require_login)):
    o = await _get(db, opportunity_id)
    if not can_edit(current_user, o):
        raise HTTPException(status_code=403, detail="Only an admin or who added it can change it")
    return _form(request, current_user, o, _values(o))


@router.post("/{opportunity_id}/edit")
async def save(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
               current_user: User = Depends(require_login)):
    o = await _get(db, opportunity_id)
    if not can_edit(current_user, o):
        raise HTTPException(status_code=403, detail="Only an admin or who added it can change it")
    form = await request.form()
    values, error = _read(form, request, o)
    if error:
        await db.rollback()
        return _form(request, current_user, o, values, error, status_code=422)
    if duplicate := await _duplicate(db, form, o):
        await db.rollback()
        return _form(request, current_user, o, values, t(request, "This link is already here: {title}.", title=duplicate.title),
                     status_code=409, duplicate=duplicate)
    back = "/opportunities/"
    if current_user.can_review_opportunities and form.get("publish") == "1" and o.status != "published":
        _publish(db, current_user, o)
        request.session["flash"] = t(request, "{title} published.", title=o.title)
        back = "/admin/opportunities"
    else:
        request.session["flash"] = t(request, "{title} saved.", title=o.title)
        if o.status != "published":
            back = "/admin/opportunities" if current_user.can_review_opportunities else back
    await db.commit()
    return RedirectResponse(back, status_code=303)


async def remove(db: AsyncSession, o: Opportunity) -> bool:
    """Delete it; one found by a source or in the mailbox is kept as dismissed instead, so it
    isn't found again (then False)."""
    kept = o.source_id is not None or o.from_newsletter
    if kept:
        o.status = "dismissed"
    else:
        await db.delete(o)
    await db.commit()
    return not kept


@router.post("/{opportunity_id}/delete")
async def delete(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                 current_user: User = Depends(require_login)):
    o = await _get(db, opportunity_id)
    if not can_edit(current_user, o):
        raise HTTPException(status_code=403, detail="Only an admin or who added it can delete it")
    await remove(db, o)
    request.session["flash"] = t(request, "{title} deleted.", title=o.title)
    return RedirectResponse(request.headers.get("referer", "").split("?")[0].endswith("/admin/opportunities")
                            and "/admin/opportunities" or "/opportunities/", status_code=303)


# ── Admins: the review queue ──────────────────────────────────────────────────

def _publish(db: AsyncSession, admin: User, o: Opportunity, note: str | None = None) -> None:
    o.status, o.reviewed_by_id, o.published_at = "published", admin.id, datetime.now()
    log_activity(db, admin, "opportunity_published", o.title[:200], detail=note)


def _dismiss(db: AsyncSession, admin: User, o: Opportunity, note: str | None = None) -> None:
    o.status, o.reviewed_by_id = "dismissed", admin.id
    log_activity(db, admin, "opportunity_dismissed", o.title[:200], detail=note)


@admin_router.get("", response_class=HTMLResponse)
async def queue(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_reviewer)):
    pending = (await db.execute(select(Opportunity).where(Opportunity.status == "pending")
                                .order_by(Opportunity.from_newsletter, Opportunity.id.desc()))).scalars().all()
    dismissed = (await db.execute(select(Opportunity).where(Opportunity.status == "dismissed")
                                  .order_by(Opportunity.id.desc()).limit(30))).scalars().all()
    return templates.TemplateResponse("opportunities/queue.html", {
        "request": request, "current_user": admin, "pending": pending, "dismissed": dismissed,
        "reviewers": await opps.responsible(db),
        "kinds": OPPORTUNITY_KINDS, "audiences": OPPORTUNITY_AUDIENCES, "fields": OPPORTUNITY_FIELDS, **_flash(request),
    })


@admin_router.post("/{opportunity_id}/publish")
async def publish(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                  admin: User = Depends(require_reviewer)):
    o = await _get(db, opportunity_id)
    if o.from_newsletter:
        request.session["flash_error"] = t(request, "A newsletter isn't published as it is: make opportunities from it.")
    else:
        _publish(db, admin, o)
        await db.commit()
        request.session["flash"] = t(request, "{title} published.", title=o.title)
    return RedirectResponse("/admin/opportunities", status_code=303)


@admin_router.post("/{opportunity_id}/dismiss")
async def dismiss(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                  admin: User = Depends(require_reviewer)):
    o = await _get(db, opportunity_id)
    _dismiss(db, admin, o)
    await db.commit()
    request.session["flash"] = t(request, "{title} dismissed.", title=o.title)
    return RedirectResponse("/admin/opportunities", status_code=303)


@admin_router.post("/{opportunity_id}/restore")
async def restore(request: Request, opportunity_id: int, db: AsyncSession = Depends(get_db),
                  admin: User = Depends(require_reviewer)):
    """Back to the queue (a dismissed one), or off the page (a published one)."""
    o = await _get(db, opportunity_id)
    o.status = "pending"
    await db.commit()
    request.session["flash"] = t(request, "{title} is waiting for review again.", title=o.title)
    return RedirectResponse("/admin/opportunities", status_code=303)


async def check_everything(db: AsyncSession) -> tuple[dict, int]:
    """Read the mailbox and every active source: (what inbox.check did, how many new from the sources)."""
    mail = await inbox.check(db)
    return mail, await opps.check_sources(db, due_only=False)


@admin_router.post("/check")
async def check_now(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_reviewer)):
    """Read the mailbox and every active source now."""
    mail, added = await check_everything(db)
    request.session["flash"] = t(request, "{n} new from the sources, {m} newsletters, {f} e-mails forwarded.",
                                 n=added, m=mail["newsletters"], f=mail["forwarded"])
    if mail["error"]:
        request.session["flash_error"] = t(request, "Mailbox: {error}", error=error_text(request, mail["error"]))
    return RedirectResponse(request.headers.get("referer") or "/admin/opportunities", status_code=303)


# ── Admins: the sources ───────────────────────────────────────────────────────

@admin_router.get("/sources", response_class=HTMLResponse)
async def sources_page(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    sources = (await db.execute(select(OpportunitySource).order_by(OpportunitySource.name))).scalars().all()
    counts = dict((await db.execute(select(Opportunity.source_id, func.count())
                                    .where(Opportunity.status == "published").group_by(Opportunity.source_id))).all())
    return templates.TemplateResponse("opportunities/sources.html", {
        "request": request, "current_user": admin, "sources": sources, "counts": counts, "kinds": SOURCE_KINDS,
        "mail": inbox.STATUS, "mailbox": settings.SMTP_USER, "folder": settings.IMAP_FOLDER,
        "forward_to": await inbox.forward_to(db), "error_text": lambda e: error_text(request, e), **_flash(request),
    })


def _read_source(form, request: Request, source: OpportunitySource) -> str | None:
    """Fill `source` from the form (name, url, kind, keywords, active); the error, if any."""
    name, url, kind = (form.get("name") or "").strip(), (form.get("url") or "").strip(), form.get("kind") or ""
    if not name or not url:
        return t(request, "A source needs a name and an address.")
    if not safe_url(url):
        return t(request, "The link must be a web address (http or https).")
    if kind not in SOURCE_KINDS:
        return t(request, "Choose what kind of source it is.")
    if source.url != url or source.kind != kind:
        source.page_hash = None
    source.name, source.url, source.kind = name[:200], url[:500], kind
    source.keywords = ", ".join(k for k in (x.strip() for x in (form.get("keywords") or "").split(",")) if k)[:500] or None
    source.active = form.get("active", "1") == "1"
    return None


@admin_router.post("/sources/new")
async def add_source(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    source = OpportunitySource()
    error = _read_source(await request.form(), request, source)
    if error:
        request.session["flash_error"] = error
    else:
        db.add(source)
        await db.commit()
        request.session["flash"] = t(request, "{name} added.", name=source.name)
    return RedirectResponse("/admin/opportunities/sources", status_code=303)


async def _source(db: AsyncSession, source_id: int) -> OpportunitySource:
    source = await db.get(OpportunitySource, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Source not found")
    return source


@admin_router.post("/sources/{source_id}")
async def change_source(request: Request, source_id: int, db: AsyncSession = Depends(get_db),
                        admin: User = Depends(require_admin)):
    source = await _source(db, source_id)
    error = _read_source(await request.form(), request, source)
    if error:
        await db.rollback()
        request.session["flash_error"] = error
    else:
        await db.commit()
        request.session["flash"] = t(request, "{name} saved.", name=source.name)
    return RedirectResponse("/admin/opportunities/sources", status_code=303)


@admin_router.post("/sources/{source_id}/check")
async def check_source(request: Request, source_id: int, db: AsyncSession = Depends(get_db),
                       admin: User = Depends(require_admin)):
    source = await _source(db, source_id)
    added = await opps.check_source(db, source)
    if source.last_error:
        request.session["flash_error"] = f"{source.name}: {error_text(request, source.last_error)}"
    else:
        request.session["flash"] = t(request, "{name}: {n} new, waiting for review.", name=source.name, n=added)
    return RedirectResponse("/admin/opportunities/sources", status_code=303)


async def remove_source(db: AsyncSession, source: OpportunitySource) -> None:
    """What it found stays (published ones on the page); only the source goes."""
    await db.execute(update(Opportunity).where(Opportunity.source_id == source.id).values(source_id=None))
    await db.delete(source)
    await db.commit()


@admin_router.post("/sources/{source_id}/delete")
async def delete_source(request: Request, source_id: int, db: AsyncSession = Depends(get_db),
                        admin: User = Depends(require_admin)):
    """What it found stays (published ones on the page); only the source goes."""
    source = await _source(db, source_id)
    name = source.name
    await remove_source(db, source)
    request.session["flash"] = t(request, "{name} deleted.", name=name)
    return RedirectResponse("/admin/opportunities/sources", status_code=303)


# ── Admins: who reviews, who gets the mailbox's forwards ──────────────────────

@admin_router.get("/people", response_class=HTMLResponse)
async def people_page(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    users = (await db.execute(select(User).order_by(User.name, User.username))).scalars().all()
    return templates.TemplateResponse("opportunities/people.html", {
        "request": request, "current_user": admin, "users": users,
        "admins": [u for u in users if u.is_admin],
        "reviewers": await opps.responsible(db), "forward_to": await inbox.forward_to(db),
        "mailbox": settings.SMTP_USER, "folder": settings.IMAP_FOLDER, **_flash(request),
    })


async def save_people_choice(db: AsyncSession, review: set[int] | None, forward: set[int] | None) -> None:
    """Who reviews opportunities and which admins get the mailbox's forwards, by user id (None: left as it is)."""
    for user in (await db.execute(select(User))).scalars():
        if review is not None:
            user.reviews_opportunities = user.id in review
        if forward is not None:
            user.forwards_mail = user.is_admin and user.id in forward
    await db.commit()


@admin_router.post("/people")
async def save_people(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    form = await request.form()
    await save_people_choice(db, review={int(i) for i in form.getlist("review") if str(i).isdigit()},
                             forward={int(i) for i in form.getlist("forward") if str(i).isdigit()})
    request.session["flash"] = t(request, "Saved.")
    return RedirectResponse("/admin/opportunities/people", status_code=303)

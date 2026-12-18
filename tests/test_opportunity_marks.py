"""Opportunities each person reads, stars and recommends (backend/opportunities.py): the New / Starred / All
views, "Mark these as read", the pinned recommendations and their e-mail, the sidebar count, the weekly
e-mail's "Featured for you", and the same through the API."""
import re
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from backend import opportunities
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import Opportunity, OpportunityRecommendation, User
from tests.loop import run
from tests.test_api import _api, _make_key


@pytest.fixture(autouse=True)
def _app(server):
    """The app is running, so its database is migrated."""


@pytest.fixture
def mails(monkeypatch):
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "x")
    sent = []

    async def send_email(to, subject, body, attach=None, reply_to=None):
        sent.append((to, subject, body))
    monkeypatch.setattr("backend.email_utils.send_email", send_email)
    return sent


def _published(title: str, **extra) -> Opportunity:
    async def make():
        async with AsyncSessionLocal() as db:
            o = Opportunity(title=title, status="published", published_at=datetime.now(), **extra)
            db.add(o)
            await db.commit()
            return o
    return run(make())


def _main_list(page: str) -> str:
    """The page without its pinned "Recommended to you" part."""
    marker = '<div class="space-y-3 mb-6">'
    return page.split(marker, 1)[1].split('<div class="space-y-3">', 1)[1] if marker in page else page


def test_new_starred_all_and_mark_these_as_read(world):
    reader = world.user("reader")
    me = world.client(reader)
    soon = (date.today() + timedelta(days=30))
    a = _published("RS school on thin films", deadline=soon)
    b = _published("RS fellowship in photonics")
    closed = _published("RS closed call", deadline=date.today() - timedelta(days=3))

    page = me.get("/opportunities/").text   # New is the default
    assert "RS school on thin films" in page and "RS fellowship in photonics" in page
    assert "RS closed call" not in page   # closed ones are never new
    ids = re.findall(r'name="ids" value="(\d+)"', page)
    assert str(a.id) in ids and str(b.id) in ids and str(closed.id) not in ids

    late = _published("RS published while reading")   # not on the page that was read
    r = me.post("/opportunities/read", data={"ids": ids, "back": "/opportunities/?show=new"})
    assert r.status_code == 303 and r.headers["location"] == "/opportunities/?show=new"
    page = me.get("/opportunities/").text
    assert "RS school on thin films" not in page and "RS published while reading" in page
    everything = me.get("/opportunities/?show=all").text
    assert "RS school on thin films" in everything and "RS closed call" in everything

    # One card's ✓, both ways
    me.post(f"/opportunities/{late.id}/read", data={"read": "1"})
    assert "RS published while reading" not in me.get("/opportunities/").text
    me.post(f"/opportunities/{late.id}/read", data={"read": "0"})
    assert "RS published while reading" in me.get("/opportunities/").text

    # Starred
    assert "RS fellowship in photonics" not in me.get("/opportunities/?show=starred").text
    r = me.post(f"/opportunities/{b.id}/star", data={"starred": "1", "back": "/opportunities/?show=all"})
    assert r.headers["location"] == f"/opportunities/?show=all#o{b.id}"
    assert "RS fellowship in photonics" in me.get("/opportunities/?show=starred").text
    me.post(f"/opportunities/{b.id}/star")   # no value: the other way round
    assert "RS fellowship in photonics" not in me.get("/opportunities/?show=starred").text

    # Somebody else's marks are their own
    other = world.client(world.user("other"))
    assert "RS school on thin films" in other.get("/opportunities/").text

    # Only published ones, and `back` stays on this page
    pending = run(_pending("RS pending one"))
    assert me.post(f"/opportunities/{pending.id}/star").status_code == 404
    r = me.post(f"/opportunities/{a.id}/star", data={"back": "https://evil.example/"})
    assert r.headers["location"] == f"/opportunities/#o{a.id}"


async def _pending(title):
    async with AsyncSessionLocal() as db:
        o = Opportunity(title=title, status="pending")
        db.add(o)
        await db.commit()
        return o


def _badge(client) -> int:
    page = client.get("/opportunities/?show=all").text
    m = re.search(r"title=\"(?:Opportunities you have not read yet|Oportunidades que ainda não leu)\">(\d+)<", page)
    return int(m.group(1)) if m else 0


def _unread(user) -> int:
    async def go():
        async with AsyncSessionLocal() as db:
            return await opportunities.badge_count(db, await db.get(User, user.id))
    return run(go())


def test_sidebar_counts_unread_open_ones_and_recommendations(world):
    reader, friend = world.user("counted"), world.user("friend")
    me = world.client(reader)
    _published("BC open one")
    _published("BC closed one", deadline=date.today() - timedelta(days=1))
    me.post("/opportunities/read", data={"ids": re.findall(r'name="ids" value="(\d+)"', me.get("/opportunities/").text)})
    assert _unread(reader) == 0 and _badge(me) == 0
    fresh = _published("BC fresh one")
    assert _unread(reader) == 1 and _badge(me) == 1
    # Recommended and unread: counted once; recommended and read: still counted until "Got it"
    world.client(friend).post(f"/opportunities/{fresh.id}/recommend", data={"users": str(reader.id)})
    assert _unread(reader) == 1
    me.post(f"/opportunities/{fresh.id}/read", data={"read": "1"})
    assert _unread(reader) == 1
    me.post(f"/opportunities/{fresh.id}/seen")
    assert _unread(reader) == 0


def test_recommend_to_people_and_a_team(world, mails):
    sender, ana, rui, noopp = world.user("sender"), world.user("ana"), world.user("rui"), world.user("noopp", access="lab")
    team = world.team("RecTeam", members=[sender, rui, noopp])
    o = _published("RC summer school", deadline=date.today() + timedelta(days=40), url="https://example.org/rc")
    me = world.client(sender)

    assert f'action="/opportunities/{o.id}/recommend"' in me.get("/opportunities/?show=all").text
    r = me.post(f"/opportunities/{o.id}/recommend", data={"back": "/opportunities/?show=all"})
    assert r.status_code == 303 and not mails   # nobody chosen

    r = me.post(f"/opportunities/{o.id}/recommend",
                data={"users": [str(ana.id)], "teams": [str(team.id)], "note": "Good for your thesis"})
    assert r.status_code == 303

    async def recs():
        async with AsyncSessionLocal() as db:
            return list((await db.execute(select(OpportunityRecommendation)
                                          .where(OpportunityRecommendation.opportunity_id == o.id))).scalars())
    got = run(recs())
    # Not to the sender, nor to someone without Opportunities
    assert sorted(x.to_user_id for x in got) == sorted([ana.id, rui.id])
    assert {x.to_user_id: x.team_id for x in got} == {ana.id: None, rui.id: team.id}
    assert sorted(to for to, _, _ in mails) == sorted([ana.email, rui.email])
    assert "Good for your thesis" in mails[0][2] and "RC summer school" in mails[0][1] and "Sender" in mails[0][2]

    # Again: nobody new (already waiting)
    mails.clear()
    me.post(f"/opportunities/{o.id}/recommend", data={"users": [str(ana.id)]})
    assert len(run(recs())) == 2 and not mails

    # Pinned for Ana in every view, with who and the note, until "Got it"
    her = world.client(ana)
    for show in ("new", "starred", "all"):
        page = her.get(f"/opportunities/?show={show}").text
        assert '<div class="space-y-3 mb-6">' in page and "Good for your thesis" in page and "RC summer school" in page
    assert "RC summer school" not in _main_list(her.get("/opportunities/?show=all").text)   # not twice
    assert "à equipa RecTeam" in world.client(rui).get("/opportunities/").text
    her.post(f"/opportunities/{o.id}/seen")
    page = her.get("/opportunities/").text
    assert "Good for your thesis" not in page and "RC summer school" not in page   # seen, and read
    assert "RC summer school" in her.get("/opportunities/?show=all").text
    # Once seen, it can be recommended to her again
    me.post(f"/opportunities/{o.id}/recommend", data={"users": [str(ana.id)]})
    assert len(run(recs())) == 3


def test_weekly_email_features_recommended_and_starred_soon(world, mails):
    async def quiet(readers_too=True):
        async with AsyncSessionLocal() as db:
            for o in (await db.execute(select(Opportunity).where(Opportunity.in_digest_at.is_(None)))).scalars():
                o.in_digest_at = datetime.now()
            for r in (await db.execute(select(OpportunityRecommendation))).scalars():
                r.in_digest_at = r.in_digest_at or datetime.now()
            for u in (await db.execute(select(User))).scalars() if readers_too else ():
                u.opportunity_digest = False
            await db.commit()
    run(quiet())
    today = date.today()
    reader, friend = world.user("digester"), world.user("pal")
    me = world.client(reader)
    me.post("/opportunities/digest", data={"on": "1"})
    me.post("/opportunities/digest/choice", data={"fields": "fusion"})   # only fusion…
    starred_soon = _published("FD starred closing soon", deadline=today + timedelta(days=5), fields="photonics")
    starred_later = _published("FD starred closing later", deadline=today + timedelta(days=90))
    for o in (starred_soon, starred_later):
        me.post(f"/opportunities/{o.id}/star", data={"starred": "1"})
    run(quiet(readers_too=False))   # both are old news now

    def digest():
        async def go():
            async with AsyncSessionLocal() as db:
                return await opportunities.send_digest(db, today)
        return run(go())

    # Starred ones alone don't make an e-mail
    assert digest() == 0 and not mails

    recommended = _published("FD recommended school", fields="photonics")   # …but recommended ones still come
    world.client(friend).post(f"/opportunities/{recommended.id}/recommend",
                              data={"users": str(reader.id), "note": "Look at this"})
    mails.clear()   # the recommendation's own e-mail
    me.post(f"/opportunities/{recommended.id}/read", data={"read": "1"})   # read: still in the weekly e-mail
    assert digest() == 1
    [(to, subject, body)] = mails
    featured = body.split("Featured for you:")[1].split("— CTN")[0]
    assert to == reader.email
    assert "FD recommended school" in featured and "Recommended by Pal: Look at this" in featured
    assert "FD starred closing soon" in featured and "FD starred closing later" not in body
    assert "Em destaque para si:" in body

    # Each recommendation is featured once
    mails.clear()
    assert digest() == 0 and not mails


def test_through_the_api(world, mails):
    user, friend = world.user("apiread"), world.user("apifriend")
    key = _make_key(user)
    api = _api(key)
    o = _published("API featured school", deadline=date.today() + timedelta(days=20))
    p = _published("API other school")

    new = api.get("/api/v1/opportunities", params={"status": "published", "show": "new"}).json()["opportunities"]
    assert {o.id, p.id} <= {x["id"] for x in new}
    assert all(x["read"] is False for x in new if x["id"] in (o.id, p.id))
    assert api.post("/api/v1/opportunities/read", data={"ids": f"{o.id}, {p.id}"}).json() == {"ok": True, "marked": 2}
    new = api.get("/api/v1/opportunities", params={"status": "published", "show": "new"}).json()["opportunities"]
    assert o.id not in {x["id"] for x in new}
    assert api.post(f"/api/v1/opportunities/{p.id}/read", data={"read": "false"}).json()["read"] is False
    assert api.post(f"/api/v1/opportunities/{o.id}/star", data={"starred": "true"}).json()["starred"] is True
    starred = api.get("/api/v1/opportunities", params={"status": "published", "show": "starred"}).json()["opportunities"]
    assert [x["id"] for x in starred] == [o.id] and starred[0]["starred"] is True

    r = api.post(f"/api/v1/opportunities/{o.id}/recommend", data={"users": str(friend.id), "note": "For you"})
    assert r.json()["recommended_to"] == [{"id": friend.id, "name": friend.display_name}]
    assert api.post(f"/api/v1/opportunities/{o.id}/recommend", data={}).status_code == 400
    theirs = _api(_make_key(friend)).get("/api/v1/opportunities",
                                          params={"status": "published", "show": "recommended"}).json()["opportunities"]
    assert [x["id"] for x in theirs] == [o.id] and theirs[0]["recommended_by"][0]["note"] == "For you"
    assert api.get("/api/v1/opportunities", params={"show": "nope"}).status_code == 400

    # Read-only keys can't mark
    ro = _api(_make_key(user, scopes={"opportunities": "read"}))
    assert ro.post(f"/api/v1/opportunities/{o.id}/star").status_code == 403

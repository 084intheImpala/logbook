"""Access areas (backend/access.py): accounts limited to the Calendar and/or Opportunities, asking for more
on the profile, deciding on Approvals, setting them on Users & teams and My team, and API keys following them.
(Pages in Portuguese, the default.)"""
from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import ActivityLog, AreaRequest, User
from tests.loop import run
from tests.test_api import _api, _make_key
from tests.test_calendar import _equipment


def _limited(world, name: str, access: str, initials: bool = False, **extra) -> User:
    """A user who may use only `access` (comma-separated areas), without initials unless asked."""
    user = world.user(name, **extra)

    async def go():
        async with AsyncSessionLocal() as db:
            u = await db.get(User, user.id)
            u.access = access
            if not initials:
                u.initials = None
            await db.commit()
            return u
    return run(go())


def _user(user_id: int) -> User:
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(User, user_id)
    return run(go())


def _requests_of(user: User) -> list[AreaRequest]:
    async def go():
        async with AsyncSessionLocal() as db:
            return list((await db.execute(select(AreaRequest).where(AreaRequest.user_id == user.id)
                                          .order_by(AreaRequest.id))).scalars())
    return run(go())


def _logged(target: str) -> list[ActivityLog]:
    async def go():
        async with AsyncSessionLocal() as db:
            return list((await db.execute(select(ActivityLog).where(
                ActivityLog.action == "access_changed", ActivityLog.target == target))).scalars())
    return run(go())


def _nav(html: str) -> str:
    return html[html.index("<nav"):html.index("<!-- User section -->")]


# ── What a limited account sees ──────────────────────────────────────────────

def test_everyone_keeps_every_area_by_default(world):
    user = world.user("acc-default")
    assert _user(user.id).areas == ["lab", "calendar", "opportunities"]
    nav = _nav(world.client(user).get("/samples/").text)
    for href in ('href="/samples/"', 'href="/calendar/"', 'href="/procedures/"', 'href="/opportunities/"'):
        assert href in nav


def test_a_calendar_only_account(world):
    user = _limited(world, "acc-cal", "calendar")
    c = world.client(user)
    # Logging in lands on the Calendar; no initials are asked for (no sample IDs)
    r = c.post("/login", data={"username": user.username, "password": "pw"})
    assert r.headers["location"] == "/calendar/"
    assert c.get("/").headers["location"] == "/calendar/"
    page = c.get("/calendar/")
    assert page.status_code == 200
    nav = _nav(page.text)
    assert 'href="/calendar/"' in nav and 'href="/approvals"' in nav
    for gone in ('href="/samples/"', 'href="/studies/"', 'href="/procedures/"', 'href="/opportunities/"'):
        assert gone not in nav
    # Every other page is Lab records, closed to them, with a way to ask
    for path in ("/samples/", "/studies/", "/substrates/", "/procedures/", "/files/1", "/attach", "/opportunities/"):
        r = c.get(path)
        assert r.status_code == 403, path
    assert 'href="/profile?ask=lab#access"' in c.get("/samples/").text
    assert c.get("/profile").status_code == 200 and c.get("/suggestions").status_code == 200
    # A `next` they can't open sends them home instead
    r = world.client(None).post("/login", data={"username": user.username, "password": "pw", "next": "/samples/"})
    assert r.headers["location"] == "/calendar/"


def test_a_calendar_only_booking_names_no_samples(world):
    user = _limited(world, "acc-calbook", "calendar")
    other = world.user("acc-calbook-owner")
    sample = world.sample(other, visibility="public")
    eq = _equipment("Acc-only-cal")
    c = world.client(user)
    assert 'name="samples"' not in c.get(f"/calendar/new?eq={eq}").text
    r = c.post("/calendar/new", data={"equipment_id": str(eq), "start": "2027-03-03T10:00",
                                      "end": "2027-03-03T11:00", "samples": sample.code})
    assert r.status_code == 303, r.text        # the samples typed in are ignored, not an error
    assert 'name="samples"' in world.client(other).get(f"/calendar/new?eq={eq}").text


def test_an_opportunities_only_account(world):
    user = _limited(world, "acc-opp", "opportunities")
    c = world.client(user)
    assert c.get("/").headers["location"] == "/opportunities/"
    assert c.get("/opportunities/").status_code == 200
    assert c.get("/calendar/").status_code == 403 and c.get("/samples/").status_code == 403
    nav = _nav(c.get("/opportunities/").text)
    assert 'href="/opportunities/"' in nav and 'href="/calendar/"' not in nav


def test_lab_records_need_initials_the_others_dont(world):
    lab = _limited(world, "acc-ini-lab", "lab,calendar")
    assert world.client(lab).get("/calendar/").headers["location"] == "/profile"   # first pick initials
    cal = _limited(world, "acc-ini-cal", "calendar")
    c = world.client(cal)
    r = c.post("/profile", data={"name": "Rita Calendário", "initials": "", "email": "rita@example.org"})
    assert r.status_code == 303
    assert _user(cal.id).name == "Rita Calendário" and _user(cal.id).initials is None


# ── The profile page ─────────────────────────────────────────────────────────

def test_the_profile_shows_team_access_and_settings(world):
    me, mate, coord = world.user("acc-prof"), world.user("acc-prof-mate"), world.user("acc-prof-coord")
    team = world.team("accprofteam", members=[me, mate], coordinators=[coord])
    page = world.client(me).get("/profile").text
    assert team.name in page and "Mate" in page and "Coord" in page            # names (display) in the team card
    assert 'href="/profile/api-keys"' in page and 'href="/change-password"' in page
    assert "Pode usar todas as partes do logbook." in page                       # every area
    assert 'action="/profile/access-request"' not in page                         # nothing to ask for
    assert 'href="/team"' in world.client(coord).get("/profile").text             # coordinators: a link to My team
    alone = world.client(world.user("acc-prof-alone")).get("/profile").text
    assert "Ainda não está numa equipa." in alone


def test_people_change_their_own_email(world):
    me, other = world.user("acc-mail"), world.user("acc-mail-other")
    c = world.client(me)
    r = c.post("/profile", data={"name": "Acc-Mail", "initials": me.initials, "email": " New@Example.org "})
    assert r.status_code == 303 and _user(me.id).email == "new@example.org"
    form = {"name": "Acc-Mail", "initials": me.initials}
    assert c.post("/profile", data=form | {"email": other.email}).status_code == 400   # someone else's
    assert c.post("/profile", data=form | {"email": "not-an-address"}).status_code == 400
    assert c.post("/profile", data=form | {"email": ""}).status_code == 303
    assert _user(me.id).email is None
    admin = world.user("acc-mail-admin", admin=True)
    assert world.client(admin).post("/profile", data={"name": "A", "initials": admin.initials,
                                                      "email": ""}).status_code == 400   # admins need one


def test_the_weekly_email_is_chosen_on_the_profile_too(world):
    me = world.user("acc-digest")
    c = world.client(me)
    r = c.post("/opportunities/digest", data={"on": "1", "back": "/profile"})
    assert r.headers["location"] == "/profile#settings" and _user(me.id).opportunity_digest
    assert c.post("/opportunities/digest", data={"on": "0", "back": "https://evil.example"}).headers["location"] == "/opportunities/"


# ── Asking for more and deciding ─────────────────────────────────────────────

def test_asking_for_more_goes_to_admins_and_the_team_coordinators(world):
    me = _limited(world, "acc-ask", "calendar")
    coord, other_coord = world.user("acc-ask-coord"), world.user("acc-ask-othercoord")
    world.team("accaskteam", members=[me], coordinators=[coord])
    world.team("accaskother", coordinators=[other_coord])
    admin = world.user("acc-ask-admin", admin=True)
    c = world.client(me)
    assert 'action="/profile/access-request"' in c.get("/profile?ask=lab").text
    assert c.post("/profile/access-request", data={"areas": ["calendar"]}).status_code == 303   # has it already
    assert _requests_of(me) == []
    c.post("/profile/access-request", data={"areas": ["lab"], "message": "Para as minhas amostras"})
    c.post("/profile/access-request", data={"areas": ["lab", "opportunities"], "message": "E as bolsas"})
    reqs = _requests_of(me)
    assert len(reqs) == 1 and reqs[0].area_list == ["lab", "opportunities"]   # one pending, updated
    for decider in (coord, admin):
        page = world.client(decider).get("/approvals").text
        assert f'action="/approvals/access/{reqs[0].id}"' in page and "E as bolsas" in page
    assert f'action="/approvals/access/{reqs[0].id}"' not in world.client(other_coord).get("/approvals").text
    # Nobody else can decide it, not even the person who asked
    assert c.post(f"/approvals/access/{reqs[0].id}", data={"decision": "approve"}).status_code == 403
    assert world.client(other_coord).post(f"/approvals/access/{reqs[0].id}", data={"decision": "approve"}).status_code == 403
    r = world.client(coord).post(f"/approvals/access/{reqs[0].id}", data={"decision": "approve", "note": "Bem-vinda"})
    assert r.status_code == 303
    assert _user(me.id).areas == ["lab", "calendar", "opportunities"]
    assert _requests_of(me)[0].status == "approved" and _requests_of(me)[0].note == "Bem-vinda"
    assert _logged(me.username)
    assert c.get("/samples/").headers["location"] == "/profile"        # now they pick initials first
    c.post("/profile", data={"name": "Acc-Ask", "initials": "ACKQ"})
    assert "Bem-vinda" in c.get("/profile").text


def test_declining_and_withdrawing(world):
    me = _limited(world, "acc-deny", "opportunities")
    admin = world.user("acc-deny-admin", admin=True)
    c = world.client(me)
    c.post("/profile/access-request", data={"areas": ["calendar"]})
    req = _requests_of(me)[0]
    world.client(admin).post(f"/approvals/access/{req.id}", data={"decision": "deny", "note": "Ainda não"})
    assert _user(me.id).areas == ["opportunities"] and _requests_of(me)[0].status == "denied"
    c.post("/profile/access-request", data={"areas": ["calendar"]})
    second = _requests_of(me)[1]
    assert c.post(f"/profile/access-request/{second.id}/withdraw").status_code == 303
    assert _requests_of(me)[1].status == "withdrawn"
    assert f'action="/approvals/access/{second.id}"' not in world.client(admin).get("/approvals").text


def test_a_pending_request_counts_in_the_approvals_badge(world):
    me = _limited(world, "acc-badge", "calendar")
    coord = world.user("acc-badge-coord")
    world.team("accbadgeteam", members=[me], coordinators=[coord])

    def badge() -> str:
        page = world.client(coord).get("/profile").text
        item = page[page.index('href="/approvals"'):]
        return item[:item.index("</a>")]
    assert "</span>" not in badge()
    world.client(me).post("/profile/access-request", data={"areas": ["lab"]})
    assert ">1</span>" in badge()


# ── Setting areas ────────────────────────────────────────────────────────────

def test_admins_set_anyones_areas_and_make_limited_accounts(world):
    admin = world.user("acc-set-admin", admin=True)
    target = world.user("acc-set-target")
    c = world.client(admin)
    assert c.post(f"/admin/users/{target.id}/access", data={"areas": ["calendar"]}).status_code == 303
    assert _user(target.id).areas == ["calendar"] and _logged(target.username)
    assert f'action="/admin/users/{target.id}/access"' in c.get("/admin/").text
    c.post("/admin/users/new", data={"username": "acc-new-cal", "email": "acc-new-cal@example.org",
                                     "areas_shown": "1", "areas": ["calendar"]})
    c.post("/admin/users/new", data={"username": "acc-new-all", "email": "acc-new-all@example.org"})

    async def find(name):
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(User).where(User.username == name))).scalar_one()
    assert run(find("acc-new-cal")).areas == ["calendar"]
    assert run(find("acc-new-all")).areas == ["lab", "calendar", "opportunities"]


def test_coordinators_set_their_members_areas_not_an_admins_nor_their_own(world):
    coord, member = world.user("acc-co"), world.user("acc-co-member")
    admin_member = world.user("acc-co-admin", admin=True)
    team = world.team("acccoteam", members=[member, admin_member], coordinators=[coord])
    c = world.client(coord)
    assert c.post(f"/team/{team.id}/members/{member.id}/access", data={"areas": ["opportunities"]}).status_code == 303
    assert _user(member.id).areas == ["opportunities"]
    assert c.post(f"/team/{team.id}/members/{coord.id}/access", data={"areas": ["calendar"]}).status_code == 403
    assert c.post(f"/team/{team.id}/members/{admin_member.id}/access", data={"areas": []}).status_code == 403
    page = c.get("/team").text
    assert f'action="/team/{team.id}/members/{member.id}/access"' in page
    assert f'action="/team/{team.id}/members/{coord.id}/access"' not in page


# ── API keys follow the areas ────────────────────────────────────────────────

def test_api_keys_only_work_for_the_owners_areas(world):
    user = world.user("acc-api")
    key = _make_key(user)
    assert _api(key).get("/api/v1/samples").status_code == 200
    admin = world.user("acc-api-admin", admin=True)
    world.client(admin).post(f"/admin/users/{user.id}/access", data={"areas": ["calendar"]})
    r = _api(key).get("/api/v1/samples")
    assert r.status_code == 403 and "profile" in r.json()["detail"]
    assert _api(key).get("/api/v1/me").json()["areas"] == ["calendar"]
    page = world.client(user).get("/profile/api-keys").text
    assert 'name="scope_calendar"' in page and 'name="scope_samples"' not in page


def test_the_api_sets_areas_and_decides_requests(world):
    admin = world.user("acc-apiadm", admin=True)
    key = _make_key(admin)
    target = world.user("acc-apitarget")
    r = _api(key).post(f"/api/v1/users/{target.username}/access", data={"areas": "calendar,opportunities"})
    assert r.status_code == 200 and r.json()["areas"] == ["calendar", "opportunities"]
    assert _api(key).post(f"/api/v1/users/{target.username}/access", data={"areas": "nope"}).status_code == 400
    world.client(target).post("/profile/access-request", data={"areas": ["lab"]})
    inbox = _api(key).get("/api/v1/approvals").json()["area_requests"]
    req = next(r for r in inbox if r["user"]["username"] == target.username)
    assert req["areas"] == ["lab"]
    r = _api(key).post(f"/api/v1/approvals/access/{req['id']}/approve", data={"note": "ok"})
    assert r.status_code == 200 and r.json()["areas"] == ["lab", "calendar", "opportunities"]
    r = _api(key).post("/api/v1/users", data={"username": "acc-api-new", "email": "acc-api-new@example.org",
                                              "areas": "opportunities"})
    assert r.status_code == 200 and r.json()["user"]["areas"] == ["opportunities"]

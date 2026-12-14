"""The admin API's people, teams, types, opportunity and export routes (backend/routers/api_people.py)."""
import pytest
from sqlalchemy import select

from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import ActivityLog, Opportunity, OpportunitySource, ProcessStepType, Sample, Team, User
from backend import opportunities_fetch
from tests.loop import run
from tests.test_api import _api, _log, _make_key

VIA = "API key “people”"


@pytest.fixture(scope="module")
def admin(world):
    return world.user("peopleadmin", admin=True)


@pytest.fixture(scope="module")
def api(admin):
    return _api(_make_key(admin, name="people"))


def _get(model, id_):
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(model, id_)
    return run(go())


def _add(obj):
    async def go():
        async with AsyncSessionLocal() as db:
            db.add(obj)
            await db.commit()
            return obj
    return run(go())


def _last(action: str) -> ActivityLog:
    return _log(action)[-1]


# ── Accounts ─────────────────────────────────────────────────────────────────

def test_create_an_account_with_a_temporary_password(api, world):
    team = world.team("api-join")
    r = api.post("/api/v1/users", data={"username": "api-new1", "email": "Api-New1@example.org", "name": "New One",
                                        "team": team.name})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["temporary_password"] and body["email_sent"] is False
    assert body["user"]["email"] == "api-new1@example.org"
    assert body["user"]["teams"] == [{"id": team.id, "name": team.name, "coordinator": False}]
    entry = _last("user_created")
    assert entry.target == "api-new1" and entry.detail == f"team: {team.name} · {VIA}"

    assert api.post("/api/v1/users", data={"username": "api-new1", "email": "x1@example.org"}).status_code == 409
    assert api.post("/api/v1/users", data={"username": "api-new2", "email": "nope"}).status_code == 400
    assert api.post("/api/v1/users", data={"username": "api-new3", "team": "no such team"}).status_code == 404


def test_an_account_for_someone_who_left(api):
    r = api.post("/api/v1/users", data={"username": "api-left"})
    assert r.status_code == 400 and "name and initials" in r.json()["detail"]
    r = api.post("/api/v1/users", data={"username": "api-left", "name": "Gone Person", "initials": "zqx"})
    assert r.status_code == 200, r.text
    assert r.json()["temporary_password"] is None and r.json()["user"]["initials"] == "ZQX"
    assert _last("user_created").detail == f"no email, no login · {VIA}"
    r = api.post("/api/v1/users", data={"username": "api-left2", "name": "Other", "initials": "ZQX"})
    assert r.status_code == 409


def test_create_with_mail_configured_sends_it(api, monkeypatch):
    from backend import accounts
    sent = []

    async def welcome(email, username, password, link):
        sent.append(email)
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "x")
    monkeypatch.setattr(accounts, "send_welcome_email", welcome)
    r = api.post("/api/v1/users", data={"username": "api-mailed", "email": "api-mailed@example.org"})
    assert r.status_code == 200 and r.json()["email_sent"] is True and r.json()["temporary_password"] is None
    assert sent == ["api-mailed@example.org"]


def test_edit_a_profile(api, world):
    u, other = world.user("api-prof"), world.user("api-prof-other")
    r = api.post(f"/api/v1/users/{u.username}/profile", data={"name": "Renamed", "email": "renamed@example.org"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Renamed" and r.json()["email"] == "renamed@example.org"
    assert r.json()["initials"] == u.initials
    entry = _last("user_changed")
    assert entry.target == u.username and "name: Api-Prof → Renamed" in entry.detail and entry.detail.endswith(VIA)
    assert api.post(f"/api/v1/users/{u.id}/profile", data={"email": other.email}).status_code == 409
    assert api.post(f"/api/v1/users/{u.id}/profile", data={"initials": other.initials}).status_code == 409
    assert api.post(f"/api/v1/users/{u.id}/profile", data={"initials": "1"}).status_code == 400
    assert api.post(f"/api/v1/users/{u.id}/profile", data={"email": "bad"}).status_code == 400
    assert api.post("/api/v1/users/nobody-here/profile", data={"name": "x"}).status_code == 404
    assert _get(User, u.id).name == "Renamed"


def test_admin_rights(api, admin, world):
    u = world.user("api-adm")
    r = api.post(f"/api/v1/users/{u.id}/admin", data={"admin": "true"})
    assert r.status_code == 200 and r.json()["is_admin"] is True
    assert _last("admin_set").detail == f"granted · {VIA}"
    assert api.post(f"/api/v1/users/{u.id}/admin", data={"admin": "false"}).json()["is_admin"] is False
    assert _last("admin_set").detail == f"removed · {VIA}"
    assert api.post(f"/api/v1/users/{admin.id}/admin", data={"admin": "false"}).status_code == 400
    assert api.post(f"/api/v1/users/{u.id}/admin", data={"admin": "maybe"}).status_code == 400


def test_reset_a_password(api, world):
    u = world.user("api-reset")
    r = api.post(f"/api/v1/users/{u.username}/reset-password")
    assert r.status_code == 200 and r.json()["temporary_password"]
    assert _get(User, u.id).must_change_password is True
    entry = _last("password_reset")
    assert entry.target == u.username and entry.detail == VIA


def test_delete_an_account_leaves_its_samples(api, admin, world):
    u = world.user("api-del")
    s = world.sample(u)
    assert api.post(f"/api/v1/users/{u.id}/delete").status_code == 400
    r = api.post(f"/api/v1/users/{u.id}/delete", data={"confirm": u.username})
    assert r.status_code == 200 and r.json()["samples_left_without_owner"] == 1
    assert _get(User, u.id) is None
    assert _get(Sample, s.id).owner_id is None
    entry = _last("user_deleted")
    assert entry.target == u.username and entry.detail == VIA
    assert api.post(f"/api/v1/users/{admin.id}/delete", data={"confirm": admin.username}).status_code == 400


def test_message_to_a_team_or_one_person(api, world, monkeypatch):
    from backend.routers import admin as admin_routes
    sent = []

    async def fake(to, subject, body):
        sent.append(to)
    data = {"subject": "Hello", "body": "Text"}
    assert api.post("/api/v1/messages", data={"to": "all"} | data).status_code == 400   # no mail set up
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "x")
    monkeypatch.setattr(admin_routes, "send_admin_message", fake)
    a, b, outsider = world.user("api-msg-a"), world.user("api-msg-b"), world.user("api-msg-out")
    team = world.team("api-msg", members=[a, b])
    r = api.post("/api/v1/messages", data={"to": f"team:{team.name}"} | data)
    assert r.status_code == 200 and r.json()["sent"] == 2
    assert sorted(sent) == sorted([a.email, b.email]) and outsider.email not in sent
    sent.clear()
    assert api.post("/api/v1/messages", data={"to": outsider.username} | data).json()["sent"] == 1
    assert sent == [outsider.email]
    assert api.post("/api/v1/messages", data={"to": "all", "subject": "", "body": "x"}).status_code == 400
    assert api.post("/api/v1/messages", data={"to": "nobody-at-all"} | data).status_code == 404


# ── Teams ────────────────────────────────────────────────────────────────────

def test_teams_and_their_members(api, world):
    a = world.user("api-tm")
    r = api.post("/api/v1/teams", data={"name": "API Team X"})
    assert r.status_code == 200 and r.json()["name"] == "API Team X"
    team_id = r.json()["id"]
    assert _last("team_created").detail == VIA
    assert api.post("/api/v1/teams", data={"name": "API Team X"}).status_code == 409
    assert api.post("/api/v1/teams", data={"name": " "}).status_code == 400

    r = api.post(f"/api/v1/teams/{team_id}/rename", data={"name": "API Team Y"})
    assert r.status_code == 200 and r.json()["name"] == "API Team Y"
    assert _last("team_renamed").detail == f"API Team X → API Team Y · {VIA}"

    r = api.post("/api/v1/teams/API Team Y/members", data={"user": a.username, "coordinator": "true"})
    assert r.json()["members"] == [{"id": a.id, "username": a.username, "name": a.name, "coordinator": True}]
    assert _last("member_added").detail == f"API Team Y (coordinator) · {VIA}"
    # Sent again without `coordinator`: nothing changes
    assert api.post(f"/api/v1/teams/{team_id}/members", data={"user": a.id}).json()["members"][0]["coordinator"]

    r = api.post(f"/api/v1/teams/{team_id}/members/{a.username}/coordinator", data={"coordinator": "false"})
    assert r.json()["members"][0]["coordinator"] is False
    assert _last("coordinator_unset").detail == f"API Team Y · {VIA}"

    stranger = world.user("api-tm-out")
    assert api.post(f"/api/v1/teams/{team_id}/members/{stranger.id}/delete").status_code == 404
    r = api.post(f"/api/v1/teams/{team_id}/members/{a.id}/delete")
    assert r.status_code == 200 and r.json()["members"] == []
    assert _last("member_removed").target == a.username

    assert api.post(f"/api/v1/teams/{team_id}/delete").json() == {"ok": True, "deleted": "API Team Y"}
    assert _get(Team, team_id) is None and _last("team_deleted").target == "API Team Y"
    assert api.post(f"/api/v1/teams/{team_id}/delete").status_code == 404


# ── Types ────────────────────────────────────────────────────────────────────

def test_types(api, world):
    listed = api.get("/api/v1/types").json()
    assert listed["step_types"] and listed["analysis_types"]
    assert all("parameter_schema" in t and "used_by" in t for t in listed["step_types"])

    schema = '[{"key": "power", "label": "Power", "type": "number", "unit": "W"}]'
    r = api.post("/api/v1/types/step", data={"name": "API Etch", "parameter_schema": schema,
                                             "default_location": "Clean room"})
    assert r.status_code == 200, r.text
    made = r.json()
    assert [f["key"] for f in made["parameter_schema"]][-1] == "power" and made["default_location"] == "Clean room"
    assert api.post("/api/v1/types/step", data={"name": "api etch"}).status_code == 409
    assert api.post("/api/v1/types/step", data={"name": "Bad", "parameter_schema": "[{"}).status_code == 400
    r = api.post("/api/v1/types/step", data={"name": "Bad", "parameter_schema": '[{"label": "x"}]'})
    assert r.status_code == 400 and "key" in r.json()["detail"]
    assert api.post("/api/v1/types/other", data={"name": "X"}).status_code == 404

    r = api.post(f"/api/v1/types/step/{made['id']}", data={"description": "Dry etch"})
    assert r.json()["description"] == "Dry etch" and r.json()["parameter_schema"] == made["parameter_schema"]
    r = api.post(f"/api/v1/types/step/{made['id']}", data={"name": "API Dry Etch", "parameter_schema": "[]"})
    assert r.json()["name"] == "API Dry Etch" and r.json()["parameter_schema"] == []
    assert _last("type_renamed").detail == f"API Etch → API Dry Etch · {VIA}"
    assert api.post(f"/api/v1/types/step/{made['id']}", data={"parameter_schema": "{}"}).status_code == 400
    assert api.post("/api/v1/types/step/999999", data={"name": "x"}).status_code == 404

    used = _add(ProcessStepType(name="API Used Type", parameter_schema=[]))

    async def use():
        from backend.models import ProcessStep
        async with AsyncSessionLocal() as db:
            s = Sample(code="API-USED-1", visibility="personal")
            db.add(s)
            await db.flush()
            db.add(ProcessStep(sample_id=s.id, step_type_id=used.id, position=1))
            await db.commit()
    run(use())
    r = api.post(f"/api/v1/types/step/{used.id}/delete")
    assert r.status_code == 409 and "used by 1 entry" in r.json()["detail"]
    r = api.post(f"/api/v1/types/step/{made['id']}/delete")
    assert r.json() == {"ok": True, "deleted": "API Dry Etch"}
    assert _get(ProcessStepType, made["id"]) is None
    assert _last("type_deleted").target == "API Dry Etch"


# ── Opportunities ────────────────────────────────────────────────────────────

def test_delete_and_restore_opportunities(api):
    source = _add(OpportunitySource(name="API del src", kind="feed", url="https://example.org/del", active=True))
    by_hand = _add(Opportunity(title="API hand-made", status="published"))
    found = _add(Opportunity(title="API found", status="pending", source_id=source.id))
    r = api.post(f"/api/v1/opportunities/{by_hand.id}/delete")
    assert r.json()["deleted"] is True and _get(Opportunity, by_hand.id) is None
    assert _last("opportunity_deleted").detail == VIA
    r = api.post(f"/api/v1/opportunities/{found.id}/delete")
    assert r.json()["deleted"] is False and _get(Opportunity, found.id).status == "dismissed"
    assert _last("opportunity_deleted").detail == f"kept as dismissed · {VIA}"
    r = api.post(f"/api/v1/opportunities/{found.id}/restore")
    assert r.status_code == 200 and r.json()["status"] == "pending"
    assert api.post("/api/v1/opportunities/999999/restore").status_code == 404


RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
<item><title>API people's summer school</title><link>https://example.org/api-school</link>
<description>A school.</description><pubDate>Mon, 01 Dec 2026 10:00:00 GMT</pubDate></item>
</channel></rss>"""


def test_opportunity_sources(api, monkeypatch):
    pages = {"https://example.org/api-feed": RSS}

    def get(url, data=None, headers=None):
        if url not in pages:
            raise OSError("no such page")
        return pages[url]
    monkeypatch.setattr(opportunities_fetch, "_get", get)

    r = api.post("/api/v1/opportunity-sources", data={"name": "API feed", "url": "https://example.org/api-feed",
                                                      "kind": "feed", "keywords": "school, , access"})
    assert r.status_code == 200, r.text
    source = r.json()
    assert source["keywords"] == ["school", "access"] and source["active"] is True
    assert api.post("/api/v1/opportunity-sources", data={"name": "x", "url": "https://x.org",
                                                         "kind": "nope"}).status_code == 400
    assert api.post("/api/v1/opportunity-sources", data={"name": "x", "url": "ftp://x.org",
                                                         "kind": "feed"}).status_code == 400

    r = api.post(f"/api/v1/opportunity-sources/{source['id']}/check")
    assert r.status_code == 200 and r.json()["added"] == 1 and r.json()["error"] is None
    assert api.post("/api/v1/opportunity-sources/all/check").json()["added"] == 0   # nothing twice

    r = api.post(f"/api/v1/opportunity-sources/{source['id']}/edit", data={"keywords": "fib", "active": "false"})
    assert r.json()["keywords"] == ["fib"] and r.json()["active"] is False and r.json()["kind"] == "feed"
    assert _last("opportunity_source_off").detail == VIA
    assert api.post(f"/api/v1/opportunity-sources/{source['id']}/edit", data={"name": ""}).status_code == 400

    r = api.post(f"/api/v1/opportunity-sources/{source['id']}/delete")
    assert r.json() == {"ok": True, "deleted": "API feed"}
    assert _get(OpportunitySource, source["id"]) is None
    assert _last("opportunity_source_deleted").target == "API feed"

    async def left():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Opportunity).where(Opportunity.title == "API people's summer school"))).scalar_one()
    assert run(left()).source_id is None   # what it found stays
    assert api.post(f"/api/v1/opportunity-sources/{source['id']}/check").status_code == 404


def test_reviewers_and_mail_forwarding(api, admin, world):
    reviewer = world.user("api-rev")
    r = api.post("/api/v1/opportunity-people", data={"reviewers": reviewer.username, "forward_mail": str(admin.id)})
    assert r.status_code == 200, r.text
    assert [p["id"] for p in r.json()["reviewers"]] == [reviewer.id]
    assert [p["id"] for p in r.json()["forward_mail"]] == [admin.id] and r.json()["forward_to"] == [admin.email]
    assert _get(User, reviewer.id).reviews_opportunities is True
    assert _last("opportunity_people").detail == f"reviewers: {reviewer.username}; forward mail: {admin.username} · {VIA}"
    assert api.post("/api/v1/opportunity-people", data={"forward_mail": reviewer.username}).status_code == 400
    # Only what is sent changes
    r = api.post("/api/v1/opportunity-people", data={"reviewers": ""})
    assert r.json()["reviewers"] == [] and [p["id"] for p in r.json()["forward_mail"]] == [admin.id]
    assert api.get("/api/v1/opportunity-people").json()["forward_mail"][0]["id"] == admin.id
    api.post("/api/v1/opportunity-people", data={"forward_mail": ""})


# ── Exports ──────────────────────────────────────────────────────────────────

def test_csv_exports(api, world):
    owner = world.user("api-csv")
    s = world.sample(owner, label="api-csv-needle", tags=["apicsvtag"])
    other = world.sample(owner)
    r = api.get("/api/v1/export/full.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert s.code in r.text and other.code in r.text
    r = api.get("/api/v1/export/search.csv", params={"tag": "apicsvtag"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert s.code in r.text and other.code not in r.text
    assert _api(None).get("/api/v1/export/full.csv").status_code == 401

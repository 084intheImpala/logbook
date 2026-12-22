"""The API's routes for what only the pages did: own profile, a coordinator's team, asking for access to a sample,
the weekly e-mail, a bulk piece that can't be placed, what a place holds, the last known rate, similar
opportunities, updating one sample from a file."""
import json

from sqlalchemy import select

from backend.api_keys import TOPICS
from backend.database import AsyncSessionLocal
from backend.models import (AccessRequest, BulkSet, Opportunity, Sample, SampleShare, StoragePlace, TeamMember, User)
from tests.loop import run
from tests.test_api import _api, _log, _make_key
from tests.test_bulk_find import get, make
from tests.test_deposition_rate import _deposit


def _add(thing):
    async def go():
        async with AsyncSessionLocal() as db:
            db.add(thing)
            await db.commit()
            return thing
    return run(go())


def _members(team) -> dict[int, bool]:
    async def go():
        async with AsyncSessionLocal() as db:
            return {m.user_id: m.is_coordinator for m in
                    (await db.execute(select(TeamMember).where(TeamMember.team_id == team.id))).scalars()}
    return run(go())


def test_the_guide_as_it_is_now(world):
    user = world.user("mineguide")
    r = _api(_make_key(user, scopes={"samples": "read"}, can_delete=False)).get("/api/v1/guide")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    assert r.text == world.client(user).get("/profile/api-keys/AGENTS-API.md").text and "`GET /api/v1/guide`" in r.text
    assert "/my-teams" not in r.text and "/api/v1/activity" not in r.text   # a coordinator's, an admin's
    assert _api(None).get("/api/v1/guide").status_code == 401


# ── Profile ──────────────────────────────────────────────────────────────────

def test_own_profile(world):
    user = world.user("mineprof")
    c = _api(_make_key(user, name="prof"))
    assert c.get("/api/v1/profile").json()["email"] == user.email
    r = c.post("/api/v1/profile", data={"name": "New Name", "initials": "qzx", "email": "thief@example.org"})
    assert r.status_code == 200 and r.json()["name"] == "New Name" and r.json()["initials"] == "QZX"
    assert get(User, user.id).email == user.email   # never through a key: a forgotten password goes there
    assert any("prof" in e.detail for e in _log("user_changed") if e.target == user.username)
    assert c.post("/api/v1/profile", data={"initials": "Q"}).status_code == 400
    world.sample(user)
    assert c.post("/api/v1/profile", data={"initials": "QZY"}).status_code == 409   # its IDs start with them
    assert c.post("/api/v1/profile", data={"name": "Other"}).json()["initials"] == "QZX"
    other = _api(_make_key(user, scopes={"samples": "write", "profile": "read"}))
    assert other.post("/api/v1/profile", data={"name": "X"}).status_code == 403


def test_asking_for_more_of_the_logbook(world):
    user = world.user("mineask", access="calendar")
    c = _api(_make_key(user))
    assert c.post("/api/v1/profile/access-request", data={"areas": "calendar"}).status_code == 409
    assert c.post("/api/v1/profile/access-request", data={"areas": "nope"}).status_code == 400
    req = c.post("/api/v1/profile/access-request", data={"areas": "lab", "message": "Please"}).json()
    assert req["areas"] == ["lab"] and req["status"] == "pending"
    assert c.get("/api/v1/profile").json()["access_requests"][0]["id"] == req["id"]
    assert _api(_make_key(world.user("mineaskother"))).post(
        f"/api/v1/profile/access-request/{req['id']}/withdraw").status_code == 403
    assert c.post(f"/api/v1/profile/access-request/{req['id']}/withdraw").status_code == 200
    assert get(User, user.id).access == "calendar"


# ── A coordinator's team ─────────────────────────────────────────────────────

def test_a_coordinator_manages_their_team(world):
    coord, mate, loner = world.user("minecoord"), world.user("minemate"), world.user("mineloner")
    team = world.team("mineteam", members=[mate], coordinators=[coord])
    c = _api(_make_key(coord, name="team key"))
    seen = c.get("/api/v1/my-teams").json()
    assert [t["name"] for t in seen["teams"]] == [team.name]
    assert loner.id in {u["id"] for u in seen["without_team"]}
    base = f"/api/v1/my-teams/{team.id}"
    assert c.post(f"{base}/members", data={"user": loner.username}).status_code == 200
    assert _members(team)[loner.id] is False
    assert c.post(f"{base}/members", data={"user": loner.username}).status_code == 409
    assert any("team key" in e.detail for e in _log("member_added") if e.target == loner.username)
    assert c.post(f"{base}/members/{mate.id}/access", data={"areas": "calendar"}).json()["areas"] == ["calendar"]
    assert c.post(f"{base}/members/{coord.id}/access", data={"areas": "calendar"}).status_code == 403   # their own
    made = c.post(f"{base}/users", data={"username": f"{coord.username}-new", "email": f"new-{coord.email}"}).json()
    assert made["temporary_password"] and _members(team)[made["user"]["id"]] is False
    assert c.post(f"{base}/users", data={"username": coord.username}).status_code == 409
    reset = c.post(f"{base}/members/{mate.id}/reset-password").json()
    assert world.server.post("/login", data={"username": mate.username, "password": reset["temporary_password"]}).status_code == 303
    assert c.post(f"{base}/members/{loner.id}/delete").status_code == 200 and loner.id not in _members(team)


def test_what_a_coordinators_key_cannot_do(world):
    coord, second, mate = world.user("minec1"), world.user("minec2"), world.user("minem1")
    boss = world.user("mineboss", admin=True)
    team = world.team("mineno", members=[mate, boss], coordinators=[coord, second])
    foreign = world.team("mineforeign", coordinators=[world.user("minec3")])
    key = _make_key(coord)
    c, base = _api(key), f"/api/v1/my-teams/{team.id}"
    for person in (second, boss, coord):   # their own: a key must not become a login
        assert c.post(f"{base}/members/{person.id}/reset-password").status_code == 403
    assert c.post(f"{base}/members/{second.id}/delete").status_code == 403
    assert c.post(f"{base}/members/{boss.id}/access", data={"areas": ""}).status_code == 403
    assert c.post(f"/api/v1/my-teams/{foreign.id}/members", data={"user": mate.username}).status_code == 403
    assert c.post(f"/api/v1/my-teams/{foreign.id}/users", data={"username": "x"}).status_code == 403
    # Members can't, nor can a key made before the topic existed, nor one that can't delete
    assert _api(_make_key(mate)).get("/api/v1/my-teams").status_code == 403
    old = _api(_make_key(coord, scopes={t: "write" for t in TOPICS if t != "team"}))
    assert old.post(f"{base}/members/{mate.id}/reset-password").status_code == 403
    assert _api(_make_key(coord, can_delete=False)).post(f"{base}/members/{mate.id}/delete").status_code == 403
    assert 'name="scope_team"' in world.client(coord).get("/profile/api-keys").text
    assert 'name="scope_team"' not in world.client(mate).get("/profile/api-keys").text

    async def step_down():
        async with AsyncSessionLocal() as db:
            m = (await db.execute(select(TeamMember).where(TeamMember.user_id == coord.id))).scalar_one()
            m.is_coordinator = False
            await db.commit()
    run(step_down())
    assert c.get("/api/v1/my-teams").status_code == 403


# ── Samples ──────────────────────────────────────────────────────────────────

def test_asking_the_owner_for_access(world):
    owner, asker = world.user("mineowner"), world.user("mineasker")
    sample = world.sample(owner)
    c = _api(_make_key(asker))
    url = f"/api/v1/samples/{sample.id}/request-access"
    r = c.post(url, data={"level": "view", "message": "For a paper"})
    assert r.status_code == 200 and r.json()["asked"]["id"] == owner.id
    assert c.post(url, data={"message": "For the paper, please"}).json()["id"] == r.json()["id"]   # one request
    assert get(AccessRequest, r.json()["id"]).message == "For the paper, please"
    assert c.get(f"/api/v1/samples/{sample.id}").status_code == 403   # asking gives nothing
    assert c.post(url, data={"level": "owner"}).status_code == 400
    assert _api(_make_key(owner)).post(url).status_code == 409
    _add(SampleShare(sample_id=sample.id, user_id=asker.id, can_edit=False))
    assert c.post(url).status_code == 409 and c.post(url, data={"level": "edit"}).status_code == 200


def test_updating_one_sample_from_a_file(world):
    owner, other = world.user("mineupd"), world.user("mineupd2")
    sub = world.substrate()
    sample, second = world.sample(owner, label="Here", substrate_id=sub.id), world.sample(owner)
    c = _api(_make_key(owner))

    def check(client, s):
        doc = json.dumps({"label": "In the file", "substrate": sub.name}).encode()
        return client.post(f"/api/v1/samples/{s.id}/update/check", files={"files": ("s.json", doc, "application/json")})
    found = check(c, sample).json()   # neither ID nor label matches: this sample was chosen
    assert found["ok"], found
    [label] = [x["id"] for u in found["updates"] for x in u["changes"] if x["new"] == "In the file"]
    assert get(Sample, sample.id).label == "Here"
    url = f"/api/v1/samples/{sample.id}/update/{found['token']}"
    assert c.post(url).status_code == 400
    assert c.post(f"/api/v1/samples/{second.id}/update/{found['token']}", data={"change": label}).status_code == 404
    assert c.post(f"/api/v1/import/{found['token']}").status_code == 404
    done = c.post(url, data={"change": label})
    assert done.json()["ok"] and get(Sample, sample.id).label == "In the file"
    assert c.post(url, data={"change": label}).status_code == 404   # used
    assert check(_api(_make_key(other)), sample).status_code == 403


def test_the_last_known_rate(world):
    owner = world.user("minerate")
    sample = world.sample(owner)
    target = f"T-{owner.username}"
    _deposit(world.client(owner), sample, "2026-04-01", duration="10", deposition_rate="12", machine="M", target=target)
    c = _api(_make_key(owner))
    got = c.get("/api/v1/deposition-rate", params={"target": target}).json()
    assert got["rate"] == 12 and got["how"] == "typed" and got["sample_id"] == sample.id
    assert c.get("/api/v1/deposition-rate", params={"target": "none such"}).json() == {"rate": None}
    assert c.get("/api/v1/deposition-rate").status_code == 400
    stranger = _api(_make_key(world.user("minerate2")))
    assert stranger.get("/api/v1/deposition-rate", params={"target": target}).json() == {"rate": None}   # can't see it


# ── Bulk pieces and places ───────────────────────────────────────────────────

def test_a_bulk_piece_that_cant_be_placed(world):
    member, outsider = world.user("minebulk"), world.user("minebulk2")
    team = world.team("WM", members=[member])
    code = f"MINE-{team.id}"
    bs = make(team, code, "Unobtainium (Fe-doped)", "(010)", 500, n=6, missing=2)
    c = _api(_make_key(member))
    [match] = [m for m in c.get("/api/v1/bulk-sets/find", params={"written": code}).json()["matches"] if m["id"] == bs.id]
    assert match["can_use"] and match["missing"] == 2
    assert c.get("/api/v1/bulk-sets/find").status_code == 400
    assert _api(_make_key(outsider)).post(f"/api/v1/bulk-sets/{bs.id}/found").status_code == 403
    piece = c.post(f"/api/v1/bulk-sets/{bs.id}/found", data={"label": "turned up"}).json()
    assert piece["label"] == "turned up" and get(Sample, piece["id"]).bulk_set_id == bs.id
    assert get(BulkSet, bs.id).missing_count == 1


def test_a_bulk_piece_of_no_set(world, monkeypatch):
    from backend.routers import bulk_sets as pages
    member, outsider = world.user("minenoset"), world.user("minenoset2")
    team = world.team("MU", members=[member])
    monkeypatch.setattr(pages, "_default_team", lambda teams, user: team.id)
    r = _api(_make_key(member)).post("/api/v1/bulk-sets/find/new", data={"dopant": "Sn", "label": "mystery"})
    assert r.status_code == 200, r.text
    assert r.json()["owner_team"] == team.name and "unknown bulk set" in r.json()["tags"]
    assert "Sn" in get(Sample, r.json()["id"]).description
    assert _api(_make_key(outsider)).post("/api/v1/bulk-sets/find/new", data={"dopant": "Sn"}).status_code == 403


def test_what_a_place_holds(world):
    user = world.user("mineplace")
    place = _add(StoragePlace(name=f"Room {user.username}"))
    box = _add(StoragePlace(name="Box A", parent_id=place.id))
    mine = world.sample(user, place_id=box.id)
    world.sample(world.user("mineplace2"), place_id=box.id)
    c = _api(_make_key(user))
    first, second = c.get(f"/api/v1/storage-places/{place.id}").json()["sections"]
    assert first["samples"] == [] and second["place_id"] == box.id
    assert [s["id"] for s in second["samples"]] == [mine.id] and second["hidden"] == 1
    assert c.get("/api/v1/storage-places/999999").status_code == 404


# ── Opportunities ────────────────────────────────────────────────────────────

def test_similar_opportunities_and_the_weekly_email(world):
    user = world.user("mineopp")
    url = f"https://example.org/{user.username}"
    published = _add(Opportunity(title="Mine school on ion beams", url=url, status="published"))
    waiting = _add(Opportunity(title="Mine school on ion beams", url=url, status="pending"))
    c = _api(_make_key(user))
    same = {o["id"] for o in c.get("/api/v1/opportunities/similar", params={"url": url}).json()["same_link"]}
    assert published.id in same and waiting.id not in same   # not a reviewer
    assert c.get("/api/v1/digest").json()["on"] is False
    assert c.post("/api/v1/digest", data={"on": "true", "fields": "fusion,materials"}).json()["fields"] == ["materials", "fusion"]
    after = c.post("/api/v1/digest", data={"fields": ""}).json()
    assert after["on"] is True and after["fields"] == []   # not sent: kept; empty: all
    assert c.post("/api/v1/digest", data={"audience": "nobody"}).status_code == 400

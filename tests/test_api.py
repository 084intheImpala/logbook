"""The JSON API (/api/v1, backend/routers/api.py) with an admin's full key, and the rules every key follows
(backend/api_keys.py). Scoped keys, other people's keys and the keys pages: tests/test_api_scopes.py."""
import json
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.api_keys import TOPICS, hash_key, new_key
from backend.database import AsyncSessionLocal
from backend.main import app
from backend.models import (AccessRequest, ActivityLog, ApiKey, Opportunity, OpportunitySource, ProcessStep,
                            ProcessStepType, Sample, SampleShare, Study, StudyOwner, StudySample, User)
from tests.loop import run


def _make_key(user: User, **extra) -> str:
    key, prefix, key_hash = new_key()

    async def add():
        async with AsyncSessionLocal() as db:
            db.add(ApiKey(user_id=user.id, name=extra.pop("name", "test key"), prefix=prefix, key_hash=key_hash,
                          scopes=extra.pop("scopes", {t: "write" for t in TOPICS}),
                          can_delete=extra.pop("can_delete", True), **extra))
            await db.commit()
    run(add())
    return key


def _api(key: str | None) -> TestClient:
    """A client with no session at all, sending `key`."""
    c = TestClient(app, follow_redirects=False)
    if key:
        c.headers["Authorization"] = f"Bearer {key}"
    return c


def _set_admin(user: User, admin: bool):
    async def go():
        async with AsyncSessionLocal() as db:
            (await db.get(User, user.id)).is_admin = admin
            await db.commit()
    run(go())


def _log(action: str) -> list[ActivityLog]:
    async def go():
        async with AsyncSessionLocal() as db:
            return list((await db.execute(select(ActivityLog).where(ActivityLog.action == action)
                                          .order_by(ActivityLog.id))).scalars())
    return run(go())


@pytest.fixture(scope="module")
def admin(world):
    return world.user("apiadmin", admin=True)


@pytest.fixture(scope="module")
def key(admin):
    return _make_key(admin, name="Claude")


# ── Who gets in ──────────────────────────────────────────────────────────────

def test_a_working_admin_key(admin, key):
    r = _api(key).get("/api/v1/me")
    assert r.status_code == 200
    assert r.json()["user"]["username"] == admin.username and r.json()["key"] == "Claude"


@pytest.mark.parametrize("header", [None, "Bearer", "Bearer lbk_nope", "Basic abc", "lbk_x"])
def test_no_key_or_a_wrong_one_is_refused(header):
    c = _api(None)
    if header:
        c.headers["Authorization"] = header
    r = c.get("/api/v1/me")
    assert r.status_code == 401 and r.headers.get("www-authenticate") == "Bearer"


def test_every_api_route_needs_a_key():
    """No route on the API can be left open: try them all without a key."""
    c = _api(None)
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/api/"):
            continue
        url = re.sub(r"\{[^}]+\}", "1", path)
        for method in route.methods - {"HEAD"}:
            r = c.request(method, url)
            assert r.status_code == 401, (method, url, r.status_code)


def test_a_logged_in_session_is_not_enough(world, admin):
    """The browser session of an admin doesn't open the API: only a key does."""
    r = world.client(admin).get("/api/v1/me")
    assert r.status_code == 401


def test_revoked_and_expired_keys_stop_working(admin):
    revoked = _make_key(admin, revoked_at=datetime.now())
    expired = _make_key(admin, expires_at=datetime.now() - timedelta(minutes=1))
    later = _make_key(admin, expires_at=datetime.now() + timedelta(days=1))
    assert _api(revoked).get("/api/v1/me").status_code == 401
    assert _api(expired).get("/api/v1/me").status_code == 401
    assert _api(later).get("/api/v1/me").status_code == 200


def test_a_key_loses_admin_rights_when_its_owner_stops_being_admin(world):
    """The admin topic stops at once; the rest goes on with the person's own rights."""
    former = world.user("former", admin=True)
    key = _make_key(former)
    assert _api(key).get("/api/v1/activity").status_code == 200
    _set_admin(former, False)
    assert _api(key).get("/api/v1/me").status_code == 200
    assert _api(key).get("/api/v1/activity").status_code == 403
    assert _api(key).get("/api/v1/samples").status_code == 200


def test_a_key_never_logs_into_the_pages(key):
    r = _api(key).get("/samples/")
    assert r.status_code == 302 and r.headers["location"].startswith("/login")


# ── Samples and manifestos ───────────────────────────────────────────────────

def test_finding_samples_and_reading_one(world, key):
    owner = world.user("tbowner")
    tb = world.sample(owner, film_material="Tb:SiO2-api", label="terbium one")
    other = world.sample(owner, film_material="ZnO")
    c = _api(key)
    r = c.get("/api/v1/samples", params={"material": "tb:sio2-api"})
    assert [s["code"] for s in r.json()["samples"]] == [tb.code]
    r = c.get("/api/v1/samples", params={"q": "terbium"})
    assert tb.code in [s["code"] for s in r.json()["samples"]]
    assert other.code not in [s["code"] for s in r.json()["samples"]]
    assert "Tb:SiO2-api" in c.get("/api/v1/samples/options").json()["materials"]
    record = c.get(f"/api/v1/samples/{tb.id}").json()
    assert record["code"] == tb.code and record["film_material"] == "Tb:SiO2-api" and "timeline" in record
    assert c.get("/api/v1/samples/999999").status_code == 404


def _study(owner: User, samples, visibility: str) -> Study:
    async def make():
        async with AsyncSessionLocal() as db:
            st = Study(title=f"Study of {owner.username} ({visibility})", visibility=visibility)
            st.owners = [StudyOwner(user_id=owner.id)]
            db.add(st)
            await db.flush()
            db.add_all(StudySample(study_id=st.id, sample_id=s.id) for s in samples)
            await db.commit()
            return st
    return run(make())


def test_analyses_and_studies_of_every_sample_at_once(world):
    """`include=analyses,studies`: a piece's analyses include those done on its parent before the cut;
    studies only the ones the key's owner can see, as in the sample's own record."""
    owner, other = world.user("inclowner"), world.user("inclother")
    mother = world.sample(owner, visibility="public")
    analysis_id, _ = world.step(mother, "before the cut", analysis=True)

    async def cut():
        async with AsyncSessionLocal() as db:
            kind = (await db.execute(select(ProcessStepType).where(ProcessStepType.name == "Cut"))).scalar_one()
            step = ProcessStep(sample_id=mother.id, step_type_id=kind.id, position=2)
            db.add(step)
            await db.flush()
            piece = Sample(code=f"{mother.code}-A", owner_id=owner.id, cut_step_id=step.id, visibility="public")
            db.add(piece)
            await db.commit()
            return piece
    piece = run(cut())
    seen = _study(owner, [mother, piece], "public")
    hidden = _study(other, [mother], "personal")
    c = _api(_make_key(owner, scopes={"samples": "read"}))

    rows = {s["code"]: s for s in c.get("/api/v1/samples", params={"q": mother.code,
                                                                   "include": "analyses,studies"}).json()["samples"]}
    assert [(a["id"], a["inherited_from"]) for a in rows[mother.code]["analyses"]] == [(analysis_id, None)]
    assert [(a["id"], a["inherited_from"]) for a in rows[piece.code]["analyses"]] == [(analysis_id, mother.code)]
    assert [st["id"] for st in rows[mother.code]["studies"]] == [seen.id]
    assert [st["id"] for st in rows[piece.code]["studies"]] == [seen.id]
    plain = c.get("/api/v1/samples", params={"q": mother.code}).json()["samples"]
    assert all("analyses" not in s and "studies" not in s for s in plain)
    assert c.get("/api/v1/samples", params={"include": "timeline"}).status_code == 400

    # The record lists only the studies its reader can see; the other study's owner sees both
    assert [st["id"] for st in c.get(f"/api/v1/samples/{mother.id}").json()["studies"]] == [seen.id]
    both = _api(_make_key(other)).get(f"/api/v1/samples/{mother.id}").json()["studies"]
    assert sorted(st["id"] for st in both) == sorted([seen.id, hidden.id])


def test_manifesto_link(world, key):
    owner = world.user("sleeveowner")
    a, b = world.sample(owner), world.sample(owner)
    r = _api(key).get("/api/v1/manifesto", params=[("ids", a.id), ("ids", b.id), ("title", "Tb box")])
    assert r.status_code == 200
    url = urlparse(r.json()["url"])
    assert url.path == "/samples/sleeve"
    assert parse_qs(url.query) == {"ids": [str(a.id), str(b.id)], "title": ["Tb box"]}
    assert [s["code"] for s in r.json()["samples"]] == [a.code, b.code]
    assert _api(key).get("/api/v1/manifesto", params={"ids": 999999}).status_code == 404
    assert _api(key).get("/api/v1/manifesto").status_code == 400


# ── Import ───────────────────────────────────────────────────────────────────

def _file(payload) -> dict:
    return {"files": ("api.json", json.dumps(payload).encode(), "application/json")}


def _codes(label: str) -> list[str]:
    async def go():
        async with AsyncSessionLocal() as db:
            return list((await db.execute(select(Sample.code).where(Sample.label == label))).scalars())
    return run(go())


def test_import_check_then_import(world, admin, key):
    sub = world.substrate()
    payload = [{"label": "api imported", "substrate": sub.name, "film_material": "Tb",
                "timeline": [{"kind": "analysis", "type": "XRD / HRXRD", "performed_at": "2020-01-02"}]}]
    c = _api(key)
    assert "kind" in c.get("/api/v1/import/guide").text
    check = c.post("/api/v1/import/check", files=_file(payload)).json()
    assert check["ok"] and check["errors"] == [] and check["count"] == 1, check
    assert _codes("api imported") == []   # a check saves nothing

    other_admin_key = _make_key(world.user("otheradmin", admin=True))
    assert _api(other_admin_key).post(f"/api/v1/import/{check['token']}").status_code == 404

    done = c.post(f"/api/v1/import/{check['token']}").json()
    assert done["ok"], done
    assert len(_codes("api imported")) == 1
    entry = _log("samples_imported")[-1]
    assert entry.actor_id == admin.id and "API key “Claude”" in entry.detail
    assert c.post(f"/api/v1/import/{check['token']}").status_code == 404   # used up


def test_import_check_reports_errors_without_a_token(key):
    check = _api(key).post("/api/v1/import/check", files=_file([{"label": "bad", "substrate": "no such one"}])).json()
    assert not check["ok"] and check["token"] is None and check["errors"]


# ── Approvals ────────────────────────────────────────────────────────────────

def _request(sample: Sample, user: User, level="view") -> int:
    async def go():
        async with AsyncSessionLocal() as db:
            req = AccessRequest(sample_id=sample.id, user_id=user.id, level=level)
            db.add(req)
            await db.commit()
            return req.id
    return run(go())


def _proposal(sample: Sample, proposer: User) -> int:
    async def go():
        async with AsyncSessionLocal() as db:
            kind = (await db.execute(select(ProcessStepType).where(ProcessStepType.name == "Annealing"))).scalar_one()
            step = ProcessStep(sample_id=sample.id, step_type_id=kind.id, status="pending", proposed_by_id=proposer.id,
                               notes="api proposal")
            db.add(step)
            await db.commit()
            return step.id
    return run(go())


def test_approvals_through_the_api(world, key):
    owner, asker, mate = world.user("apiowner"), world.user("asker"), world.user("apimate")
    sample = world.sample(owner)
    req_id = _request(sample, asker, "edit")
    deny_id = _request(sample, mate)
    step_id = _proposal(sample, mate)
    c = _api(key)

    inbox = c.get("/api/v1/approvals").json()
    assert req_id in [r["id"] for r in inbox["requests"]]
    assert step_id in [e["id"] for e in inbox["entries"] if e["kind"] == "step"]

    assert c.post(f"/api/v1/approvals/requests/{req_id}/approve").json()["level"] == "edit"
    assert c.post(f"/api/v1/approvals/requests/{deny_id}/deny").json()["ok"]
    assert c.post(f"/api/v1/approvals/entries/step/{step_id}/approve").json()["ok"]
    assert c.post(f"/api/v1/approvals/requests/{req_id}/approve").status_code == 404   # already decided

    async def state():
        async with AsyncSessionLocal() as db:
            share = (await db.execute(select(SampleShare).where(
                SampleShare.sample_id == sample.id, SampleShare.user_id == asker.id))).scalar_one()
            return share.can_edit, (await db.get(AccessRequest, deny_id)).status, (await db.get(ProcessStep, step_id)).status
    assert run(state()) == (True, "denied", "approved")
    assert "API key “Claude”" in _log("request_approved")[-1].detail
    assert "API key “Claude”" in _log("entry_approved")[-1].detail


def test_rejecting_a_proposal_through_the_api(world, key):
    owner, mate = world.user("rejowner"), world.user("rejmate")
    sample = world.sample(owner)
    step_id = _proposal(sample, mate)
    assert _api(key).post(f"/api/v1/approvals/entries/step/{step_id}/reject").json()["ok"]

    async def gone():
        async with AsyncSessionLocal() as db:
            return await db.get(ProcessStep, step_id)
    assert run(gone()) is None


# ── Opportunities ────────────────────────────────────────────────────────────

def _opportunity(**extra) -> int:
    async def go():
        async with AsyncSessionLocal() as db:
            o = Opportunity(title=extra.pop("title", "API school"), **extra)
            db.add(o)
            await db.commit()
            return o.id
    return run(go())


def test_reviewing_opportunities(key):
    school, junk = _opportunity(title="API summer school"), _opportunity(title="API junk")
    letter = _opportunity(title="API newsletter", from_newsletter=True)
    c = _api(key)
    pending = [o["id"] for o in c.get("/api/v1/opportunities").json()["opportunities"]]
    assert {school, junk, letter} <= set(pending)
    assert c.post(f"/api/v1/opportunities/{school}/publish").json()["ok"]
    assert c.post(f"/api/v1/opportunities/{junk}/dismiss").json()["ok"]
    assert c.post(f"/api/v1/opportunities/{letter}/publish").status_code == 400
    assert school in [o["id"] for o in c.get("/api/v1/opportunities?status=published").json()["opportunities"]]
    assert junk in [o["id"] for o in c.get("/api/v1/opportunities?status=dismissed").json()["opportunities"]]
    assert c.get("/api/v1/opportunities?status=whatever").status_code == 400
    assert "API key “Claude”" in _log("opportunity_published")[-1].detail


def test_setting_an_opportunitys_kind_and_tags(key):
    school = _opportunity(title="API tagged school")
    c = _api(key)
    r = c.post(f"/api/v1/opportunities/{school}", data={"kind": "school", "tags": " students, accelerators,,students "})
    assert r.json()["kind"] == "school" and r.json()["tags"] == ["students", "accelerators"]
    r = c.post(f"/api/v1/opportunities/{school}", data={"tags": "fusion"})   # kind left as it was
    assert r.json()["kind"] == "school" and r.json()["tags"] == ["fusion"]
    assert c.post(f"/api/v1/opportunities/{school}", data={"tags": ""}).json()["tags"] == []
    assert c.post(f"/api/v1/opportunities/{school}", data={"kind": "party"}).status_code == 400
    r = c.post(f"/api/v1/opportunities/{school}", data={"audience": "students", "fields": "medical_physics, fusion"})
    assert r.json()["audience"] == ["students"] and r.json()["fields"] == ["fusion", "medical_physics"]
    assert r.json()["tags"] == []   # not sent: kept (cleared above)
    assert c.post(f"/api/v1/opportunities/{school}", data={"fields": "fusion, astrology"}).status_code == 400
    assert c.post(f"/api/v1/opportunities/{school}", data={"fields": ""}).json()["fields"] == []
    assert c.post("/api/v1/opportunities/999999", data={"kind": "school"}).status_code == 404


# ── Corrections ──────────────────────────────────────────────────────────────

def _sample_row(sample_id: int) -> Sample | None:
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(Sample, sample_id)
    return run(go())


def test_marking_a_sample_missing_and_back(world, key):
    sample = world.sample(world.user("condowner"))
    c = _api(key)
    r = c.post(f"/api/v1/samples/{sample.id}/condition",
               data={"condition": "missing", "condition_on": "2026-12-10", "condition_note": "not in the drawer"})
    assert r.json()["condition"] == "missing"
    row = _sample_row(sample.id)
    assert (row.condition, row.condition_on.isoformat(), row.condition_note) == ("missing", "2026-12-10", "not in the drawer")
    assert "API key “Claude”" in _log("sample_condition")[-1].detail
    assert c.post(f"/api/v1/samples/{sample.id}/condition", data={"condition": "lost"}).status_code == 400
    assert c.post(f"/api/v1/samples/{sample.id}/condition", data={"condition": "missing", "condition_on": "10/12"}).status_code == 400
    c.post(f"/api/v1/samples/{sample.id}/condition", data={"condition": ""})
    row = _sample_row(sample.id)
    assert (row.condition, row.condition_on, row.condition_note) == (None, None, None)


def test_deleting_a_sample_needs_its_id_and_no_pieces(world, key):
    owner = world.user("delowner")
    sample = world.sample(owner)
    c = _api(key)
    assert c.post(f"/api/v1/samples/{sample.id}/delete").status_code == 400
    assert c.post(f"/api/v1/samples/{sample.id}/delete", data={"confirm": "WRONG"}).status_code == 400
    assert _sample_row(sample.id) is not None
    r = c.post(f"/api/v1/samples/{sample.id}/delete", data={"confirm": sample.code})
    assert r.json() == {"ok": True, "deleted": sample.code}
    assert _sample_row(sample.id) is None
    assert "API key “Claude”" in _log("sample_deleted")[-1].detail


def test_a_sample_with_pieces_is_not_deleted(world, key):
    owner = world.user("cutowner")
    mother = world.sample(owner)

    async def cut():
        async with AsyncSessionLocal() as db:
            kind = (await db.execute(select(ProcessStepType).where(ProcessStepType.name == "Cut"))).scalar_one()
            step = ProcessStep(sample_id=mother.id, step_type_id=kind.id, position=1)
            db.add(step)
            await db.flush()
            db.add(Sample(code=f"{mother.code}-A", owner_id=owner.id, cut_step_id=step.id, visibility="personal"))
            await db.commit()
    run(cut())
    r = _api(key).post(f"/api/v1/samples/{mother.id}/delete", data={"confirm": mother.code})
    assert r.status_code == 409 and _sample_row(mother.id) is not None


def test_uploading_files_to_a_sample_and_an_entry(world, key):
    owner = world.user("fileowner")
    sample, other = world.sample(owner), world.sample(owner)
    step_id, _ = world.step(sample, "with files")
    c = _api(key)
    r = c.post(f"/api/v1/samples/{sample.id}/files", files=[("files", ("notes.txt", b"hello", "text/plain"))])
    assert [a["name"] for a in r.json()["attached"]] == ["notes.txt"]
    r = c.post(f"/api/v1/samples/{sample.id}/files", data={"entity_type": "step", "entity_id": step_id},
               files=[("files", ("scan.raw", b"\x00\x01data", "application/octet-stream")),
                      ("files", ("notes.txt", b"hello", "text/plain"))])
    assert sorted(a["name"] for a in r.json()["attached"]) == ["notes.txt", "scan.raw"]
    again = c.post(f"/api/v1/samples/{sample.id}/files", data={"entity_type": "step", "entity_id": step_id},
                   files=[("files", ("scan.raw", b"\x00\x01data", "application/octet-stream"))]).json()
    assert again["attached"] == [] and again["already_there"] == ["scan.raw"]
    record = c.get(f"/api/v1/samples/{sample.id}").json()
    assert [f["original_name"] for f in record["files"]] == ["notes.txt"]
    step = next(e for e in record["timeline"] if e["id"] == step_id and e["kind"] == "step")
    assert sorted(f["original_name"] for f in step["files"]) == ["notes.txt", "scan.raw"]
    # an entry of another sample, or no file at all, is refused
    assert c.post(f"/api/v1/samples/{other.id}/files", data={"entity_type": "step", "entity_id": step_id},
                  files=[("files", ("x.txt", b"x", "text/plain"))]).status_code == 400
    assert c.post(f"/api/v1/samples/{sample.id}/files").status_code == 400


def test_turning_an_opportunity_source_off_and_on(key, admin):
    async def make():
        async with AsyncSessionLocal() as db:
            source = OpportunitySource(name="API watched page", kind="page", url="https://example.org/blocked",
                                       last_error="Could not read it: 403 - Disallowed by robots.txt")
            db.add(source)
            await db.commit()
            return source.id
    source_id = run(make())
    c = _api(key)
    [listed] = [x for x in c.get("/api/v1/opportunity-sources").json()["sources"] if x["id"] == source_id]
    assert listed["active"] and listed["last_error"].endswith("Disallowed by robots.txt") and listed["published"] == 0
    r = c.post(f"/api/v1/opportunity-sources/{source_id}", data={"active": "false"})
    assert r.status_code == 200 and r.json()["active"] is False
    entry = _log("opportunity_source_off")[-1]
    assert entry.target == "API watched page" and "API key “Claude”" in entry.detail
    c.post(f"/api/v1/opportunity-sources/{source_id}", data={"active": "false"})   # already off: not logged again
    assert len([x for x in _log("opportunity_source_off") if x.target == "API watched page"]) == 1
    assert c.post(f"/api/v1/opportunity-sources/{source_id}", data={"active": "true"}).json()["active"] is True
    assert _log("opportunity_source_on")[-1].target == "API watched page"
    assert c.post(f"/api/v1/opportunity-sources/{source_id}", data={}).status_code == 422
    assert c.post("/api/v1/opportunity-sources/999999", data={"active": "false"}).status_code == 404


def test_adding_an_opportunity(key):
    c = _api(key)
    r = c.post("/api/v1/opportunities", data={
        "title": "ILL standard beamtime proposals", "url": "https://www.ill.eu/api-test-beamtime/",
        "kind": "access", "organiser": "ILL", "deadline": "2027-02-15", "location": "Grenoble",
        "audience": "researchers", "fields": "materials", "tags": "neutrons, beamtime",
        "description": "Twice a year; **15 February** 2027, 23:59 CET."})
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["status"] == "published" and o["kind"] == "access" and o["deadline"] == "2027-02-15"
    assert o["audience"] == ["researchers"] and o["fields"] == ["materials"] and o["tags"] == ["neutrons", "beamtime"]
    assert "API key “Claude”" in _log("opportunity_published")[-1].detail
    again = c.post("/api/v1/opportunities", data={"title": "Same link", "url": "https://www.ill.eu/api-test-beamtime"})
    assert again.status_code == 409 and f"(id {o['id']})" in again.json()["detail"]
    waiting = c.post("/api/v1/opportunities", data={"title": "Same link", "url": "https://www.ill.eu/api-test-beamtime",
                                                     "duplicate_ok": "true", "publish": "false"}).json()
    assert waiting["status"] == "pending" and waiting["kind"] == "other"
    assert c.post("/api/v1/opportunities", data={"url": "https://example.org"}).json()["detail"] == "The opportunity needs a title."
    assert c.post("/api/v1/opportunities", data={"title": "x", "deadline": "15/02/2027"}).json()["detail"] == "A date isn't valid."
    assert c.post("/api/v1/opportunities", data={"title": "x", "kind": "party"}).status_code == 400
    assert c.post("/api/v1/opportunities", data={"title": "x", "fields": "astrology"}).status_code == 400


# ── People, owners, IDs, sharing ─────────────────────────────────────────────

def test_people_and_teams(key, world):
    ana, rui = world.user("apiana"), world.user("apirui")
    team = world.team("TF", members=[ana], coordinators=[rui])
    c = _api(key)
    users = {u["username"]: u for u in c.get("/api/v1/users").json()["users"]}
    assert users[ana.username]["initials"] == ana.initials
    assert users[rui.username]["teams"] == [{"id": team.id, "name": team.name, "coordinator": True}]
    [listed] = [t for t in c.get("/api/v1/teams").json()["teams"] if t["id"] == team.id]
    assert {m["username"]: m["coordinator"] for m in listed["members"]} == {ana.username: False, rui.username: True}
    assert listed["id_prefix"] == team.name.upper()


def test_handing_a_sample_over_with_its_pieces_and_a_new_id(key, world):
    from tests.test_studies import _cut
    giver, taker = world.user("apigiver"), world.user("apitaker")
    sample = world.sample(giver, label="handed")
    piece = _cut(sample, "A")
    c = _api(key)
    assert c.post(f"/api/v1/samples/{sample.id}/owner", data={}).status_code == 400
    assert c.post(f"/api/v1/samples/{sample.id}/owner", data={"user": "nobody-at-all"}).status_code == 404

    r = c.post(f"/api/v1/samples/{sample.id}/owner",
               data={"user": taker.username, "pieces": "true", "recode": "true"})
    assert r.status_code == 200, r.text
    body = r.json()
    new = f"{taker.initials}-2026-001"
    assert body["recoded"]["old"] == sample.code and body["recoded"]["new"] == new
    assert body["recoded"]["renamed"] == {sample.code: new, piece.code: new + "-A"}
    assert [s["owner"]["username"] for s in body["samples"]] == [taker.username, taker.username]
    assert [s["waiting_for_confirmation_from"] for s in body["samples"]] == [None, None]   # an admin: at once
    owner_log = [e for e in _log("sample_owner") if "API key “Claude”" in (e.detail or "")]
    assert {e.target for e in owner_log} >= {sample.code, piece.code}
    assert "Apigiver → Apitaker" in owner_log[-1].detail
    assert any(e.detail.startswith(f"{sample.code} → {new}") for e in _log("sample_id"))
    # the old ID stays reserved: numbering under the giver goes on past it
    assert c.post(f"/api/v1/samples/{sample.id}/recode", data={"code": sample.code}).status_code == 400


def test_handing_a_sample_to_a_team(key, world):
    member = world.user("apimember")
    team = world.team("Films", members=[member])
    sample = world.sample(world.user("apiformer"))
    c = _api(key)
    r = c.post(f"/api/v1/samples/{sample.id}/owner", data={"team": team.name.lower()})
    assert r.status_code == 200, r.text
    [s] = r.json()["samples"]
    assert s["owner"] is None and s["team"] == {"id": team.id, "name": team.name}
    assert r.json()["recoded"] is None and s["code"] == sample.code   # the ID stays unless asked


def test_recoding_a_sample(key, world):
    sample = world.sample(world.user("apirecoded"))
    c = _api(key)
    assert c.post(f"/api/v1/samples/{sample.id}/recode", data={}).status_code == 400
    assert c.post(f"/api/v1/samples/{sample.id}/recode", data={"prefix": "toolongprefix"}).status_code == 400
    assert "An ID looks like" in c.post(f"/api/v1/samples/{sample.id}/recode", data={"code": "bad"}).json()["detail"]
    r = c.post(f"/api/v1/samples/{sample.id}/recode", data={"prefix": "zzq"})
    assert r.status_code == 200 and r.json()["new"] == "ZZQ-2026-001"
    assert c.post(f"/api/v1/samples/{sample.id}/recode", data={"code": "ZZQ-2026-050"}).json()["new"] == "ZZQ-2026-050"


def test_visibility_and_shares(key, world):
    owner, friend = world.user("apishowner"), world.user("apifriend")
    sample = world.sample(owner)
    c = _api(key)
    assert c.post(f"/api/v1/samples/{sample.id}/visibility", data={"visibility": "secret"}).status_code == 400
    assert c.post(f"/api/v1/samples/{sample.id}/visibility", data={"visibility": "public"}).json()["visibility"] == "public"
    assert "personal → public" in _log("sample_visibility")[-1].detail
    r = c.post(f"/api/v1/samples/{sample.id}/shares", data={"user": str(friend.id), "access": "edit"})
    assert r.json()["shares"] == [{"user": {"id": friend.id, "username": friend.username, "name": "Apifriend"},
                                   "access": "edit"}]
    assert c.post(f"/api/v1/samples/{sample.id}/shares", data={"user": friend.username}).json()["shares"][0]["access"] == "view"
    assert c.post(f"/api/v1/samples/{sample.id}/shares", data={"user": owner.username}).status_code == 400
    assert c.get(f"/api/v1/samples/{sample.id}/access").json()["owner"]["username"] == owner.username
    assert c.post(f"/api/v1/samples/{sample.id}/shares/{friend.username}/delete").json()["shares"] == []
    assert c.post(f"/api/v1/samples/{sample.id}/shares/{friend.username}/delete").status_code == 404
    assert _log("share_removed")[-1].target == sample.code


def test_reading_the_activity_log(key, world):
    sample = world.sample(world.user("apilogged"))
    c = _api(key)
    c.post(f"/api/v1/samples/{sample.id}/visibility", data={"visibility": "team"})
    entries = c.get(f"/api/v1/activity?target={sample.code}").json()["entries"]
    assert entries[0]["action"] == "sample_visibility" and entries[0]["what"] == "Visibility changed"
    assert entries[0]["actor"] and "API key" in entries[0]["detail"]
    assert c.get(f"/api/v1/activity?target={sample.code}&action=sample_deleted").json()["entries"] == []
    assert c.get("/api/v1/activity?action=nonsense").status_code == 400
    assert c.get("/api/v1/activity?since=yesterday").status_code == 400
    assert c.get(f"/api/v1/activity?target={sample.code}&since=2000-01-01&until=2000-01-02").json()["entries"] == []
    assert len(c.get("/api/v1/activity?limit=1").json()["entries"]) == 1


# ── Studies ──────────────────────────────────────────────────────────────────

def test_keeping_a_study(key, admin, world):
    other = world.user("apistudyowner")
    first, second = world.sample(other, label="study one"), world.sample(other, label="study two")
    step_id, _ = world.step(first, "annealed")
    c = _api(key)
    assert c.post("/api/v1/studies", data={"title": "  "}).status_code == 400
    study = c.post("/api/v1/studies", data={"title": "API study", "status": "todo", "owners": other.username}).json()
    sid = study["id"]
    assert study["status"] == "todo" and [o["username"] for o in study["owners"]] == [other.username]
    assert any(s["id"] == sid for s in c.get("/api/v1/studies").json()["studies"])

    r = c.post(f"/api/v1/studies/{sid}/samples", data={"samples": f"{first.id}, {second.code.lower()}, NOPE-1"}).json()
    assert r == {"added": [first.code, second.code], "already_in": [], "not_found": ["NOPE-1"]}
    assert c.post(f"/api/v1/studies/{sid}/samples", data={"samples": str(first.id)}).json()["already_in"] == [first.code]
    assert c.post(f"/api/v1/studies/{sid}/samples/{second.id}/delete").json()["ok"]
    assert c.post(f"/api/v1/studies/{sid}/samples/{second.id}/delete").status_code == 404

    assert c.post(f"/api/v1/studies/{sid}", data={"status": "concluded", "visibility": "public"}).json()["status"] == "concluded"
    assert c.post(f"/api/v1/studies/{sid}", data={"status": "abandoned"}).status_code == 400
    owners = c.post(f"/api/v1/studies/{sid}/owners", data={"user": admin.username}).json()["owners"]
    assert {o["username"] for o in owners} == {other.username, admin.username}
    c.post(f"/api/v1/studies/{sid}/owners/{admin.username}/delete")
    assert c.post(f"/api/v1/studies/{sid}/owners/{other.username}/delete").status_code == 400   # the last one

    assert c.post(f"/api/v1/studies/{sid}/notes", data={}).status_code == 400
    r = c.post(f"/api/v1/studies/{sid}/notes", data={"noted_on": "2026-05-02", "title": "Anneal", "text": "See ![the anneal](pasted:a.png)",
                                                     "about": f"step:{step_id}"},
               files=[("photos", ("a.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64, "image/png"))])
    assert r.status_code == 200, r.text
    note_id = r.json()["id"]
    [note] = r.json()["study"]["notes"]
    assert note["about"] == {"sample": first.code, "sample_id": first.id, "kind": "step", "id": step_id}
    assert re.fullmatch(r"See !\[the anneal\]\(/files/\d+\)", note["text"]) and len(note["files"]) == 1
    assert c.post(f"/api/v1/studies/{sid}/notes", data={"title": "x", "about": "step:999999"}).status_code == 400
    edited = c.post(f"/api/v1/studies/{sid}/notes/{note_id}", data={"title": "Annealing"}).json()["study"]["notes"][0]
    assert edited["title"] == "Annealing" and edited["about"]["id"] == step_id and edited["noted_on"] == "2026-05-02"
    assert c.post(f"/api/v1/studies/{sid}/notes/{note_id}/delete").json()["ok"]
    assert c.get(f"/api/v1/studies/{sid}").json()["notes"] == []

    assert c.post(f"/api/v1/studies/{sid}/delete").status_code == 400
    assert c.post(f"/api/v1/studies/{sid}/delete", data={"confirm": str(sid)}).json()["ok"]
    assert c.get(f"/api/v1/studies/{sid}").status_code == 404


def test_changing_any_field_of_an_opportunity(key):
    c = _api(key)
    school = _opportunity(title="API school to fill in", kind="school", url="https://example.org/fill-in",
                          fields="fusion", tags="kept")
    other = _opportunity(title="API other", url="https://example.org/taken")
    r = c.post(f"/api/v1/opportunities/{school}", data={
        "funding": "No fee; grants for students", "deadline": "2027-03-01", "starts_on": "2027-05-03",
        "ends_on": "2027-05-07", "location": "Trieste", "description": "**Apply** early."})
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["funding"] == "No fee; grants for students" and o["deadline"] == "2027-03-01"
    assert o["starts_on"] == "2027-05-03" and o["location"] == "Trieste" and o["description"] == "**Apply** early."
    assert o["title"] == "API school to fill in" and o["kind"] == "school"          # what wasn't sent stays
    assert o["fields"] == ["fusion"] and o["tags"] == ["kept"] and o["url"] == "https://example.org/fill-in"
    assert c.post(f"/api/v1/opportunities/{school}", data={"funding": ""}).json()["funding"] is None
    assert c.post(f"/api/v1/opportunities/{school}", data={"title": " "}).json()["detail"] == "The opportunity needs a title."
    assert c.post(f"/api/v1/opportunities/{school}", data={"ends_on": "2027-01-01"}).json()["detail"] == "It can't end before it starts."
    assert c.post(f"/api/v1/opportunities/{school}", data={"deadline": "soon"}).status_code == 400
    assert c.post(f"/api/v1/opportunities/{school}", data={"url": "https://example.org/taken"}).status_code == 409
    assert c.post(f"/api/v1/opportunities/{school}", data={"url": "https://example.org/taken",
                                                        "duplicate_ok": "true"}).json()["url"] == "https://example.org/taken"
    after = c.get("/api/v1/opportunities?status=pending").json()["opportunities"]
    assert [x["title"] for x in after if x["id"] == school] == ["API school to fill in"]   # nothing half-saved
    assert other


def test_every_api_route_needs_a_key_and_names_its_scope():
    """However the API is split into modules, no /api/v1 route can be reached without a key, and each
    one names exactly one scope (topic, level, delete) its key needs."""
    from fastapi.routing import APIRoute

    from backend.api_keys import require_api_key

    def needs_key(dependant) -> bool:
        return any(d.call is require_api_key or needs_key(d) for d in dependant.dependencies)

    def scopes(dependant) -> set:
        return {d.call.api_scope for d in dependant.dependencies if hasattr(d.call, "api_scope")}
    routes = [r for r in app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/")]
    assert len(routes) > 100
    assert [r.path for r in routes if not needs_key(r.dependant)] == []
    assert [(r.path, scopes(r.dependant)) for r in routes if len(scopes(r.dependant)) != 1] == []
    # Deleting needs the delete tick; taking someone off a list (a share, a co-owner, a study's sample) doesn't
    unlinks = {"/api/v1/samples/{sample_id}/shares/{user}/delete", "/api/v1/studies/{study_id}/owners/{user}/delete",
               "/api/v1/procedures/{procedure_id}/owners/{user}/delete",
               "/api/v1/studies/{study_id}/samples/{sample_id}/delete"}
    # Any key may reach these: /me, and a file's routes, which check the topic of what the file hangs off
    any_key = {"/api/v1/guide", "/api/v1/me", "/api/v1/files/{file_id}", "/api/v1/files/{file_id}/thumb",
               "/api/v1/files/{file_id}/delete", "/api/v1/files/{file_id}/rename"}
    assert {r.path for r in routes if next(iter(scopes(r.dependant)))[0] is None} == any_key
    for r in routes:
        (topic, level, delete), = scopes(r.dependant)
        if r.path.endswith("/delete") and r.path not in unlinks | any_key:
            assert delete and level == "write", r.path
    anonymous = _api(None)
    for r in routes:
        path = re.sub(r"\{[^}]+\}", "1", r.path)
        method = sorted(r.methods - {"HEAD"})[0]
        assert anonymous.request(method, path).status_code == 401, (method, path)

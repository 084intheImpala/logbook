"""The admin API's catalogue (backend/routers/api_catalogue.py): substrates, partner projects,
equipment and bookings, procedures and suggestions."""
import itertools

import pytest

from tests.test_api import _api, _log, _make_key

_n = itertools.count(1)


@pytest.fixture(scope="module")
def admin(world):
    return world.user("catadmin", admin=True)


@pytest.fixture(scope="module")
def c(admin):
    return _api(_make_key(admin, name="Catalogue"))


def _via(entry, detail=None):
    note = "API key “Catalogue”"
    return entry.detail == (f"{detail} · {note}" if detail else note)


# ── Substrates ───────────────────────────────────────────────────────────────

def test_substrates_create_read_edit_list(c, admin):
    r = c.post("/api/v1/substrates", data={"name": "Si 100 2in", "material": "Si", "orientation": "(100)",
                                           "thickness_um": "500", "polishing": "single"},
               files=[("files", ("datasheet.txt", b"spec", "text/plain"))])
    assert r.status_code == 200, r.text
    sub = r.json()
    assert sub["thickness_um"] == 500 and sub["added_by"]["id"] == admin.id and sub["files"][0]["name"] == "datasheet.txt"
    r = c.post(f"/api/v1/substrates/{sub['id']}", data={"supplier": "Siegert", "orientation": ""})
    assert r.json()["supplier"] == "Siegert" and r.json()["orientation"] is None and r.json()["material"] == "Si"
    assert c.get(f"/api/v1/substrates/{sub['id']}").json()["polishing"] == "single"
    assert any(s["id"] == sub["id"] for s in c.get("/api/v1/substrates").json()["substrates"])


@pytest.mark.parametrize("data", [{"name": " ", "material": "Si"}, {"name": "x", "material": "Si", "polishing": "both"},
                                  {"name": "x", "material": "Si", "thickness_um": "thick"}])
def test_substrate_bad_input(c, data):
    assert c.post("/api/v1/substrates", data=data).status_code == 400


def test_substrate_not_found(c):
    assert c.get("/api/v1/substrates/999999").status_code == 404
    assert c.post("/api/v1/substrates/999999/delete").status_code == 404


def test_substrate_in_use_is_not_deleted(world, c, admin):
    sub = world.substrate()
    world.sample(admin, substrate_id=sub.id)
    r = c.post(f"/api/v1/substrates/{sub.id}/delete")
    assert r.status_code == 409 and "1 sample uses it" in r.json()["detail"]
    assert c.get(f"/api/v1/substrates/{sub.id}").json()["samples_using"] == 1


def test_substrate_delete_is_logged(world, c):
    sub = world.substrate()
    assert c.post(f"/api/v1/substrates/{sub.id}/delete").json() == {"ok": True, "deleted": sub.id}
    assert c.get(f"/api/v1/substrates/{sub.id}").status_code == 404
    entry = _log("substrate_deleted")[-1]
    assert entry.target == sub.name and _via(entry)


# ── Projects ─────────────────────────────────────────────────────────────────

def test_projects_create_edit_and_code_rules(c, admin):
    code = f"Q{next(_n):03d}"
    r = c.post("/api/v1/projects", data={"name": "Minho films", "code": code.lower(), "institution": "UMinho"})
    assert r.status_code == 200, r.text
    project = r.json()
    assert project["code"] == code and project["code_fixed"] is False
    assert c.post("/api/v1/projects", data={"name": "Again", "code": code}).status_code == 409
    assert c.post("/api/v1/projects", data={"name": "Bad", "code": "x"}).status_code == 400
    assert c.post("/api/v1/projects", data={"name": "Initials", "code": admin.initials}).status_code == 409
    r = c.post(f"/api/v1/projects/{project['id']}", data={"country": "Portugal", "code": code + "B"})
    assert r.json()["country"] == "Portugal" and r.json()["code"] == code + "B" and r.json()["institution"] == "UMinho"
    assert any(p["id"] == project["id"] for p in c.get("/api/v1/projects").json()["projects"])
    assert c.get("/api/v1/projects/999999").status_code == 404


def test_project_in_use_keeps_its_code_and_stays(world, c, admin):
    project = world.project()
    world.sample(admin, project_id=project.id)
    assert c.post(f"/api/v1/projects/{project.id}", data={"code": "ZZZZ"}).status_code == 409
    assert c.post(f"/api/v1/projects/{project.id}", data={"name": "Renamed"}).json()["name"] == "Renamed"
    r = c.post(f"/api/v1/projects/{project.id}/delete")
    assert r.status_code == 409 and "comes from it" in r.json()["detail"]


def test_project_delete_is_logged(world, c):
    project = world.project()
    assert c.post(f"/api/v1/projects/{project.id}/delete").json()["ok"] is True
    entry = _log("project_deleted")[-1]
    assert entry.target == f"{project.code} {project.name}" and _via(entry)


# ── Equipment ────────────────────────────────────────────────────────────────

def _equipment(c, **data):
    r = c.post("/api/v1/equipment", data={"name": f"Machine {next(_n)}"} | data)
    assert r.status_code == 200, r.text
    return r.json()


def test_equipment_add_change_retire(world, c):
    boss = world.user("labboss")
    eq = _equipment(c, location="Lab 1", responsible=boss.username, colour="#123abc")
    assert eq["responsible"]["id"] == boss.id and eq["colour"] == "#123abc" and eq["active"] and eq["weekends"]
    assert _log("equipment_added")[-1].target == eq["name"] and _via(_log("equipment_added")[-1])
    r = c.post(f"/api/v1/equipment/{eq['id']}", data={"name": eq["name"] + " II", "weekends": "false",
                                                      "active": "false", "responsible": ""})
    changed = r.json()
    assert changed["active"] is False and changed["weekends"] is False and changed["responsible"] is None
    assert changed["location"] == "Lab 1" and changed["colour"] == "#123abc"
    assert _via(_log("equipment_changed")[-1], f"{eq['name']} → {eq['name']} II")
    assert any(e["id"] == eq["id"] for e in c.get("/api/v1/equipment").json()["equipment"])


def test_equipment_bad_input(c):
    eq = _equipment(c)
    assert c.post("/api/v1/equipment", data={"name": eq["name"].upper()}).status_code == 409
    assert c.post("/api/v1/equipment", data={"name": "X", "colour": "red"}).status_code == 400
    assert c.post(f"/api/v1/equipment/{eq['id']}", data={"name": " "}).status_code == 400
    assert c.post("/api/v1/equipment", data={"name": "Y", "responsible": "nobody-here"}).status_code == 404
    assert c.post("/api/v1/equipment/999999", data={"name": "Z"}).status_code == 404


def test_equipment_delete_unless_booked(c):
    eq = _equipment(c)
    assert c.post("/api/v1/bookings", data={"equipment": eq["id"], "day": "2027-03-03"}).status_code == 200
    r = c.post(f"/api/v1/equipment/{eq['id']}/delete")
    assert r.status_code == 409 and "retire it instead" in r.json()["detail"]
    free = _equipment(c)
    assert c.post(f"/api/v1/equipment/{free['id']}/delete").json()["ok"] is True
    assert _log("equipment_deleted")[-1].target == free["name"]


# ── Bookings ─────────────────────────────────────────────────────────────────

def test_booking_for_oneself_with_samples(world, c, admin):
    eq = _equipment(c)
    s1, s2 = world.sample(admin), world.sample(admin)
    before = len(_log("booking_made"))
    r = c.post("/api/v1/bookings", data={"equipment": eq["name"], "start": "2027-01-04T10:00",
                                         "end": "2027-01-04T12:30", "purpose": "XRD", "samples": f"{s1.id}, {s2.code}"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["user"]["id"] == admin.id and b["start"] == "2027-01-04T10:00" and not b["all_day"]
    assert [s["id"] for s in b["samples"]] == [s1.id, s2.id]
    assert len(_log("booking_made")) == before   # one's own booking isn't logged
    r = c.post(f"/api/v1/bookings/{b['id']}", data={"day": "2027-01-05", "samples": ""})
    assert r.json()["all_day"] and r.json()["start"] == "2027-01-05T08:00" and r.json()["samples"] == []
    assert c.get(f"/api/v1/bookings/{b['id']}").json()["purpose"] == "XRD"
    found = c.get("/api/v1/bookings", params={"start": "2027-01-05", "end": "2027-01-05", "equipment": eq["id"]}).json()
    assert [x["id"] for x in found["bookings"]] == [b["id"]]
    assert c.get("/api/v1/bookings", params={"start": "2027-01-06", "equipment": eq["id"]}).json()["bookings"] == []
    assert c.post(f"/api/v1/bookings/{b['id']}/delete").json() == {"ok": True, "cancelled": b["id"]}
    assert c.get(f"/api/v1/bookings/{b['id']}").status_code == 404


def test_booking_clash_weekend_and_bad_input(c):
    eq = _equipment(c, weekends="false")
    assert c.post("/api/v1/bookings", data={"equipment": eq["id"], "start": "2027-01-11T09:00",
                                            "end": "2027-01-11T11:00"}).status_code == 200
    r = c.post("/api/v1/bookings", data={"equipment": eq["id"], "start": "2027-01-11T10:00", "end": "2027-01-11T12:00"})
    assert r.status_code == 409 and "already booked" in r.json()["detail"]
    # Saturday
    r = c.post("/api/v1/bookings", data={"equipment": eq["id"], "day": "2027-01-16"})
    assert r.status_code == 400 and "weekends" in r.json()["detail"]
    assert c.post("/api/v1/bookings", data={"equipment": eq["id"], "start": "2027-01-12T11:00",
                                            "end": "2027-01-12T10:00"}).status_code == 400
    assert c.post("/api/v1/bookings", data={"equipment": eq["id"]}).status_code == 400
    assert c.post("/api/v1/bookings", data={"equipment": eq["id"], "day": "2027-01-13",
                                            "samples": "NO-SUCH-1"}).status_code == 400
    assert c.post("/api/v1/bookings", data={"equipment": "no such machine", "day": "2027-01-13"}).status_code == 404
    assert c.get("/api/v1/bookings", params={"start": "soon"}).status_code == 400


def test_someone_elses_booking_is_logged(world, c):
    eq = _equipment(c)
    other, third = world.user("booker"), world.user("taker")
    r = c.post("/api/v1/bookings", data={"equipment": eq["id"], "day": "2027-02-01", "user": other.username})
    b = r.json()
    assert b["user"]["id"] == other.id
    made = _log("booking_made")[-1]
    assert made.subject_user_id == other.id and _via(made, "2027-02-01 08:00 – 20:00")
    c.post(f"/api/v1/bookings/{b['id']}", data={"purpose": "anneal"})
    assert _log("booking_changed")[-1].subject_user_id == other.id
    # Given to someone else: cancelled for the old booker, made for the new one
    assert c.post(f"/api/v1/bookings/{b['id']}", data={"user": third.id}).json()["user"]["id"] == third.id
    assert _log("booking_cancelled")[-1].subject_user_id == other.id
    assert _log("booking_made")[-1].subject_user_id == third.id
    c.post(f"/api/v1/bookings/{b['id']}/delete")
    cancelled = _log("booking_cancelled")[-1]
    assert cancelled.subject_user_id == third.id and _via(cancelled, "2027-02-01 08:00 – 20:00")


# ── Procedures ───────────────────────────────────────────────────────────────

def test_procedure_lifecycle(world, c, admin):
    helper = world.user("helper")
    r = c.post("/api/v1/procedures", data={"title": "My XRD", "text": "Align, then scan.", "visibility": "personal",
                                           "owners": f"{admin.id},{helper.username}"},
               files=[("files", ("recipe.txt", b"steps", "text/plain"))])
    assert r.status_code == 200, r.text
    p = r.json()
    assert {o["id"] for o in p["owners"]} == {admin.id, helper.id} and p["files"][0]["name"] == "recipe.txt"
    assert p["technique"] is None and p["used_by"] == []
    r = c.post(f"/api/v1/procedures/{p['id']}", data={"summary": "Quick", "visibility": "public"})
    assert r.json()["summary"] == "Quick" and r.json()["visibility"] == "public" and r.json()["text"] == "Align, then scan."
    assert _via(_log("procedure_visibility")[-1], "personal → public")
    assert any(x["id"] == p["id"] for x in c.get("/api/v1/procedures").json()["procedures"])
    assert c.get(f"/api/v1/procedures/{p['id']}").json()["title"] == "My XRD"


def test_procedure_bad_input(c):
    assert c.post("/api/v1/procedures", data={"title": " "}).status_code == 400
    assert c.post("/api/v1/procedures", data={"title": "x", "visibility": "world"}).status_code == 400
    assert c.post("/api/v1/procedures", data={"title": "x", "technique": "step:999999"}).status_code == 400
    assert c.get("/api/v1/procedures/999999").status_code == 404


def test_procedure_technique(c):
    from tests.loop import run
    from sqlalchemy import select
    from backend.database import AsyncSessionLocal
    from backend.models import ProcessStepType

    async def first():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ProcessStepType).limit(1))).scalar_one()
    kind = run(first())
    p = c.post("/api/v1/procedures", data={"title": "Anneal", "technique": f"step:{kind.id}"}).json()
    assert p["technique"] == kind.name and p["technique_key"] == f"step:{kind.id}"
    assert c.post(f"/api/v1/procedures/{p['id']}", data={"technique": ""}).json()["technique"] is None


def test_procedure_owners(world, c, admin):
    p = c.post("/api/v1/procedures", data={"title": "Owners"}).json()
    other = world.user("coowner")
    r = c.post(f"/api/v1/procedures/{p['id']}/owners", data={"user": other.username})
    assert {o["id"] for o in r.json()["owners"]} == {admin.id, other.id}
    entry = _log("procedure_owner_added")[-1]
    assert entry.subject_user_id == other.id and _via(entry, other.username)
    assert c.post(f"/api/v1/procedures/{p['id']}/owners/{admin.id}/delete").json()["owners"][0]["id"] == other.id
    assert _log("procedure_owner_removed")[-1].subject_user_id == admin.id
    assert c.post(f"/api/v1/procedures/{p['id']}/owners/{other.id}/delete").status_code == 400
    assert c.post(f"/api/v1/procedures/{p['id']}/owners/{admin.id}/delete").status_code == 404
    assert c.post(f"/api/v1/procedures/{p['id']}/owners", data={"user": "nobody-at-all"}).status_code == 404


def test_procedure_files_and_delete(c):
    p = c.post("/api/v1/procedures", data={"title": "Files"}).json()
    assert c.post(f"/api/v1/procedures/{p['id']}/files").status_code == 400
    r = c.post(f"/api/v1/procedures/{p['id']}/files", files=[("files", ("a.txt", b"a", "text/plain")),
                                                             ("files", ("b.txt", b"b", "text/plain"))])
    files = r.json()["files"]
    assert [f["name"] for f in files] == ["a.txt", "b.txt"]
    assert c.get(f"/api/v1/procedures/{p['id']}/files").json()["files"] == files
    left = c.post(f"/api/v1/procedures/{p['id']}/files/{files[0]['id']}/delete").json()["files"]
    assert [f["name"] for f in left] == ["b.txt"]
    assert c.post(f"/api/v1/procedures/{p['id']}/files/{files[0]['id']}/delete").status_code == 404
    other = c.post("/api/v1/procedures", data={"title": "Other"}).json()
    assert c.post(f"/api/v1/procedures/{other['id']}/files/{files[1]['id']}/delete").status_code == 404

    assert c.post(f"/api/v1/procedures/{p['id']}/delete").status_code == 400
    assert c.post(f"/api/v1/procedures/{p['id']}/delete", data={"confirm": p["id"]}).json()["ok"] is True
    assert c.get(f"/api/v1/procedures/{p['id']}").status_code == 404
    entry = _log("procedure_deleted")[-1]
    assert entry.target == "Files" and _via(entry)


# ── Suggestions ──────────────────────────────────────────────────────────────

def test_suggestions_send_reply_solve(world, c, admin):
    author = world.user("suggester")
    world.client(author).post("/suggestions", data={"text": "Dark mode for the calendar", "kind": "idea"})
    inbox = c.get("/api/v1/suggestions").json()
    mine = next(s for s in inbox["suggestions"] if s["author"] and s["author"]["id"] == author.id)
    assert mine["solved"] is False and inbox["counts"]["open"] >= 1
    r = c.post(f"/api/v1/suggestions/{mine['id']}/reply", data={"text": "On it"})
    assert [x["text"] for x in r.json()["replies"]] == ["On it"] and r.json()["replies"][0]["author"]["id"] == admin.id
    assert c.post(f"/api/v1/suggestions/{mine['id']}/reply", data={"text": " "}).status_code == 400
    assert c.post(f"/api/v1/suggestions/{mine['id']}/status", data={"solved": "true"}).json()["solved"] is True
    assert all(s["id"] != mine["id"] for s in c.get("/api/v1/suggestions").json()["suggestions"])
    assert any(s["id"] == mine["id"] for s in c.get("/api/v1/suggestions?status=solved").json()["suggestions"])
    assert c.post(f"/api/v1/suggestions/{mine['id']}/status", data={"solved": "false"}).json()["solved"] is False
    assert c.get(f"/api/v1/suggestions/{mine['id']}").json()["replies"][0]["text"] == "On it"


def test_suggestion_from_the_api(c, admin):
    r = c.post("/api/v1/suggestions", data={"text": "A bug", "kind": "problem", "page": "/calendar/"})
    assert r.status_code == 200 and r.json()["author"]["id"] == admin.id and r.json()["page"] == "/calendar/"
    assert c.post("/api/v1/suggestions", data={"text": "x", "kind": "rant"}).status_code == 400
    assert c.post("/api/v1/suggestions", data={"text": " "}).status_code == 400
    assert c.get("/api/v1/suggestions?status=maybe").status_code == 400
    assert c.get("/api/v1/suggestions/999999").status_code == 404

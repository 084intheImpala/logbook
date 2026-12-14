"""The admin API's timeline entries (backend/routers/api_entries.py): steps and analyses
added, read, changed, marked done, duplicated, deleted and put in order."""
import json

import pytest
from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import Analysis, Attachment, ChoiceOption, Device, ProcessStep, ProcessStepType, Sample
from tests.loop import run
from tests.test_api import _api, _log, _make_key


@pytest.fixture(scope="module")
def admin(world):
    return world.user("entryadmin", admin=True)


@pytest.fixture(scope="module")
def api(admin):
    return _api(_make_key(admin, name="Entries"))


@pytest.fixture
def owner(world):
    return world.user("entryowner")


def _get(model, entry_id):
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(model, entry_id)
    return run(go())


def _add(api, sample_id, kind="steps", **data):
    return api.post(f"/api/v1/samples/{sample_id}/{kind}", data=data)


def test_add_a_step_reads_it_back(api, world, owner):
    s = world.sample(owner)
    r = _add(api, s.id, type="deposition", date="2026-03-02", notes="first film", location="Lab 1",
             performer=owner.username,
             parameters=json.dumps({"target": "ApiTarget-77", "power": "50", "thickness": 120}))
    assert r.status_code == 200, r.text
    step = r.json()
    assert step["type"] == "Deposition" and step["kind"] == "step" and step["sample"]["id"] == s.id
    assert step["performed_at"] == "2026-03-02" and step["notes"] == "first film" and step["location"] == "Lab 1"
    assert step["parameters"] == {"target": "ApiTarget-77", "power": 50, "thickness": 120}
    assert step["performed_by"]["username"] == owner.username
    assert step["position"] == 0 and step["planned"] is False and step["run"] == []

    # A new dropdown value is remembered, as from the form
    async def options():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ChoiceOption).where(ChoiceOption.value == "ApiTarget-77"))).scalars().all()
    assert len(run(options())) == 1

    got = api.get(f"/api/v1/steps/{step['id']}").json()
    assert got["notes"] == "first film" and got["type_id"] == step["type_id"]
    assert api.get("/api/v1/steps/999999").status_code == 404
    assert api.get(f"/api/v1/analyses/{step['id'] + 100000}").status_code == 404


def test_a_run_on_several_samples_with_shared_files(api, world, owner):
    a, b, c = world.sample(owner), world.sample(owner), world.sample(owner)
    r = api.post(f"/api/v1/samples/{a.id}/analyses", data={"type": "XPS", "also_on": f"{b.id},{c.id}"},
                 files={"files": ("spectrum.txt", b"counts", "text/plain")})
    assert r.status_code == 200, r.text
    entry = r.json()
    assert {e["sample"]["id"] for e in entry["run"]} == {b.id, c.id}
    assert {e["sample"]["id"] for e in entry["saved_on"]} == {a.id, b.id, c.id}
    assert [f["original_name"] for f in entry["files"]] == ["spectrum.txt"]
    other = entry["run"][0]["id"]
    assert [f["original_name"] for f in api.get(f"/api/v1/analyses/{other}").json()["files"]] == ["spectrum.txt"]
    assert _add(api, a.id, "analyses", type="XPS", also_on="x,y").status_code == 400
    assert _add(api, a.id, "analyses", type="XPS", also_on="99999999").status_code == 404


def test_bad_inputs(api, world, owner):
    s = world.sample(owner)
    assert _add(api, 99999999, type="Deposition").status_code == 404
    assert _add(api, s.id).status_code == 400   # no type
    assert _add(api, s.id, type="No such thing").status_code == 400
    for special in ("Cut", "Devices made"):
        r = _add(api, s.id, type=special)
        assert r.status_code == 400 and "/samples/{id}/cut" in r.json()["detail"]
    assert _add(api, s.id, type="Deposition", parameters="{not json").status_code == 400
    assert _add(api, s.id, type="Deposition", parameters="[1, 2]").status_code == 400
    r = _add(api, s.id, type="Deposition", parameters=json.dumps({"nested": {"a": 1}}))
    assert r.status_code == 400 and "nested" in r.json()["detail"]
    assert _add(api, s.id, type="Deposition", date="2 March").status_code == 400
    assert _add(api, s.id, type="Deposition", performer="nobody-here").status_code == 404
    assert _add(api, s.id, type="Deposition", procedure_id="abc").status_code == 400
    assert _add(api, s.id, "analyses", type="XPS", device="D9").status_code == 400

    # A value outside the type's fields is kept, with a warning
    r = _add(api, s.id, type="Deposition", parameters=json.dumps({"colour": "blue"}))
    assert r.status_code == 200 and r.json()["parameters"] == {"colour": "blue"} and r.json()["warnings"]


def test_no_key_no_entries(world, owner):
    s = world.sample(owner)
    assert _api(None).post(f"/api/v1/samples/{s.id}/steps", data={"type": "Deposition"}).status_code == 401


def test_edit_changes_only_what_is_sent_and_the_run_only_when_asked(api, world, owner):
    a, b = world.sample(owner), world.sample(owner)
    first = _add(api, a.id, type="Annealing", notes="old", performed_by="Visitor",
                 parameters=json.dumps({"method": "Furnace", "temperature": 400}), also_on=str(b.id)).json()
    copy_id = first["run"][0]["id"]
    assert first["performed_by"] == {"name": "Visitor"}

    r = api.post(f"/api/v1/steps/{first['id']}", data={"notes": "new"})
    assert r.status_code == 200, r.text
    assert r.json()["notes"] == "new" and r.json()["parameters"] == {"method": "Furnace", "temperature": 400}
    assert r.json()["performed_by"] == {"name": "Visitor"}
    assert _get(ProcessStep, copy_id).notes == "old"   # the other sample's copy as it was

    r = api.post(f"/api/v1/steps/{first['id']}", data={"location": "Furnace room", "apply_to_run": "true"})
    copy = _get(ProcessStep, copy_id)
    assert copy.location == "Furnace room" and copy.notes == "new"   # the whole form goes to the run, as on the page

    # Parameters sent replace them all; the performer can be cleared
    r = api.post(f"/api/v1/steps/{first['id']}", data={"parameters": json.dumps({"method": "RTA", "ramp": 5}),
                                                     "performed_by": ""})
    assert r.json()["parameters"] == {"method": "RTA", "ramp": 5} and r.json()["performed_by"] is None

    # A step can't become a Cut
    assert api.post(f"/api/v1/steps/{first['id']}", data={"type": "Cut"}).status_code == 400
    assert api.post("/api/v1/steps/99999999", data={"notes": "x"}).status_code == 404


def test_join_a_run_later(api, world, owner):
    a, b = world.sample(owner), world.sample(owner)
    entry = _add(api, a.id, "analyses", type="SEM", notes="images").json()
    assert entry["run"] == []
    r = api.post(f"/api/v1/analyses/{entry['id']}", data={"also_on": str(b.id)})
    assert r.status_code == 200, r.text
    (joined,) = r.json()["run"]
    assert joined["sample"]["id"] == b.id and _get(Analysis, joined["id"]).notes == "images"


def test_planned_then_done(api, world, owner):
    s = world.sample(owner)
    entry = _add(api, s.id, type="Cleaning", planned="1").json()
    assert entry["planned"] is True
    r = api.post(f"/api/v1/steps/{entry['id']}/done", data={"date": "2026-05-04"})
    assert r.status_code == 200, r.text
    assert r.json()["planned"] is False and r.json()["performed_at"] == "2026-05-04"
    assert api.post(f"/api/v1/steps/{entry['id']}/done").status_code == 409
    analysis = _add(api, s.id, "analyses", type="AFM", planned="yes").json()
    assert api.post(f"/api/v1/analyses/{analysis['id']}/done").json()["planned"] is False


def test_device_on_an_analysis(api, world, owner):
    s = world.sample(owner)

    async def device():
        async with AsyncSessionLocal() as db:
            d = Device(sample_id=s.id, label="D1")
            db.add(d)
            await db.commit()
            return d.id
    device_id = run(device())
    r = _add(api, s.id, "analyses", type="Hall / 4-probe", device="d1")
    assert r.status_code == 200 and r.json()["device"] == "D1"
    assert _get(Analysis, r.json()["id"]).device_id == device_id
    r = api.post(f"/api/v1/analyses/{r.json()['id']}", data={"device": ""})
    assert r.json()["device"] is None


def test_duplicate_an_analysis(api, world, owner):
    a, b, c = world.sample(owner), world.sample(owner), world.sample(owner)
    src = _add(api, a.id, "analyses", type="Raman", date="2026-01-01", notes="mine", location="Lab 2",
               parameters=json.dumps({"laser_wavelength": 532})).json()
    r = api.post(f"/api/v1/analyses/{src['id']}/duplicate", data={"samples": f"{b.id},{c.id}"})
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["id"] != src["id"] and new["sample"]["id"] == b.id
    assert [e["sample"]["id"] for e in new["run"]] == [c.id]
    assert new["location"] == "Lab 2" and new["parameters"] == src["parameters"]
    assert new["notes"] is None and new["performed_at"] is None   # not its date or notes
    assert api.get(f"/api/v1/analyses/{src['id']}").json()["run"] == []   # a run of their own
    assert api.post(f"/api/v1/analyses/{src['id']}/duplicate", data={"samples": ""}).status_code == 400


def test_delete_an_entry(api, world, owner):
    a, b = world.sample(owner), world.sample(owner)
    entry = _add(api, a.id, "analyses", type="TEM", also_on=str(b.id)).json()
    copy_id = entry["run"][0]["id"]
    r = api.post(f"/api/v1/analyses/{entry['id']}/delete")
    assert r.status_code == 200 and r.json()["deleted"]["type"] == "TEM"
    assert _get(Analysis, entry["id"]) is None and _get(Analysis, copy_id) is not None   # only this sample's
    last = _log("entry_deleted")[-1]
    assert last.target == a.code and "API key “Entries”" in last.detail and "TEM" in last.detail
    assert api.post(f"/api/v1/analyses/{entry['id']}/delete").status_code == 404

    step = _add(api, a.id, type="Etching").json()
    assert api.post(f"/api/v1/steps/{step['id']}/delete").status_code == 200
    assert _get(ProcessStep, step["id"]) is None


def test_a_cut_with_pieces_stays(api, world, owner):
    s = world.sample(owner)

    async def cut():
        async with AsyncSessionLocal() as db:
            cut_type = (await db.execute(select(ProcessStepType).where(ProcessStepType.name == "Cut"))).scalar_one()
            step = ProcessStep(sample_id=s.id, step_type_id=cut_type.id, position=0)
            db.add(step)
            await db.flush()
            db.add(Sample(code=f"{s.code}-A", owner_id=owner.id, cut_step_id=step.id, visibility="personal"))
            await db.commit()
            return step.id
    step_id = run(cut())
    assert api.post(f"/api/v1/steps/{step_id}/delete").status_code == 409
    assert _get(ProcessStep, step_id) is not None
    # Its notes can still be changed, as on its page
    assert api.post(f"/api/v1/steps/{step_id}", data={"notes": "halves"}).json()["notes"] == "halves"


def test_reorder_and_sort_by_date(api, world, owner):
    s = world.sample(owner)
    one = _add(api, s.id, type="Cleaning", date="2026-02-01").json()
    two = _add(api, s.id, "analyses", type="XPS", date="2026-03-01").json()
    three = _add(api, s.id, type="Etching").json()
    order = f"analysis:{two['id']},step:{three['id']},step:{one['id']}"
    r = api.post(f"/api/v1/samples/{s.id}/timeline", data={"order": order})
    assert r.status_code == 200 and r.json()["order"] == order.split(",")
    assert _get(ProcessStep, one["id"]).position == 2

    assert api.post(f"/api/v1/samples/{s.id}/timeline", data={"order": f"step:{one['id']}"}).status_code == 400
    assert api.post(f"/api/v1/samples/{s.id}/timeline", data={"order": "sample:1"}).status_code == 400
    assert api.post("/api/v1/samples/99999999/timeline", data={"order": ""}).status_code == 404

    r = api.post(f"/api/v1/samples/{s.id}/timeline/sort-by-date")
    assert r.json()["order"] == [f"step:{one['id']}", f"step:{three['id']}", f"analysis:{two['id']}"]


def test_files_uploaded_when_editing_stay_on_that_entry(api, world, owner):
    a, b = world.sample(owner), world.sample(owner)
    entry = _add(api, a.id, "analyses", type="XPS", also_on=str(b.id)).json()
    r = api.post(f"/api/v1/analyses/{entry['id']}", files={"photos": ("x.txt", b"x", "text/plain")})
    assert r.status_code == 200 and len(r.json()["files"]) == 1

    async def copies():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Attachment).where(Attachment.entity_type == "analysis",
                                                              Attachment.entity_id == entry["run"][0]["id"]))).all()
    assert run(copies()) == []

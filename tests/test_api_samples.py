"""The admin API's sample routes (backend/routers/api_samples.py): create, edit, cut, devices, hand-overs."""
import pytest
from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import Analysis, ChoiceOption, Device, ProcessStep, ProcessStepType, Sample, SampleShare, User
from backend.choices import FILM_LIST
from backend.lineage import CUT_TYPE_NAME, DEVICES_TYPE_NAME
from tests.loop import run
from tests.test_api import _api, _log, _make_key


@pytest.fixture(scope="module")
def admin(world):
    return world.user("samplesadmin", admin=True)


@pytest.fixture(scope="module")
def api(admin):
    return _api(_make_key(admin, name="Samples"))


def _get(model, id_):
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(model, id_)
    return run(go())


def _steps(sample_id: int) -> list[tuple[str, ProcessStep]]:
    async def go():
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(ProcessStep, ProcessStepType.name).join(ProcessStepType)
                                     .where(ProcessStep.sample_id == sample_id))).all()
            return [(name, step) for step, name in rows]
    return run(go())


def _add_film(value: str):
    async def go():
        async with AsyncSessionLocal() as db:
            db.add(ChoiceOption(list=FILM_LIST, value=value))
            await db.commit()
    run(go())


# ── Create ───────────────────────────────────────────────────────────────────

def test_create_a_thin_film_sample(world, admin, api):
    sub = world.substrate()
    _add_film("ZnOApi")
    r = api.post("/api/v1/samples", data={"label": "first", "substrate": sub.name.upper(), "film_material": " znoapi ",
                                          "tags": "a, b, A", "substrate_dimensions": "1x1 cm", "is_reference": "true"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["code"].startswith(f"{admin.initials}-") and body["owner"]["id"] == admin.id
    assert body["film_material"] == "ZnOApi" and body["substrate_id"] == sub.id and body["tags"] == ["a", "b"]
    assert body["is_reference"] and body["visibility"] == "team" and body["substrate_dimensions"] == "1x1 cm"
    second = api.post("/api/v1/samples", data={"substrate": str(sub.id)}).json()
    assert int(second["code"].split("-")[-1]) == int(body["code"].split("-")[-1]) + 1


def test_create_for_someone_else_a_team_or_a_project(world, admin, api):
    sub, person, project = world.substrate(), world.user("apiowner"), world.project()
    r = api.post("/api/v1/samples", data={"substrate": sub.id, "owner": person.username, "visibility": "personal"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["code"].startswith(person.initials) and body["owner"]["id"] == person.id
    assert body["waiting_for_confirmation_from"] is None and body["visibility"] == "personal"   # an admin's: no confirming

    team = world.team("APT")
    r = api.post("/api/v1/samples", data={"sample_type": "bulk", "substrate": sub.id, "team": team.name,
                                          "external_id": "X-9", "film_material": "dropped"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["owner"] is None and body["owner_team"] == team.name and body["code"].startswith(team.name.upper())
    assert body["external_id"] == "X-9" and body["film_material"] is None   # bulk: no film

    r = api.post("/api/v1/samples", data={"sample_type": "project", "project": project.code.lower(),
                                          "description": "from the partner", "substrate": sub.id})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["code"].startswith(f"{project.code}-") and body["project"]["id"] == project.id
    assert body["substrate"] is None   # a project sample has no substrate


@pytest.mark.parametrize("data, status", [
    ({}, 400),                                               # thin film without a substrate
    ({"sample_type": "weird"}, 400),
    ({"visibility": "secret"}, 400),
    ({"substrate": "no such substrate"}, 404),
    ({"substrate": "999999"}, 404),
    ({"sample_type": "project", "project": "ZZZZZ"}, 404),
    ({"owner": "nobody-here"}, 404),
    ({"owner": "x", "team": "y"}, 400),
])
def test_create_refuses_bad_input(api, data, status):
    assert api.post("/api/v1/samples", data=data).status_code == status


def test_create_project_sample_needs_a_description(world, api):
    r = api.post("/api/v1/samples", data={"sample_type": "project", "project": str(world.project().id)})
    assert r.status_code == 400 and "description" in r.json()["detail"]


def test_create_for_someone_without_initials(world, api):
    sub, person = world.substrate(), world.user("noinitials")

    async def clear():
        async with AsyncSessionLocal() as db:
            (await db.get(User, person.id)).initials = None
            await db.commit()
    run(clear())
    r = api.post("/api/v1/samples", data={"substrate": sub.id, "owner": str(person.id)})
    assert r.status_code == 400 and "initials" in r.json()["detail"]


# ── Edit ─────────────────────────────────────────────────────────────────────

def test_edit_only_what_is_sent(world, admin, api):
    sub, sub2 = world.substrate(), world.substrate()
    made = api.post("/api/v1/samples", data={"substrate": sub.id, "label": "keep", "description": "d",
                                             "film_material": "TiN", "tags": "x, y"}).json()
    r = api.post(f"/api/v1/samples/{made['id']}", data={"substrate": sub2.name, "add_tags": "z, X",
                                                         "remove_tags": "y"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["substrate_id"] == sub2.id and body["label"] == "keep" and body["description"] == "d"
    assert body["film_material"] == "TiN" and body["tags"] == ["x", "z"]
    body = api.post(f"/api/v1/samples/{made['id']}", data={"tags": "only", "label": "", "is_reference": "true"}).json()
    assert body["tags"] == ["only"] and body["label"] is None and body["is_reference"]
    assert api.post(f"/api/v1/samples/{made['id']}", data={"tags": ""}).json()["tags"] == []


def test_edit_visibility_is_logged(world, api):
    sample = world.sample(world.user("visowner"))
    r = api.post(f"/api/v1/samples/{sample.id}", data={"visibility": "public"})
    assert r.status_code == 200 and r.json()["visibility"] == "public"
    entry = [e for e in _log("sample_visibility") if e.target == sample.code][-1]
    assert entry.detail == "personal → public · API key “Samples”"


def test_edit_type_change_and_errors(world, api):
    sub, project = world.substrate(), world.project()
    made = api.post("/api/v1/samples", data={"substrate": sub.id}).json()
    # to a project sample: needs a description; nothing changes when refused
    r = api.post(f"/api/v1/samples/{made['id']}", data={"sample_type": "project", "project": project.code})
    assert r.status_code == 400
    assert _get(Sample, made["id"]).sample_type == "thin_film"
    r = api.post(f"/api/v1/samples/{made['id']}", data={"sample_type": "project", "project": project.code,
                                                        "description": "theirs"})
    assert r.status_code == 200, r.text
    assert r.json()["substrate"] is None and "recode" in r.json()["note"]   # the ID's prefix is the owner's still
    assert api.post(f"/api/v1/samples/{made['id']}", data={"sample_type": "nope"}).status_code == 400
    assert api.post(f"/api/v1/samples/{made['id']}", data={"visibility": "nope"}).status_code == 400
    assert api.post("/api/v1/samples/999999", data={"label": "x"}).status_code == 404


# ── Cut ──────────────────────────────────────────────────────────────────────

def test_cut_into_pieces(world, admin, api):
    owner, other = world.user("cutowner"), world.user("cutother")
    sub = world.substrate()
    parent = world.sample(owner, shared_view=[other], substrate_id=sub.id, tags=["t"], film_material="Al")
    r = api.post(f"/api/v1/samples/{parent.id}/cut", data={
        "piece_labels": ["left", "right"], "piece_dimensions": ["5x5"], "piece_owners": ["", other.username],
        "keep_reference": "true", "reference_label": "ref", "method": "Diamond saw", "notes": "careful",
        "performed_at": "2026-05-02", "cut_by": owner.username})
    assert r.status_code == 200, r.text
    body = r.json()
    pieces = {p["code"]: p for p in body["pieces"]}
    assert set(pieces) == {f"{parent.code}-A", f"{parent.code}-B", f"{parent.code}-REF"}
    a, b, ref = pieces[f"{parent.code}-A"], pieces[f"{parent.code}-B"], pieces[f"{parent.code}-REF"]
    assert a["label"] == "left" and a["substrate_dimensions"] == "5x5" and a["owner"]["id"] == owner.id
    assert b["owner"]["id"] == other.id and b["waiting_for_confirmation_from"] is None   # an admin gave it
    assert ref["is_reference"] and ref["label"] == "ref" and a["tags"] == ["t"] and a["film_material"] == "Al"
    assert all(p["cut_from_step"] == body["cut_step"] for p in pieces.values())
    (name, step), = _steps(parent.id)
    assert name == CUT_TYPE_NAME and step.performer_id == owner.id and step.notes == "careful"
    assert step.parameters == {"method": "Diamond saw", "pieces": 3} and str(step.performed_at) == "2026-05-02"

    # a count of unlabelled pieces; a piece's pieces are numbered
    r = api.post(f"/api/v1/samples/{a['id']}/cut", data={"count": "2"})
    assert [p["code"] for p in r.json()["pieces"]] == [f"{parent.code}-A-1", f"{parent.code}-A-2"]
    assert all(p["owner"]["id"] == admin.id for p in r.json()["pieces"])   # the cutter, by default


@pytest.mark.parametrize("data, status", [
    ({}, 400), ({"count": "51"}, 400), ({"count": "1", "performed_at": "May"}, 400),
    ({"count": "1", "cut_by": "nobody-here"}, 404), ({"piece_owners": ["nobody-here"]}, 404),
])
def test_cut_refuses_bad_input(world, api, data, status):
    sample = world.sample(world.user("cutbad"))
    assert api.post(f"/api/v1/samples/{sample.id}/cut", data=data).status_code == status
    assert _steps(sample.id) == []


def test_cut_unknown_sample(api):
    assert api.post("/api/v1/samples/999999/cut", data={"count": "1"}).status_code == 404


# ── Devices ──────────────────────────────────────────────────────────────────

def test_make_and_delete_devices(world, api):
    sample = world.sample(world.user("devowner"))
    r = api.post(f"/api/v1/samples/{sample.id}/devices", data={"labels": "A1, A2, a1", "notes": "done"})
    assert r.status_code == 200, r.text
    assert [d["label"] for d in r.json()["devices"]] == ["A1", "A2"]
    r = api.post(f"/api/v1/samples/{sample.id}/devices", data={"count": "2", "performed_at": "2026-05-01"})
    assert [d["label"] for d in r.json()["devices"]] == ["D1", "D2"]
    assert [d["label"] for d in r.json()["sample"]["devices"]] == ["A1", "A2", "D1", "D2"]
    assert [name for name, _ in _steps(sample.id)] == [DEVICES_TYPE_NAME, DEVICES_TYPE_NAME]
    assert api.post(f"/api/v1/samples/{sample.id}/devices", data={"labels": "A1"}).status_code == 400   # taken
    assert api.post(f"/api/v1/samples/{sample.id}/devices", data={}).status_code == 400
    assert api.post(f"/api/v1/samples/{sample.id}/devices", data={"count": "1", "performed_at": "x"}).status_code == 400

    device_id = r.json()["devices"][0]["id"]
    entry_id, _ = world.step(sample, "measured", analysis=True)

    async def tie():
        async with AsyncSessionLocal() as db:
            (await db.get(Analysis, entry_id)).device_id = device_id
            await db.commit()
    run(tie())
    r = api.post(f"/api/v1/samples/{sample.id}/devices/{device_id}/delete")
    assert r.status_code == 200 and r.json()["deleted"] == "D1"
    assert _get(Device, device_id) is None and _get(Analysis, entry_id).device_id is None
    entry = _log("device_deleted")[-1]
    assert entry.target == f"{sample.code} D1" and entry.detail == "API key “Samples”"
    other = world.sample(None)
    assert api.post(f"/api/v1/samples/{other.id}/devices/{device_id}/delete").status_code == 404
    keep = r.json()["sample"]["devices"][0]["id"]
    assert api.post(f"/api/v1/samples/{other.id}/devices/{keep}/delete").status_code == 404   # not that sample's


# ── Hand-overs waiting for the key's admin ───────────────────────────────────

def test_confirm_and_decline_a_handover(world, admin, api):
    giver = world.user("apigiver")
    kept = world.sample(admin, requested_by_id=giver.id, shared_edit=[giver])
    back = world.sample(admin, requested_by_id=giver.id, shared_edit=[giver])
    listed = api.get("/api/v1/handovers").json()["samples"]
    assert {s["id"] for s in listed} >= {kept.id, back.id}
    assert next(s for s in listed if s["id"] == kept.id)["given_by"]["id"] == giver.id

    r = api.post(f"/api/v1/samples/{kept.id}/confirm", data={"accept": "true"})
    assert r.status_code == 200 and r.json()["owner"]["id"] == admin.id
    assert r.json()["waiting_for_confirmation_from"] is None

    r = api.post(f"/api/v1/samples/{back.id}/confirm", data={"accept": "false"})
    assert r.status_code == 200 and r.json()["owner"]["id"] == giver.id

    async def shares():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(SampleShare).where(SampleShare.sample_id == back.id))).scalars().all()
    assert run(shares()) == []
    entry = _log("sample_owner")[-1]
    assert entry.target == back.code and entry.subject_user_id == giver.id and "declined" in entry.detail
    assert {s["id"] for s in api.get("/api/v1/handovers").json()["samples"]}.isdisjoint({kept.id, back.id})

    # nothing (left) to answer
    assert api.post(f"/api/v1/samples/{kept.id}/confirm", data={"accept": "true"}).status_code == 409
    theirs = world.sample(world.user("someoneelse"), requested_by_id=giver.id)
    assert api.post(f"/api/v1/samples/{theirs.id}/confirm", data={"accept": "true"}).status_code == 409
    assert api.post("/api/v1/samples/999999/confirm", data={"accept": "true"}).status_code == 404

"""Renaming and merging the values of the shared dropdown lists (backend/list_values.py, Configurations → Dropdown
lists at /admin/lists, and /api/v1/lists)."""
import uuid

import pytest
from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import (ActivityLog, Analysis, AnalysisType, ChoiceOption, ProcessStep, ProcessStepType,
                            Sample)
from tests.loop import run
from tests.test_api import _api, _make_key


@pytest.fixture(scope="module")
def admin(world):
    return world.user("listadmin", admin=True)


def _type(model, name):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(model).where(model.name == name))).scalar_one()
    return run(go())


def _entry(sample, type_name, params, location=None, analysis=False):
    """A step (or analysis) of `type_name` with `params`; its id."""
    kind = _type(AnalysisType if analysis else ProcessStepType, type_name)

    async def go():
        async with AsyncSessionLocal() as db:
            entry = (Analysis(sample_id=sample.id, analysis_type_id=kind.id, parameters=params, position=1,
                              location=location) if analysis else
                     ProcessStep(sample_id=sample.id, step_type_id=kind.id, parameters=params, position=1,
                                 location=location))
            db.add(entry)
            await db.commit()
            return entry.id
    return run(go())


def _get(model, entry_id):
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(model, entry_id)
    return run(go())


def _option(list_name, value=None, **extra):
    """Add a value to a list (or, with no value, read the list's values)."""
    async def go():
        async with AsyncSessionLocal() as db:
            if value is not None:
                db.add(ChoiceOption(list=list_name, value=value, **extra))
                await db.commit()
            return {o.value: o for o in (await db.execute(
                select(ChoiceOption).where(ChoiceOption.list == list_name))).scalars()}
    return run(go())


def _rename(client, list_name, value, new):
    return client.post("/admin/lists/rename", data={"list": list_name, "value": value, "new": new})


def test_a_change_of_case_reaches_every_entry(world, admin):
    tag = uuid.uuid4().hex[:6]
    owner = world.user("lister")
    sample = world.sample(owner)
    _option("machine", f"SentiFet{tag}", location="CTN")
    step = _entry(sample, "Deposition", {"machine": f"SentiFet{tag}", "target": "Ga2O3"})
    typed_low = _entry(sample, "Deposition", {"machine": f"sentifet{tag} "})   # from before spellings were matched
    client = world.client(admin)
    r = _rename(client, "machine", f"SentiFet{tag}", f"SentiFET{tag}")
    assert r.status_code == 303 and r.headers["location"].startswith("/admin/lists?list=machine")
    assert _get(ProcessStep, step).parameters == {"machine": f"SentiFET{tag}", "target": "Ga2O3"}
    assert _get(ProcessStep, typed_low).parameters["machine"] == f"SentiFET{tag}"
    options = _option("machine")
    assert f"SentiFET{tag}" in options and f"SentiFet{tag}" not in options
    assert options[f"SentiFET{tag}"].location == "CTN"               # same option, its place kept
    page = client.get("/admin/lists?list=machine").text
    assert f"SentiFet{tag} passou a SentiFET{tag}: 2 entradas alteradas." in page

    async def logged():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ActivityLog).where(ActivityLog.action == "list_value_renamed")
                                     .order_by(ActivityLog.id.desc()))).scalars().first()
    entry = run(logged())
    assert entry.target == f"machine: SentiFet{tag}" and "renamed to" in entry.detail and "2 entries" in entry.detail


def test_renaming_into_another_value_merges_them(world, admin):
    tag = uuid.uuid4().hex[:6]
    owner = world.user("lister")
    sample = world.sample(owner)
    short, long = f"AnnealSYS{tag}", f"Anneal Sys AS-One 100{tag}"
    _option("annealing_equipment", short, location="CTN", applies_to="RTA")
    _option("annealing_equipment", long)
    a = _entry(sample, "Annealing", {"method": "RTA", "equipment": short, "temperature": 900})
    b = _entry(sample, "Annealing", {"method": "RTA", "equipment": long, "temperature": 1000})
    client = world.client(admin)
    r = _rename(client, "annealing_equipment", short, long.upper())   # any case: takes the spelling already there
    assert r.status_code == 303
    assert _get(ProcessStep, a).parameters["equipment"] == long
    assert _get(ProcessStep, b).parameters["equipment"] == long
    options = _option("annealing_equipment")
    assert short not in options
    assert options[long].location == "CTN" and options[long].applies_to == "RTA"   # filled from the one merged in
    assert f"{short} junto a {long}: 1 entradas alteradas." in client.get("/admin/lists").text


def test_an_xrd_mode_is_renamed_with_its_settings(world, admin):
    tag = uuid.uuid4().hex[:6]
    sample = world.sample(world.user("lister"))
    old, new = f"Theta2Theta{tag}", f"θ-2θ{tag}"
    _option("xrd_mode", old)
    xrd = _entry(sample, "XRD / HRXRD", {"instrument": "XRD", "modes": {old: {"step": 0.02}, "GIXRD": {"step": 0.05}}},
                 analysis=True)
    assert _rename(world.client(admin), "xrd_mode", old, new).status_code == 303
    assert _get(Analysis, xrd).parameters["modes"] == {new: {"step": 0.02}, "GIXRD": {"step": 0.05}}


def test_a_place_is_renamed_on_entries_types_and_equipment(world, admin):
    tag = uuid.uuid4().hex[:6]
    sample = world.sample(world.user("lister"))
    old, new = f"Minho{tag}", f"UMinho{tag}"
    _option("location", old)
    _option("machine", f"Sputter{tag}", location=old)
    step = _entry(sample, "Deposition", {"machine": f"Sputter{tag}"}, location=old)
    assert _rename(world.client(admin), "location", old, new).status_code == 303
    assert _get(ProcessStep, step).location == new
    assert _option("machine")[f"Sputter{tag}"].location == new


def test_film_material_is_renamed_on_samples(world, admin):
    tag = uuid.uuid4().hex[:6]
    sample = world.sample(world.user("lister"), film_material=f"zno{tag}")
    _option("film_material", f"zno{tag}")
    assert _rename(world.client(admin), "film_material", f"zno{tag}", f"ZnO{tag}").status_code == 303

    async def material():
        async with AsyncSessionLocal() as db:
            return (await db.get(Sample, sample.id)).film_material
    assert run(material()) == f"ZnO{tag}"


def test_only_unused_values_come_off_a_list(world, admin):
    tag = uuid.uuid4().hex[:6]
    sample = world.sample(world.user("lister"))
    _option("target", f"Used{tag}")
    _option("target", f"Typo{tag}")
    _entry(sample, "Deposition", {"target": f"Used{tag}"})
    client = world.client(admin)
    client.post("/admin/lists/remove", data={"list": "target", "value": f"Used{tag}"})
    assert f"Used{tag} é usado 1 vezes" in client.get("/admin/lists").text
    client.post("/admin/lists/remove", data={"list": "target", "value": f"Typo{tag}"})
    assert set(_option("target")) & {f"Used{tag}", f"Typo{tag}"} == {f"Used{tag}"}


def test_the_page_shows_the_lists_with_their_fields_and_uses(world, admin):
    tag = uuid.uuid4().hex[:6]
    sample = world.sample(world.user("lister"))
    _option("target", f"Shown{tag}")
    _entry(sample, "Deposition", {"target": f"Shown{tag}"})
    page = world.client(admin).get("/admin/lists?list=target").text
    assert 'id="list-target" open' in page
    assert f"Shown{tag}" in page and "Listas de escolha" in page
    assert world.client(world.user("notadmin")).get("/admin/lists").status_code in (302, 303, 403)


def test_the_api_lists_renames_and_merges(world, admin):
    tag = uuid.uuid4().hex[:6]
    sample = world.sample(world.user("lister"))
    _option("target", f"Ga2o3{tag}")
    _option("target", f"Ga2O3{tag}")
    step = _entry(sample, "Deposition", {"target": f"Ga2o3{tag}"})
    api = _api(_make_key(admin))
    lists = {l["name"]: l for l in api.get("/api/v1/lists").json()["lists"]}
    values = {v["value"]: v for v in lists["target"]["values"]}
    assert values[f"Ga2o3{tag}"]["used"] == 1 and "Target (Deposition)" in lists["target"]["fields"]
    r = api.post("/api/v1/lists/target/rename", data={"value": f"Ga2o3{tag}", "new": f"Ga2O3{tag}"})
    assert r.status_code == 200, r.text
    assert r.json() | {} == {"ok": True, "old": f"Ga2o3{tag}", "new": f"Ga2O3{tag}", "merged": True,
                             "entries": 1, "other_uses": 0}
    assert _get(ProcessStep, step).parameters["target"] == f"Ga2O3{tag}"
    r = api.post("/api/v1/lists/target/rename", data={"value": f"Nothing{tag}", "new": "x"})
    assert r.status_code == 400 and "There is no" in r.json()["detail"]
    assert api.post("/api/v1/lists/target/remove", data={"value": f"Ga2O3{tag}"}).status_code == 400   # used


def test_a_types_default_is_renamed():
    from backend.list_values import _schema_defaults
    schema = [{"key": "pad", "label": "Pad type", "type": "choice", "list": "cmp_pad", "default": "chemomet"},
              {"key": "method", "type": "variant", "options": [
                  {"value": "A", "fields": [{"key": "pad2", "type": "choice", "list": "cmp_pad", "default": "Chemomet"}]}]},
              {"key": "force", "type": "number", "default": 20}]
    out, changed = _schema_defaults(schema, "cmp_pad", "Chemomet", "ChemoMet")
    assert changed and out[0]["default"] == "ChemoMet" and out[1]["options"][0]["fields"][0]["default"] == "ChemoMet"
    assert schema[0]["default"] == "chemomet"           # a copy: the stored schema changes only when assigned
    assert _schema_defaults(schema, "other_list", "Chemomet", "x")[1] is False

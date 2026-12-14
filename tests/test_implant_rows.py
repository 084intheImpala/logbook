"""Ion Implantation's rows: one per implantation of the session, each with its ion, energy and fluence ("table"
fields, backend/params.py; migration 0037)."""
import importlib.util
import json
import re

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select
from starlette.datastructures import MultiDict

from backend.database import AsyncSessionLocal
from backend.models import ProcessStep, ProcessStepType
from backend.params import describe, parse_form, table_rows, table_values, validate_schema
from backend.routers.search import entry_matches, filter_fields
from tests.loop import run

TABLE = {"key": "implants", "label": "Implantations", "type": "table", "fields": [
    {"key": "ion", "label": "Ion", "type": "choice", "list": "ion_species"},
    {"key": "energy", "label": "Energy", "type": "number", "unit": "keV"},
    {"key": "fluence", "label": "Fluence", "type": "number", "unit": "ions/cm²"}]}
SCHEMA = [TABLE, {"key": "tilt_angle", "label": "Tilt angle", "type": "number", "unit": "°"}]


def _rows_form(*rows, **others):
    """The form as the browser sends it: each column's inputs in row order."""
    items = []
    for ion, energy, fluence in rows:
        items += [("p::ion", ion), ("p::energy", energy), ("p::fluence", fluence)]
    return MultiDict(items + [(f"p::{k}", v) for k, v in others.items()])


def test_rows_are_stored_as_columns():
    nitrogen, picked = parse_form(_rows_form(("N", "10", "1e14"), ("N", "20", "2e14"), ("N", "35", "5e14"),
                                             ("", "", "")), SCHEMA)
    assert nitrogen == {"ion": "N", "energy": [10, 20, 35], "fluence": [1e14, 2e14, 5e14]}   # empty row dropped
    assert ("ion_species", "N") in picked
    gold_silver, _ = parse_form(_rows_form(("Au", "160", "5e16"), ("Ag", "110", "5e16"), tilt_angle="7"), SCHEMA)
    assert gold_silver == {"ion": ["Au", "Ag"], "energy": [160, 110], "fluence": 5e16, "tilt_angle": 7}
    one, _ = parse_form(_rows_form(("Ar", "60", "3e16")), SCHEMA)
    assert one == {"ion": "Ar", "energy": 60, "fluence": 3e16}               # one row: as plain fields
    gap, _ = parse_form(_rows_form(("N", "10", "1e14"), ("N", "20", "")), SCHEMA)
    assert gap == {"ion": "N", "energy": [10, 20], "fluence": [1e14, None]}


def test_rows_are_read_back_with_single_values_in_every_row():
    assert table_rows(TABLE, {"ion": "Tb", "energy": [100, 150], "fluence": 1e15}) == [
        {"ion": "Tb", "energy": 100, "fluence": 1e15}, {"ion": "Tb", "energy": 150, "fluence": 1e15}]
    assert table_rows(TABLE, {"ion": "Ar", "energy": 60}) == [{"ion": "Ar", "energy": 60}]
    assert table_rows(TABLE, {"tilt_angle": 7}) == []
    assert table_values(TABLE, table_rows(TABLE, {"ion": ["Au", "Ag"], "energy": [160, 110]})) == \
        {"ion": ["Au", "Ag"], "energy": [160, 110]}


def test_shown_one_box_per_row_or_plain_for_one():
    rows = describe({"ion": ["Au", "Ag"], "energy": [160, 110], "fluence": 5e16, "tilt_angle": 7}, SCHEMA)
    boxes = [r for r in rows if "rows" in r]
    assert [(b["group"], b["label"]) for b in boxes] == [("Implantations", "1"), ("Implantations", "2")]
    assert [s["value"] for s in boxes[1]["rows"]] == ["Ag", "110 keV", "5e+16 ions/cm²"]
    assert {"key": "tilt_angle", "label": "Tilt angle", "value": "7 °", "long": False} in rows
    single = describe({"ion": "Ar", "energy": 60}, SCHEMA)
    assert [r["value"] for r in single] == ["Ar", "60 keV"] and not any("rows" in r for r in single)


def test_found_by_any_row():
    gold_silver = {"ion": ["Au", "Ag"], "energy": [160, 110]}
    assert entry_matches(gold_silver, {"ion": ("eq", "Ag")})
    assert not entry_matches(gold_silver, {"ion": ("eq", "Tb")})
    assert entry_matches(gold_silver, {"energy": ("range", 100, 120)})
    assert {"ion", "energy", "fluence", "tilt_angle"} <= {f["key"] for f in filter_fields(SCHEMA)}


def test_a_table_needs_plain_columns():
    assert validate_schema([TABLE]) is None
    assert "a table needs" in validate_schema([{"key": "t", "type": "table", "fields": []}])
    assert "a table needs" in validate_schema([{"key": "t", "type": "table", "fields": [
        {"key": "m", "type": "modes", "list": "x", "fields": []}]}])


def _implantation():
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ProcessStepType).where(ProcessStepType.name == "Ion Implantation"))).scalar_one()
    return run(go())


def _steps(sample):
    async def go():
        async with AsyncSessionLocal() as db:
            return list((await db.execute(select(ProcessStep).where(ProcessStep.sample_id == sample.id)
                                          .order_by(ProcessStep.id))).scalars())
    return run(go())


def test_one_session_from_the_form(world):
    kind = _implantation()
    assert [f["key"] for f in kind.parameter_schema if f.get("type") == "table"] == ["implants"]
    owner = world.user("implanter")
    sample = world.sample(owner)
    client = world.client(owner)
    blank = client.get(f"/samples/{sample.id}/steps/new").text
    assert "Implantações" in blank and "Acrescentar uma linha" in blank and 'class="row-template"' in blank
    form = _rows_form(("N", "10", "1e14"), ("N", "20", "2e14"), ("N", "35", "5e14"), tilt_angle="10")
    data = {"type_id": str(kind.id)} | {k: form.getlist(k) for k in form}   # repeated names, in row order
    assert client.post(f"/samples/{sample.id}/steps/new", data=data).status_code == 303
    [step] = _steps(sample)
    assert step.parameters == {"ion": "N", "energy": [10, 20, 35], "fluence": [1e14, 2e14, 5e14], "tilt_angle": 10}
    page = client.get(f"/samples/{sample.id}").text
    assert page.count("Implantações: ") == 3 and "35 keV" in page and "5e+14 ions/cm²" in page
    edit = client.get(f"/samples/{sample.id}/steps/{step.id}/edit").text
    rows = edit[edit.index('class="table-rows"'):edit.index('class="row-template"')]
    assert rows.count('<tr class="table-row') == 3
    assert re.findall(r'name="p::energy"[^>]*value="([^"]*)"', rows) == ["10", "20", "35"]


def test_an_old_entry_with_several_energies_opens_as_rows(world):
    kind = _implantation()
    owner = world.user("implanter")
    sample = world.sample(owner)

    async def add():
        async with AsyncSessionLocal() as db:
            db.add(ProcessStep(sample_id=sample.id, step_type_id=kind.id, position=1,
                               parameters={"ion": "Tb", "energy": [100, 150], "fluence": 1e15}))
            await db.commit()
    run(add())
    [step] = _steps(sample)
    edit = world.client(owner).get(f"/samples/{sample.id}/steps/{step.id}/edit").text
    rows = edit[edit.index('class="table-rows"'):edit.index('class="row-template"')]
    assert re.findall(r'name="p::energy"[^>]*value="([^"]*)"', rows) == ["100", "150"]
    assert rows.count('<option value="Tb" selected') == 2


def test_imported_as_rows_or_columns():
    from backend.sample_import import Checker, Report
    schema = _implantation().parameter_schema
    report = Report()
    check = Checker(report)
    as_rows, picked = check.params("here", {"implants": [{"ion": "Au", "energy": 160, "fluence": 5e16},
                                                         {"ion": "Ag", "energy": "110", "fluence": 5e16}],
                                            "tilt_angle": 7}, schema)
    assert as_rows == {"ion": ["Au", "Ag"], "energy": [160, 110], "fluence": 5e16, "tilt_angle": 7}
    assert ("ion_species", "Ag") in picked
    as_columns, _ = check.params("here", {"ion": "N", "energy": [10, 20, 35], "fluence": [1e14, 2e14, 5e14]}, schema)
    assert as_columns == {"ion": "N", "energy": [10, 20, 35], "fluence": [1e14, 2e14, 5e14]}
    assert check.params("here", {"ion": "Ar", "energy": 60}, schema)[0] == {"ion": "Ar", "energy": 60}
    assert not report.errors and not report.warnings
    check.params("here", {"energy": [10, 20], "fluence": [1e14, 2e14, 5e14]}, schema)
    assert any("different numbers of rows" in w for w in report.warnings)


def test_a_renamed_ion_changes_in_every_row(world):
    from backend.list_values import _rewrite
    out, changed = _rewrite({"ion": ["Au", "ag"], "energy": [160, 110]}, SCHEMA, "ion_species", "Ag", "Ag⁺")
    assert changed and out["ion"] == ["Au", "Ag⁺"]


def test_the_migration_puts_the_beam_fields_in_rows_and_back():
    spec = importlib.util.spec_from_file_location("migration_0037", "backend/migrations/versions/0037_implantation_rows.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    schema = [{"key": "equipment", "type": "choice", "list": "ion_implantation_equipment", "located": True},
              {"key": "ion", "label": "Ion", "type": "choice", "list": "ion_species"},
              {"key": "energy", "label": "Energy", "type": "number", "unit": "keV", "multiple": True,
               "placeholder": "e.g. 100, or 100 + 150"},
              {"key": "fluence", "label": "Fluence", "type": "number", "unit": "ions/cm²"},
              {"key": "flux", "type": "number"},
              {"key": "tilt_angle", "type": "number"},
              {"key": "beam_current", "type": "number"},
              {"key": "admins_own", "type": "text"}]
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE process_step_types (id INTEGER PRIMARY KEY, name TEXT, parameter_schema JSON)"))
        conn.execute(sa.text("INSERT INTO process_step_types VALUES (1, 'Ion Implantation', :s)"), {"s": json.dumps(schema)})

        def stored():
            return json.loads(conn.execute(sa.text("SELECT parameter_schema FROM process_step_types")).scalar_one())
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            after = stored()
            assert [f["key"] for f in after] == ["equipment", "implants", "tilt_angle", "admins_own"]
            table = after[1]
            assert table["type"] == "table" and [c["key"] for c in table["fields"]] == \
                ["ion", "energy", "fluence", "flux", "beam_current"]
            assert "multiple" not in table["fields"][1] and "placeholder" not in table["fields"][1]
            assert validate_schema(after) is None
            migration.upgrade()                                   # twice: nothing more happens
            assert stored() == after
            migration.downgrade()
            assert [f["key"] for f in stored()] == ["equipment", "ion", "energy", "fluence", "flux", "beam_current",
                                                     "tilt_angle", "admins_own"]


def test_the_api_takes_rows(world):
    from tests.test_api import _api, _make_key
    admin = world.user("rowsadmin", admin=True)
    sample = world.sample(admin)
    api = _api(_make_key(admin))
    r = api.post(f"/api/v1/samples/{sample.id}/steps", data={"type": "Ion Implantation", "parameters": json.dumps(
        {"implants": [{"ion": "Au", "energy": 160, "fluence": 5e16}, {"ion": "Ag", "energy": 110, "fluence": 5e16}]})})
    assert r.status_code == 200, r.text
    assert r.json()["parameters"] == {"ion": ["Au", "Ag"], "energy": [160, 110], "fluence": 5e16}

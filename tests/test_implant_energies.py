"""Several energies on one Ion Implantation ("multiple" number fields, backend/params.py; migration 0036)."""
import json

from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import ProcessStep, ProcessStepType
from backend.params import flatten, format_value, number_values, parse_form
from backend.routers.search import entry_matches
from tests.loop import run

ENERGY = {"key": "energy", "label": "Energy", "type": "number", "unit": "keV", "multiple": True}


def test_several_values_are_read_from_plus_or_semicolon():
    assert number_values("100 + 150") == [100, 150]
    assert number_values("100;150") == [100, 150]
    assert number_values("100") == 100                         # one value stays a number
    assert number_values("1e+15") == 1e15                      # the + of an exponent isn't a separator
    assert number_values("1,5 + 2") == [1.5, 2]                # decimal comma
    assert number_values([100, 150]) == [100, 150]
    assert parse_form({"p::energy": "100 + 150"}, [ENERGY])[0] == {"energy": [100, 150]}
    plain = {"key": "fluence", "type": "number"}
    assert parse_form({"p::fluence": "1e+15"}, [plain])[0] == {"fluence": 1e15}   # other numbers unchanged


def test_shown_as_a_sum_and_found_by_any_value():
    assert format_value([100, 150], "keV") == "100 + 150 keV"
    assert flatten({"energy": [100, 150.5]}) == {"energy": "100 + 150.5"}
    assert entry_matches({"energy": [100, 150]}, {"energy": ("range", 140, 160)})
    assert not entry_matches({"energy": [100, 150]}, {"energy": ("range", 200, None)})
    assert entry_matches({"energy": [100, 150]}, {"energy": ("eq", "100 + 150")})


def _implantation_type():
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ProcessStepType).where(ProcessStepType.name == "Ion Implantation"))).scalar_one()
    return run(go())


def test_one_implantation_with_two_energies_from_the_form(world):
    kind = _implantation_type()
    energy = next(f for f in kind.parameter_schema if f["key"] == "energy")
    assert energy.get("multiple") is True
    owner = world.user("implanter")
    sample = world.sample(owner)
    client = world.client(owner)
    r = client.post(f"/samples/{sample.id}/steps/new", data={
        "type_id": kind.id, "p::ion": "Tb", "p::energy": "100 + 150", "p::fluence": "1e15", "p::tilt_angle": "0"})
    assert r.status_code == 303, r.text

    async def stored():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ProcessStep).where(ProcessStep.sample_id == sample.id))).scalar_one()
    step = run(stored())
    assert step.parameters["energy"] == [100, 150] and step.parameters["fluence"] == 1e15
    page = client.get(f"/samples/{sample.id}").text
    assert "100 + 150 keV" in page
    form = client.get(f"/samples/{sample.id}/steps/{step.id}/edit").text
    assert 'value="100 + 150"' in form
    assert "ex.: 100, ou 100 + 150" in client.get(f"/samples/{sample.id}/steps/new").text


def test_imported_as_a_list_or_a_sum(world):
    from backend.sample_import import Checker, Report
    schema = _implantation_type().parameter_schema
    report = Report()
    probe = Checker(report)
    for given in ([100, 150], "100 + 150"):
        out, _ = probe.params("here", {"energy": given, "fluence": 1e15}, schema)
        assert out["energy"] == [100, 150] and out["fluence"] == 1e15
    assert probe.params("here", {"energy": 150}, schema)[0]["energy"] == 150
    assert not report.warnings and not report.errors


def test_the_migration_makes_energy_multiple_and_back():
    import importlib.util

    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    spec = importlib.util.spec_from_file_location("migration_0036",
                                                  "backend/migrations/versions/0036_implantation_energies.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    schema = [{"key": "ion", "type": "choice", "list": "ion_species"},
              {"key": "energy", "label": "Energy", "type": "number", "unit": "keV"},
              {"key": "notes_by_admin", "type": "text"}]       # an admin's own field stays
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE process_step_types (id INTEGER PRIMARY KEY, name TEXT, parameter_schema JSON)"))
        conn.execute(sa.text("INSERT INTO process_step_types VALUES (1, 'Ion Implantation', :s), (2, 'Annealing', :s)"),
                     {"s": json.dumps(schema)})

        def stored(type_id):
            return json.loads(conn.execute(sa.text(f"SELECT parameter_schema FROM process_step_types WHERE id = {type_id}"))
                              .scalar_one())
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            energy = stored(1)[1]
            assert energy["multiple"] is True and energy["placeholder"] == "e.g. 100, or 100 + 150"
            assert stored(1)[2] == schema[2] and stored(2) == schema    # other fields and types untouched
            migration.downgrade()
            assert stored(1) == schema

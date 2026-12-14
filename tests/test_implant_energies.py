"""Several values in one number field ("multiple", backend/params.py; migration 0036). Ion Implantation itself now
has rows instead (tests/test_implant_rows.py, migration 0037)."""
import json

from backend.params import flatten, format_value, number_values, parse_form
from backend.routers.search import entry_matches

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

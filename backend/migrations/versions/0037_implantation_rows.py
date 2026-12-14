"""Ion Implantation: one row per implantation of the session (ion, energy, fluence, flux, beam current)

Revision ID: 0037
Revises: 0036

The type's ion, energy, fluence, flux and beam current go into a "table" field,
"Implantations" (backend/params.py): one row each, in the order they were done,
e.g. N at 10, 20 and 35 keV with their own fluences, or Au then Ag. Tilt and
temperature stay one value for the step. The columns keep their keys and are
stored side by side as before, so existing entries are one-row tables as they
are, and 0036's lists of energies are rows too. Energy loses 0036's "multiple"
(the rows do that now). The stored schema is edited in place, so an admin's
other changes to the type are kept.
"""
from alembic import op
import sqlalchemy as sa

revision = '0037'
down_revision = '0036'
branch_labels = None
depends_on = None

step_types = sa.table("process_step_types", sa.column("id", sa.Integer), sa.column("name", sa.String),
                      sa.column("parameter_schema", sa.JSON))
COLUMNS = ("ion", "energy", "fluence", "flux", "beam_current")
TABLE = {"key": "implants", "label": "Implantations", "type": "table"}


def upgrade() -> None:
    conn = op.get_bind()
    for row in conn.execute(sa.select(step_types.c.id, step_types.c.parameter_schema)
                            .where(step_types.c.name == "Ion Implantation")):
        schema = [dict(f) for f in row.parameter_schema or []]
        if any(f.get("type") == "table" for f in schema):
            continue
        columns = [f for f in schema if f.get("key") in COLUMNS]
        if not columns:
            continue
        for f in columns:
            f.pop("multiple", None)
            if f.get("key") == "energy" and f.get("placeholder") == "e.g. 100, or 100 + 150":
                f.pop("placeholder")
        at = schema.index(columns[0])
        rest = [f for f in schema if f.get("key") not in COLUMNS]
        schema = rest[:at] + [TABLE | {"fields": columns}] + rest[at:]
        conn.execute(step_types.update().where(step_types.c.id == row.id).values(parameter_schema=schema))


def downgrade() -> None:
    conn = op.get_bind()
    for row in conn.execute(sa.select(step_types.c.id, step_types.c.parameter_schema)
                            .where(step_types.c.name == "Ion Implantation")):
        schema = []
        for f in row.parameter_schema or []:
            schema += (f.get("fields") or []) if f.get("type") == "table" and f.get("key") == "implants" else [f]
        conn.execute(step_types.update().where(step_types.c.id == row.id).values(parameter_schema=schema))

"""Ion Implantation: several energies in one step (100 + 150 keV)

Revision ID: 0036
Revises: 0035

The Energy field becomes a "multiple" number field (backend/params.py): it takes
several values joined by "+" or ";", stored as a list when there are more than
one. The stored schema is edited in place (seed.py only adds missing types), so
an admin's other changes to the type are kept. Existing entries keep their single
number, which is still a valid value.
"""
from alembic import op
import sqlalchemy as sa

revision = '0036'
down_revision = '0035'
branch_labels = None
depends_on = None

step_types = sa.table("process_step_types", sa.column("id", sa.Integer), sa.column("name", sa.String),
                      sa.column("parameter_schema", sa.JSON))
PLACEHOLDER = "e.g. 100, or 100 + 150"


def _set(multiple: bool) -> None:
    conn = op.get_bind()
    for row in conn.execute(sa.select(step_types.c.id, step_types.c.parameter_schema)
                            .where(step_types.c.name == "Ion Implantation")):
        schema = [dict(f) for f in row.parameter_schema or []]
        for f in schema:
            if f.get("key") == "energy" and f.get("type") == "number":
                if multiple:
                    f["multiple"] = True
                    f.setdefault("placeholder", PLACEHOLDER)
                else:
                    f.pop("multiple", None)
                    if f.get("placeholder") == PLACEHOLDER:
                        f.pop("placeholder")
        conn.execute(step_types.update().where(step_types.c.id == row.id).values(parameter_schema=schema))


def upgrade() -> None:
    _set(True)


def downgrade() -> None:
    _set(False)

"""Boxes in the substrate library: every bulk set is a box of one kind of substrate

Revision ID: 0047
Revises: 0046

bulk_sets.substrate_id: the library kind the box holds (Catalogue → Substrates lists each kind with its boxes).
The box keeps its own specs (doping in the material, orientation, size…). A piece taken out of a box gets the
box's kind as its substrate, so the existing pieces get it too.

Some materials become one general kind each (MERGES): Ga2O3 ("Gallium oxide"), sapphire ("Sapphire"), amorphous
SiO2 ("Fused silica": fused silica and quartz glass) and crystalline quartz ("Quartz"). The library's entries of that
material are merged into it (an entry already called so is kept, a new one made otherwise): the samples on them
move to it, with the entry they were on and its specs written at the end of their description, so nothing is lost;
their files follow. The general kind keeps no specs of its own (those are on its boxes). Every bulk set of that
material becomes a box of it. Si/SiO2 wafers (an oxide on silicon) are left alone.
"""
from alembic import op
import sqlalchemy as sa

revision = '0047'
down_revision = '0046'
branch_labels = None
depends_on = None

POLISHED = {"single": "single-side polished", "double": "double-side polished", "none": "not polished"}


def _flat(text) -> str:
    return "".join(str(text or "").lower().split())


# (the general kind's name, its material, does a library entry or a bulk set (name, material) belong to it?)
def _quartz(name, material) -> bool:
    """Crystalline quartz (not quartz glass)."""
    return ("quartz" in _flat(name) and "glass" not in _flat(name)) or _flat(material) in ("quartz", "sio2(crystalline)")


def _silica(name, material) -> bool:
    """Amorphous SiO2: fused silica, quartz glass (not Si/SiO2, an oxide on silicon)."""
    return not _quartz(name, material) and (
        _flat(material) in ("sio2", "sio2(amorphous)", "fusedsilica") or "fusedsilica" in _flat(name)
        or "quartzglass" in _flat(name))


MERGES = [
    ("Gallium oxide", "Ga2O3", lambda name, material: "ga2o3" in _flat(material)),
    ("Sapphire", "Al2O3", lambda name, material: "al2o3" in _flat(material) or "sapphire" in _flat(name)),
    ("Fused silica", "SiO2 (amorphous)", _silica),
    ("Quartz", "SiO2 (crystalline)", _quartz),
]


def _note(entry) -> str:
    """What the sample's old library entry said: its name and specs, for its description."""
    specs = [entry.orientation if entry.orientation and entry.orientation not in entry.name else None,
             f"{entry.thickness_um:g} µm" if entry.thickness_um else None, POLISHED.get(entry.polishing),
             entry.size, entry.supplier, f"batch {entry.batch_no}" if entry.batch_no else None]
    specs = [x for x in specs if x]
    return f"Substrate: {entry.name}" + (f" ({'; '.join(specs)})" if specs else "")


def _merge(conn, name: str, material: str, belongs) -> None:
    entries = [e for e in conn.execute(sa.text(
        "SELECT id, name, material, orientation, thickness_um, polishing, size, supplier, batch_no "
        "FROM substrates ORDER BY id")).all() if belongs(e.name, e.material)]
    sets = [b.id for b in conn.execute(sa.text("SELECT id, code, material FROM bulk_sets")).all()
            if belongs(b.code, b.material)]
    if not entries and not sets:
        return
    general = next((e for e in entries if e.name.strip().lower() == name.lower()), None)
    if general is not None:
        general_id = general.id
        note = _note(general)
        if note != f"Substrate: {general.name}":   # its own specs go to its samples: the boxes have them now
            for sample_id, description in conn.execute(sa.text(
                    "SELECT id, description FROM samples WHERE substrate_id = :id"), {"id": general_id}).all():
                conn.execute(sa.text("UPDATE samples SET description = :d WHERE id = :id"),
                             {"id": sample_id, "d": f"{description.rstrip()}\n{note}" if description and description.strip() else note})
        conn.execute(sa.text("UPDATE substrates SET name = :name, material = :material, orientation = NULL, thickness_um = NULL, "
                             "polishing = NULL, size = NULL, supplier = NULL, batch_no = NULL WHERE id = :id"),
                     {"name": name, "material": material, "id": general_id})
    else:
        general_id = conn.execute(sa.text("INSERT INTO substrates (name, material) VALUES (:name, :material) RETURNING id"),
                                  {"name": name, "material": material}).scalar()
    for other in entries:
        if other.id == general_id:
            continue
        note = _note(other)
        for sample_id, description in conn.execute(sa.text(
                "SELECT id, description FROM samples WHERE substrate_id = :id"), {"id": other.id}).all():
            conn.execute(sa.text("UPDATE samples SET substrate_id = :general, description = :d WHERE id = :id"),
                         {"general": general_id, "id": sample_id,
                          "d": f"{description.rstrip()}\n{note}" if description and description.strip() else note})
        conn.execute(sa.text("UPDATE attachments SET entity_id = :general WHERE entity_type = 'substrate' AND entity_id = :id"),
                     {"general": general_id, "id": other.id})
        conn.execute(sa.text("UPDATE bulk_sets SET substrate_id = :general WHERE substrate_id = :id"),
                     {"general": general_id, "id": other.id})
        conn.execute(sa.text("DELETE FROM substrates WHERE id = :id"), {"id": other.id})
    for set_id in sets:
        conn.execute(sa.text("UPDATE bulk_sets SET substrate_id = :general WHERE id = :id"), {"general": general_id, "id": set_id})


def upgrade() -> None:
    with op.batch_alter_table('bulk_sets') as batch:
        batch.add_column(sa.Column('substrate_id', sa.Integer, nullable=True))
        batch.create_foreign_key('fk_bulk_sets_substrate_id', 'substrates', ['substrate_id'], ['id'], ondelete='RESTRICT')
        batch.create_index('ix_bulk_sets_substrate_id', ['substrate_id'])
    conn = op.get_bind()
    for name, material, belongs in MERGES:
        _merge(conn, name, material, belongs)
    # a box's pieces are on the box's kind
    conn.execute(sa.text(
        "UPDATE samples SET substrate_id = (SELECT b.substrate_id FROM bulk_sets b WHERE b.id = samples.bulk_set_id) "
        "WHERE bulk_set_id IS NOT NULL AND substrate_id IS NULL"))


def downgrade() -> None:
    # the merged library entries are not split again
    with op.batch_alter_table('bulk_sets') as batch:
        batch.drop_index('ix_bulk_sets_substrate_id')
        batch.drop_constraint('fk_bulk_sets_substrate_id', type_='foreignkey')
        batch.drop_column('substrate_id')

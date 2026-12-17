"""Boxes in the substrate library (backend/bulk_sets.py): each box holds one kind of substrate, is listed under it on
Catalogue → Substrates, and a piece taken out is a bulk sample or, to grow a film on, a thin-film sample with its
owner's usual ID. Also migration 0047, which makes Ga2O3 one kind and the existing sets its boxes."""
import itertools
from datetime import date

import sqlalchemy as sa
from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import BulkSet, Sample, Substrate
from tests.loop import run
from tests.test_api import _api, _make_key

_n = itertools.count(1)


def code():
    return f"BX-{next(_n):02d}-K"


def kind(name="MgO (100)", material="MgO") -> Substrate:
    async def make():
        async with AsyncSessionLocal() as db:
            sub = Substrate(name=f"{name} {next(_n)}", material=material)
            db.add(sub)
            await db.commit()
            return sub
    return run(make())


def box(team, substrate=None, n=5, **extra) -> BulkSet:
    async def make():
        async with AsyncSessionLocal() as db:
            s = BulkSet(code=code(), material="MgO", initial_count=n, team_id=team.id,
                        substrate_id=substrate.id if substrate else None, **extra)
            db.add(s)
            await db.commit()
            return s
    return run(make())


def pieces(b):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Sample).where(Sample.bulk_set_id == b.id)
                                     .order_by(Sample.bulk_piece_no))).scalars().all()
    return run(go())


def test_a_box_is_listed_under_its_substrate(world):
    member = world.user("box-list")
    team = world.team("WBSb", members=[member])
    c = world.client(member)
    sub = kind()
    r = c.get(f"/bulk-sets/new?substrate={sub.id}")
    assert f'<option value="{sub.id}" selected>' in r.text
    the_code = code()
    # no material: the substrate's
    r = c.post("/bulk-sets/new", data={"code": the_code, "substrate_id": str(sub.id), "material": "",
                                       "initial_count": "5", "team_id": str(team.id)})
    assert r.status_code == 303, r.text
    made = run(_by_code(the_code))
    assert made.substrate_id == sub.id and made.material == "MgO"
    page = c.get("/substrates/").text
    row = page[page.index(f'id="boxes-{sub.id}"'):]
    assert the_code in row.split("</table>")[0]
    # a kind's boxes start closed; the filter and Open all / Close all are above the table
    assert f'id="boxes-{sub.id}" class="kind-boxes hidden"' in page
    assert 'id="substrate-filter"' in page and 'id="substrate-stock"' in page and 'id="boxes-open-all"' in page
    assert f"/bulk-sets/new?substrate={sub.id}" in page
    assert the_code in c.get(f"/substrates/{sub.id}").text
    # the old list and its tab are gone: the boxes are on the Substrates tab
    r = c.get("/bulk-sets/")
    assert r.status_code == 303 and r.headers["location"] == "/substrates/#boxes"
    assert 'href="/bulk-sets/"' not in page
    # a substrate with boxes can't be deleted
    admin = world.user("box-adm", admin=True)
    a = world.client(admin)
    a.post(f"/substrates/{sub.id}/delete")
    assert run(_get(Substrate, sub.id)) is not None


def test_a_box_without_a_substrate_is_listed_apart(world):
    member = world.user("box-loose")
    team = world.team("WBSc", members=[member])
    b = box(team)
    page = world.client(member).get("/substrates/").text
    assert 'id="boxes-unsorted"' in page and b.code in page[page.index('id="boxes-unsorted"'):]


def test_pieces_taken_to_grow_films_on_get_their_owners_ids(world):
    member = world.user("box-film")
    team = world.team("WBSd", members=[member])
    sub = kind()
    b = box(team, sub, n=4, size="10×10 mm")
    c = world.client(member)
    assert 'name="as" value="film"' in c.get(f"/bulk-sets/{b.id}").text
    r = c.post(f"/bulk-sets/{b.id}/take", data={"count": "2", "owner": str(member.id), "as": "film"})
    assert r.status_code == 303
    made = pieces(b)
    year = date.today().year
    assert [p.code for p in made] == [f"{member.initials}-{year}-001", f"{member.initials}-{year}-002"]
    assert all(p.sample_type == "thin_film" and p.substrate_id == sub.id and p.owner_id == member.id
               and p.substrate_dimensions == "10×10 mm" for p in made)
    assert [p.bulk_piece_no for p in made] == [1, 2]
    # bulk pieces go on from the lowest free number, on the same substrate
    c.post(f"/bulk-sets/{b.id}/take", data={"count": "1", "owner": str(member.id), "as": "bulk"})
    bulk = [p for p in pieces(b) if p.sample_type == "bulk"]
    assert [p.code for p in bulk] == [f"{b.code}-3"] and bulk[0].substrate_id == sub.id
    page = c.get(f"/samples/{made[0].id}").text
    assert b.code in page and sub.name in page
    # an unused thin-film piece put back is deleted, as a bulk one; its number is free again
    c.post(f"/bulk-sets/pieces/{made[0].id}/put-back")
    assert run(_get(Sample, made[0].id)) is None
    assert [p.bulk_piece_no for p in pieces(b)] == [2, 3]


def test_no_thin_film_piece_from_a_box_without_a_substrate(world):
    member = world.user("box-nofilm")
    team = world.team("WBSe", members=[member])
    b = box(team)
    c = world.client(member)
    assert 'value="film" disabled' in c.get(f"/bulk-sets/{b.id}").text
    c.post(f"/bulk-sets/{b.id}/take", data={"count": "1", "owner": str(member.id), "as": "film"})
    assert pieces(b) == []
    assert "Escolha primeiro que substrato" in c.get(f"/bulk-sets/{b.id}").text


def test_the_api_gives_a_box_its_substrate_and_takes_pieces_for_films(world):
    member = world.user("box-api")
    team = world.team("WBSf", members=[member])
    sub = kind()
    c = _api(_make_key(member, name="Boxes"))
    r = c.post("/api/v1/bulk-sets", data={"code": code(), "substrate": sub.name, "initial_count": "3", "team": team.name})
    assert r.status_code == 200, r.text
    made = r.json()
    assert made["substrate"] == sub.name and made["material"] == "MgO"
    assert c.post("/api/v1/bulk-sets", data={"code": code(), "substrate": "No such kind", "material": "X",
                                             "initial_count": "1"}).status_code == 404
    r = c.post(f"/api/v1/bulk-sets/{made['id']}/take", data={"count": "1", "as": "film"})
    assert r.status_code == 200, r.text
    [piece] = r.json()["pieces"]
    assert piece["sample_type"] == "thin_film" and piece["piece"] == 1 and piece["code"].startswith(member.initials)
    listed = next(s for s in c.get("/api/v1/bulk-sets").json()["bulk_sets"] if s["id"] == made["id"])
    assert listed["substrate"] == sub.name and listed["in_box"] == 2
    record = c.get(f"/api/v1/bulk-sets/{made['id']}").json()
    assert record["pieces"][0]["sample_type"] == "thin_film"


def test_migration_0047_makes_ga2o3_and_sapphire_one_kind_each(tmp_path):
    """On a database as it was before 0047: the Ga2O3 entries are merged into "Gallium oxide" and the sapphire
    ones into a new "Sapphire"; their samples and files follow (with the old entry and its specs in the
    description), and every set of those materials becomes a box of it. Other entries are left alone."""
    import importlib
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from backend.models import Base

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)) as op:   # the table as it was before 0047
            with op.batch_alter_table("bulk_sets") as batch:
                batch.drop_index("ix_bulk_sets_substrate_id")
                batch.drop_column("substrate_id")
        conn.execute(sa.text("INSERT INTO substrates (id, name, material) VALUES (1, 'Sapphire wafer', 'Al2O3'), (2, 'Silicon', 'Si'), "
                             "(3, 'Fused Silica', 'SiO2'), (5, 'Quartz Glass', 'SiO2'), (12, 'Si/SiO2 2in', 'Si/SiO2 (290nm)'), "
                             "(4, 'Gallium oxide', 'Ga2O3'), (10, 'Gallium oxide (010)', 'Ga2O3'), (11, 'Gallium oxide (-201)', 'Ga2O3')"))
        conn.execute(sa.text("UPDATE substrates SET orientation = '010' WHERE id = 10"))
        conn.execute(sa.text("UPDATE substrates SET thickness_um = 600 WHERE id = 3"))
        conn.execute(sa.text("UPDATE substrates SET orientation = 'amorphous', polishing = 'double', size = :size WHERE id = 5"),
                     {"size": "2''"})
        conn.execute(sa.text("UPDATE substrates SET polishing = 'single' WHERE id = 4"))
        conn.execute(sa.text("UPDATE substrates SET orientation = 'c-plane, 1000', thickness_um = 650, polishing = 'single', "
                             "size = '100 mm diameter', supplier = 'Siegert Wafer' WHERE id = 1"))
        conn.execute(sa.text("INSERT INTO samples (id, code, sample_type, substrate_id, description, visibility) VALUES "
                             "(1, 'A-1', 'thin_film', 1, NULL, 'team'), (5, 'S-1', 'thin_film', 2, NULL, 'team'), (6, 'F-1', 'thin_film', 3, NULL, 'team'), "
                             "(7, 'Q-1', 'thin_film', 5, 'on glass', 'team'), (8, 'W-1', 'thin_film', 12, NULL, 'team'), (9, 'G-1', 'bulk', 4, NULL, 'team'), (2, 'A-2', 'thin_film', 10, 'old notes', 'team'), "
                             "(3, 'A-3', 'bulk', 11, NULL, 'team'), (4, 'EF-1', 'bulk', NULL, NULL, 'team')"))
        conn.execute(sa.text("INSERT INTO bulk_sets (id, code, material, initial_count) VALUES "
                             "(1, 'EF', 'β-Ga2O3 (Fe-doped)', 8), (2, 'LN', 'LiNbO3', 3), (3, 'AL', 'Al2O3 (1-102)', 7)"))
        conn.execute(sa.text("UPDATE samples SET bulk_set_id = 1, bulk_piece_no = 1 WHERE id = 4"))
        conn.execute(sa.text("INSERT INTO attachments (entity_type, entity_id, stored_filename, original_filename, file_size) "
                             "VALUES ('substrate', 10, 'x', 'spec.pdf', 1)"))
        migration = importlib.import_module("backend.migrations.versions.0047_substrate_boxes")
        ctx = MigrationContext.configure(conn, opts={"render_as_batch": True})
        with Operations.context(ctx):
            migration.upgrade()
        substrates = conn.execute(sa.text("SELECT id, name, material FROM substrates ORDER BY id")).all()
        sapphire = substrates[-1].id
        assert [tuple(s) for s in substrates] == [(2, "Silicon", "Si"), (3, "Fused silica", "SiO2 (amorphous)"),
                                                  (4, "Gallium oxide", "Ga2O3"), (12, "Si/SiO2 2in", "Si/SiO2 (290nm)"),
                                                  (sapphire, "Sapphire", "Al2O3")]
        assert conn.execute(sa.text("SELECT thickness_um, polishing FROM substrates WHERE id IN (3, 4)")).all() == [(None, None)] * 2
        samples = {s.id: s for s in conn.execute(sa.text("SELECT id, substrate_id, description FROM samples")).all()}
        assert samples[1].substrate_id == sapphire and samples[1].description == (
            "Substrate: Sapphire wafer (c-plane, 1000; 650 µm; single-side polished; 100 mm diameter; Siegert Wafer)")
        assert samples[5].substrate_id == 2 and samples[5].description is None
        assert samples[6].substrate_id == 3 and samples[6].description == "Substrate: Fused Silica (600 µm)"
        assert samples[7].substrate_id == 3 and samples[7].description == (
            "on glass\nSubstrate: Quartz Glass (amorphous; double-side polished; 2'')")
        assert samples[8].substrate_id == 12 and samples[8].description is None
        assert samples[9].description == "Substrate: Gallium oxide (single-side polished)"
        assert samples[2].substrate_id == 4 and samples[2].description == "old notes\nSubstrate: Gallium oxide (010)"
        assert samples[3].substrate_id == 4 and samples[3].description == "Substrate: Gallium oxide (-201)"
        assert samples[4].substrate_id == 4   # a piece of a box: on the box's kind
        sets = dict(conn.execute(sa.text("SELECT code, substrate_id FROM bulk_sets")).all())
        assert sets == {"EF": 4, "LN": None, "AL": sapphire}
        assert conn.execute(sa.text("SELECT entity_id FROM attachments")).scalar() == 4


async def _by_code(the_code):
    async with AsyncSessionLocal() as db:
        return (await db.execute(select(BulkSet).where(BulkSet.code == the_code))).scalar_one()


async def _get(model, id_):
    async with AsyncSessionLocal() as db:
        return await db.get(model, id_)


def test_a_box_moved_to_another_substrate_takes_its_pieces_along(world):
    member = world.user("box-move")
    team = world.team("WBSg", members=[member])
    old, new = kind(), kind("MgO (110)")
    b = box(team, old, n=3)
    c = world.client(member)
    c.post(f"/bulk-sets/{b.id}/take", data={"count": "1", "owner": str(member.id), "as": "film"})
    # a bad count changes nothing, not even the kind
    r = c.post(f"/bulk-sets/{b.id}", data={"code": b.code, "substrate_id": str(new.id), "material": "MgO",
                                            "initial_count": "x", "team_id": str(team.id)})
    assert r.status_code == 400 and run(_get(BulkSet, b.id)).substrate_id == old.id
    r = c.post(f"/bulk-sets/{b.id}", data={"code": b.code, "substrate_id": str(new.id), "material": "MgO",
                                            "initial_count": "3", "team_id": str(team.id)})
    assert r.status_code == 303
    assert run(_get(BulkSet, b.id)).substrate_id == new.id
    assert [p.substrate_id for p in pieces(b)] == [new.id]

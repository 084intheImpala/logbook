"""Bulk sets: a piece that can't be placed. Suggested sets from what is known; recorded as a piece of one,
or, if none fits, a bulk sample of the team, tagged."""
from backend import bulk_sets
from backend.database import AsyncSessionLocal
from backend.models import BulkSet, Sample
from tests.loop import run


def make(team, code, material, orientation, thickness=None, n=6, missing=0, known=True):
    async def go():
        async with AsyncSessionLocal() as db:
            s = BulkSet(code=code, material=material, orientation=orientation, thickness_um=thickness,
                        initial_count=n, missing_count=missing, count_known=known, team_id=team.id)
            db.add(s)
            await db.commit()
            return s
    return run(go())


def get(model, id_):
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(model, id_)
    return run(go())


def test_suggest_ranks_by_what_is_known_and_leaves_out_contradictions():
    fe010 = BulkSet(code="EFEC036A-3-19-2", material="β-Ga2O3 (Fe-doped)", orientation="(001)", thickness_um=650)
    fe100 = BulkSet(code="EFEA33-2-11", material="β-Ga2O3 (Fe-doped)", orientation="(100)", thickness_um=500)
    sn001 = BulkSet(code="N00819-21", material="β-Ga2O3 (Sn-doped)", orientation="(001)", thickness_um=660)
    unknown = BulkSet(code="UNLABELLED-B", material="β-Ga2O3 (doping unknown)", orientation=None)
    sets = [fe010, fe100, sn001, unknown]
    got = [s.code for s, _ in bulk_sets.suggest(sets, dopant="Fe", orientation="001")]
    assert got[0] == "EFEC036A-3-19-2" and "EFEA33-2-11" not in got and "N00819-21" not in got
    assert "UNLABELLED-B" in got   # its doping isn't known: it may still be it
    # A faded label: "EFC AOB 3-13" is closest to EFEC036A-3-19-2
    got = bulk_sets.suggest(sets, written="EFC AOB 3-13")
    assert got[0][0].code == "EFEC036A-3-19-2" and "≈" in " ".join(got[0][1])


def test_found_a_piece_of_a_set_and_one_of_no_set(world):
    member = world.user("bf-member")
    team = world.team("WF", members=[member])
    bs = make(team, "FIND-1", "β-Ga2O3 (Fe-doped)", "(010)", 500, n=6, missing=2)
    c = world.client(member)
    page = c.get("/bulk-sets/find", params={"dopant": "Fe", "orientation": "(010)", "thickness_um": "510"}).text
    assert "FIND-1" in page and f"/bulk-sets/{bs.id}/found" in page and "find/new" in page
    r = c.post(f"/bulk-sets/{bs.id}/found")
    assert r.status_code == 303
    piece = get(Sample, int(r.headers["location"].rsplit("/", 1)[1]))
    assert piece.bulk_set_id == bs.id and piece.owner_team_id == team.id and piece.sample_type == "bulk"
    after = get(BulkSet, bs.id)
    assert after.missing_count == 1 and bulk_sets.in_box(after, 1) == 4   # in the box unchanged
    # A set whose count isn't known grows by one
    loose = make(team, "FIND-2", "β-Ga2O3 (Cr-doped)", "(100)", n=1, known=False)
    c.post(f"/bulk-sets/{loose.id}/found")
    assert get(BulkSet, loose.id).initial_count == 2
    # None fits: a bulk sample of the team, tagged, with what was known
    r = c.post("/bulk-sets/find/new", data={"dopant": "Sn", "orientation": "(-201)", "written": "T00?",
                                            "label": "membrane source 1"})
    assert r.status_code == 303, r.text
    s = get(Sample, int(r.headers["location"].rsplit("/", 1)[1]))
    assert s.sample_type == "bulk" and s.owner_team_id == team.id and s.owner_id is None
    assert bulk_sets.UNKNOWN_SET_TAG in (s.tags or []) and "(-201)" in s.description and s.label == "membrane source 1"
    assert s.code.startswith(team.name.upper() + "-")


def test_only_team_members_add_an_unplaced_sample(world):
    outsider = world.user("bf-outsider")
    r = world.client(outsider).post("/bulk-sets/find/new", data={"dopant": "Fe"})
    assert r.status_code == 403


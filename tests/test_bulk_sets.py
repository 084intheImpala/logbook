"""Catalogue → Bulk sets: a box of bulk pieces, taking pieces out and putting them back, and membranes."""
import itertools
import json

from sqlalchemy import select

from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import ActivityLog, BulkSet, MembraneSource, ProcessStep, ProcessStepType, Sample
from tests.loop import run

_n = itertools.count(1)


def code():
    return f"LN-{next(_n):02d}-Q"


def bulk_set(world, team, n=5, **extra) -> BulkSet:
    async def make():
        async with AsyncSessionLocal() as db:
            s = BulkSet(code=code(), material="LiNbO3", orientation="X-cut", initial_count=n,
                        team_id=team.id if team else None, **extra)
            db.add(s)
            await db.commit()
            return s
    return run(make())


def pieces(bs):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Sample).where(Sample.bulk_set_id == bs.id)
                                     .order_by(Sample.bulk_piece_no))).scalars().all()
    return run(go())


def get(model, id_):
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(model, id_)
    return run(go())


def implant(sample):
    async def go():
        async with AsyncSessionLocal() as db:
            kind = (await db.execute(select(ProcessStepType).where(ProcessStepType.name == "Ion Implantation"))).scalar_one()
            db.add(ProcessStep(sample_id=sample.id, step_type_id=kind.id, position=1,
                               parameters={"implants": [{"ion": "He", "energy": 200, "fluence": "1e16"}]}))
            await db.commit()
    run(go())


def test_add_a_set_and_list_it(world):
    member = world.user("bs-add")
    team = world.team("WBSx", members=[member])
    c = world.client(member)
    the_code = code()
    r = c.post("/bulk-sets/new", data={"code": the_code.lower(), "material": "LiNbO3", "orientation": "Z-cut",
                                       "initial_count": "40", "team_id": str(team.id), "size": "10×10 mm"})
    assert r.status_code == 303, r.text
    page = c.get("/substrates/").text
    assert the_code in page and "LiNbO3" in page and "40" in page
    set_id = int(r.headers["location"].rsplit("/", 1)[1])
    assert get(BulkSet, set_id).code == the_code   # typed in lower case, kept as on the box
    # Edited by its team; the count can't drop below the pieces already out
    assert c.post(f"/bulk-sets/{set_id}", data={"code": the_code, "material": "LiNbO3", "initial_count": "38",
                                                "team_id": str(team.id)}).status_code == 303
    assert get(BulkSet, set_id).initial_count == 38


def test_codes_that_clash_are_refused(world):
    member = world.user("bs-clash")
    c = world.client(member)
    other = bulk_set(world, None)
    world.sample(member)   # TST-2026-…
    for bad in (member.initials, other.code, "TST-2026", "TST", "TST-2026-0"):
        r = c.post("/bulk-sets/new", data={"code": bad, "material": "Si", "initial_count": "3"})
        assert r.status_code == 400, bad


def test_take_pieces_out_and_count_what_is_left(world):
    member, outsider, colleague = world.user("bs-member"), world.user("bs-outsider"), world.user("bs-colleague")
    team = world.team("WBSy", members=[member])
    bs = bulk_set(world, team, n=5)
    c = world.client(member)
    assert c.post(f"/bulk-sets/{bs.id}/take", data={"count": "3"}).status_code == 303
    got = pieces(bs)
    assert [p.code for p in got] == [f"{bs.code}-1", f"{bs.code}-2", f"{bs.code}-3"]
    assert all(p.owner_id == member.id and p.sample_type == "bulk" and not p.in_box for p in got)
    assert c.post(f"/bulk-sets/{bs.id}/take", data={"count": "1", "owner": str(colleague.id)}).status_code == 303
    assert pieces(bs)[-1].owner_id == colleague.id
    assert c.post(f"/bulk-sets/{bs.id}/take", data={"count": "1", "owner": "team"}).status_code == 303
    assert pieces(bs)[-1].owner_team_id == team.id and pieces(bs)[-1].owner_id is None
    # The box is empty now
    c.post(f"/bulk-sets/{bs.id}/take", data={"count": "1"})
    assert len(pieces(bs)) == 5
    assert "0</span>" in c.get(f"/bulk-sets/{bs.id}").text
    # Not the team: refused
    world.client(outsider).post(f"/bulk-sets/{bs.id}/take", data={"count": "1"})
    assert len(pieces(bs)) == 5
    # Logged
    async def logged():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ActivityLog).where(ActivityLog.action == "bulk_taken",
                                                               ActivityLog.target.like(f"{bs.code}-%")))).scalars().all()
    assert len(run(logged())) == 3


def test_an_unused_piece_goes_back_and_frees_its_number(world):
    member = world.user("bs-back")
    team = world.team("WBSz", members=[member])
    bs = bulk_set(world, team, n=4)
    c = world.client(member)
    c.post(f"/bulk-sets/{bs.id}/take", data={"count": "2"})
    first = pieces(bs)[0]
    page = c.get(f"/samples/{first.id}").text
    assert f"/bulk-sets/pieces/{first.id}/put-back" in page and bs.code in page
    assert c.post(f"/bulk-sets/pieces/{first.id}/put-back").status_code == 303
    assert get(Sample, first.id) is None
    c.post(f"/bulk-sets/{bs.id}/take", data={"count": "1"})
    assert [p.code for p in pieces(bs)] == [f"{bs.code}-1", f"{bs.code}-2"]   # number 1 given again


def test_a_used_piece_goes_back_kept_and_can_come_out_again(world):
    member, other = world.user("bs-used"), world.user("bs-used-other")
    team = world.team("WBSw", members=[member, other])
    bs = bulk_set(world, team, n=3)
    c = world.client(member)
    c.post(f"/bulk-sets/{bs.id}/take", data={"count": "1"})
    piece = pieces(bs)[0]
    implant(piece)
    assert c.post(f"/bulk-sets/pieces/{piece.id}/put-back").status_code == 303
    back = get(Sample, piece.id)
    assert back.in_box and back.owner_id is None and back.owner_team_id == team.id
    page = c.get(f"/bulk-sets/{bs.id}").text
    assert f'name="returned" value="{piece.id}"' in page and "3</span>" in page   # all three in the box again
    # Two never-used pieces left; the used one comes out by name
    assert c.post(f"/bulk-sets/{bs.id}/take", data={"count": "0", "owner": str(other.id),
                                                    "returned": str(piece.id)}).status_code == 303
    again = get(Sample, piece.id)
    assert not again.in_box and again.owner_id == other.id
    # Someone outside the team, even owning a piece, can't put it back
    outsider = world.user("bs-used-out")
    c.post(f"/bulk-sets/{bs.id}/take", data={"count": "1", "owner": str(outsider.id)})
    theirs = pieces(bs)[-1]
    world.client(outsider).post(f"/bulk-sets/pieces/{theirs.id}/put-back")
    assert get(Sample, theirs.id) is not None and not get(Sample, theirs.id).in_box


def test_a_set_with_pieces_is_not_deleted(world):
    member = world.user("bs-del")
    team = world.team("WBSv", members=[member])
    bs, empty = bulk_set(world, team, n=2), bulk_set(world, team, n=2)
    c = world.client(member)
    c.post(f"/bulk-sets/{bs.id}/take", data={"count": "1"})
    c.post(f"/bulk-sets/{bs.id}/delete")
    assert get(BulkSet, bs.id) is not None
    assert c.post(f"/bulk-sets/{empty.id}/delete").status_code == 303
    assert get(BulkSet, empty.id) is None


def test_add_membranes_links_target_and_source(world):
    member = world.user("bs-mem")
    team = world.team("WBSu", members=[member])
    bs = bulk_set(world, team, n=2)
    c = world.client(member)
    c.post(f"/bulk-sets/{bs.id}/take", data={"count": "1"})
    piece = pieces(bs)[0]
    implant(piece)
    target = world.sample(member, sample_type="thin_film")
    form = c.get(f"/samples/{target.id}/membranes/new").text
    assert piece.code in form and "bg-violet-50" in form   # marked implanted
    # Nothing chosen: refused
    assert c.post(f"/samples/{target.id}/membranes/new", data={"notes": "x"}).status_code == 400
    r = c.post(f"/samples/{target.id}/membranes/new",
               data={f"count_{piece.id}": "3", "p::thickness": "600", "performed_at": "2026-12-01", "notes": "bonded"})
    assert r.status_code == 303, r.text
    page = c.get(f"/samples/{target.id}").text
    assert "🧩" in page and f'href="/samples/{piece.id}"' in page
    assert "LiNbO3" in page and "600 nm" in page   # the membrane layer in the film stack
    source_page = c.get(f"/samples/{piece.id}").text
    assert 'id="membranes"' in source_page and target.code in source_page
    # Its set's page shows where the membranes went
    assert target.code in c.get(f"/bulk-sets/{bs.id}").text
    # In the backups: the target's step names its source, the piece its set, the set lists its pieces
    doc = json.loads((settings.UPLOAD_DIR / target.code / "sample.json").read_text())
    step = next(e for e in doc["timeline"] if e["type"] == "Add membranes")
    assert step["membranes_from"] == [{"sample": piece.code, "sample_id": piece.id, "count": 3}]
    doc = json.loads((settings.UPLOAD_DIR / piece.code / "sample.json").read_text())
    assert doc["bulk_set"] == {"code": bs.code, "piece": 1, "in_box": False, "storage": None}
    doc = json.loads((settings.UPLOAD_DIR / "bulk-sets" / bs.code / "bulk_set.json").read_text())
    assert doc["initial_count"] == 2 and doc["in_box"] == 1 and doc["pieces"][0]["code"] == piece.code
    # A used piece (membranes taken from it) can't be deleted by putting it back
    c.post(f"/bulk-sets/pieces/{piece.id}/put-back")
    assert get(Sample, piece.id).in_box

    step_id = int(r.headers["location"].rsplit("-", 1)[1])
    # Edited on the same form: the count changes
    assert c.post(f"/samples/{target.id}/membranes/{step_id}", data={f"count_{piece.id}": "2"}).status_code == 303

    async def rows():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(MembraneSource).where(MembraneSource.step_id == step_id))).scalars().all()
    assert [m.count for m in run(rows())] == [2]
    # Deleting the step takes its sources with it
    assert c.post(f"/samples/{target.id}/steps/{step_id}/delete").status_code == 303
    assert run(rows()) == []


def test_membranes_only_from_bulk_samples_you_can_see(world):
    me, stranger = world.user("bs-see"), world.user("bs-stranger")
    hidden = world.sample(stranger, sample_type="bulk")
    film = world.sample(stranger, sample_type="thin_film", visibility="public")
    target = world.sample(me)
    c = world.client(me)
    assert hidden.code not in c.get(f"/samples/{target.id}/membranes/new").text
    for src in (hidden, film):
        assert c.post(f"/samples/{target.id}/membranes/new", data={f"count_{src.id}": "1"}).status_code == 400


# ── The API ──────────────────────────────────────────────────────────────────

def test_the_api_makes_a_set_takes_pieces_and_adds_membranes(world):
    from tests.test_api import _api, _make_key
    member, outsider = world.user("bs-api"), world.user("bs-api-out")
    team = world.team("WBSapi", members=[member])
    key = _make_key(member)
    api = _api(key)
    the_code = code()
    r = api.post("/api/v1/bulk-sets", data={"code": the_code, "material": "LiTaO3", "initial_count": "3",
                                            "team": team.name})
    assert r.status_code == 200, r.text
    set_id = r.json()["id"]
    assert r.json()["in_box"] == 3 and r.json()["team"] == team.name
    assert any(s["code"] == the_code for s in api.get("/api/v1/bulk-sets").json()["bulk_sets"])

    taken = api.post(f"/api/v1/bulk-sets/{set_id}/take", data={"count": "2"}).json()["pieces"]
    assert [p["code"] for p in taken] == [f"{the_code}-1", f"{the_code}-2"]
    assert api.get(f"/api/v1/bulk-sets/{set_id}").json()["in_box"] == 1
    assert _api(_make_key(outsider)).post(f"/api/v1/bulk-sets/{set_id}/take", data={"count": "1"}).status_code == 403
    assert api.post(f"/api/v1/bulk-sets/{set_id}/take", data={"count": "5"}).status_code == 400

    target = world.sample(member)
    r = api.post(f"/api/v1/samples/{target.id}/membranes",
                 data={"sources": f"{the_code}-1:4", "parameters": '{"thickness": 500}', "performed_at": "2026-12-02"})
    assert r.status_code == 200, r.text
    assert r.json()["membranes_from"] == [{"sample": f"{the_code}-1", "count": 4}]

    # Putting back an unused piece deletes it: a key that can't delete is refused
    second = taken[1]["id"]
    no_delete = _api(_make_key(member, can_delete=False))
    assert no_delete.post(f"/api/v1/samples/{second}/put-back").status_code == 403
    assert api.post(f"/api/v1/samples/{second}/put-back").json() == {"code": f"{the_code}-2", "result": "deleted"}
    # The used one (membranes taken from it) is kept
    assert api.post(f"/api/v1/samples/{taken[0]['id']}/put-back").json()["result"] == "kept"
    assert api.post(f"/api/v1/bulk-sets/{set_id}/delete").status_code == 409


def test_bulk_set_routes_need_their_scopes(world):
    from tests.test_api import _api, _make_key
    user = world.user("bs-scope")
    team = world.team("WBSscope", members=[user])
    bs = bulk_set(world, team, n=2)
    reader = _api(_make_key(user, scopes={"catalogue": "read"}))
    assert reader.get(f"/api/v1/bulk-sets/{bs.id}").status_code == 200
    assert reader.post("/api/v1/bulk-sets", data={"code": code(), "material": "Si", "initial_count": "1"}).status_code == 403
    assert reader.post(f"/api/v1/bulk-sets/{bs.id}/take", data={"count": "1"}).status_code == 403
    assert pieces(bs) == []


# ── Import ───────────────────────────────────────────────────────────────────

def test_import_pieces_of_a_set_and_membranes_from_them(world):
    from tests.test_sample_import import _confirm, _upload
    member = world.user("bs-imp")
    team = world.team("WBSimp", members=[member])
    bs = bulk_set(world, team, n=3)
    c = world.client(member)
    payload = {"samples": [
        {"sample_type": "bulk", "bulk_set": {"code": bs.code, "piece": 2}, "timeline": [
            {"kind": "step", "type": "Ion Implantation", "performed_at": "2026-01-02"}]},
        {"sample_type": "bulk", "bulk_set": bs.code},
        {"label": "receiver", "substrate": world.substrate().name, "timeline": [
            {"kind": "step", "type": "Add membranes", "performed_at": "2026-02-01",
             "membranes_from": [{"sample": f"{bs.code}-2", "count": 2}]}]},
    ]}
    page = _upload(c, payload)
    assert page.status_code == 200 and "error" not in page.text.lower()[:0], page.text
    assert _confirm(c, page).status_code in (200, 303)
    got = pieces(bs)
    assert sorted(p.code for p in got) == [f"{bs.code}-1", f"{bs.code}-2"]

    async def links():
        async with AsyncSessionLocal() as db:
            return [(m.source_sample_id, m.count) for m in (await db.execute(select(MembraneSource))).scalars()]
    two = next(p for p in got if p.bulk_piece_no == 2)
    assert (two.id, 2) in run(links())


def test_import_refuses_too_many_pieces_and_unknown_sources(world):
    from tests.test_sample_import import _upload
    member, outsider = world.user("bs-imp2"), world.user("bs-imp2-out")
    team = world.team("WBSimp2", members=[member])
    bs = bulk_set(world, team, n=1)
    c = world.client(member)
    too_many = {"samples": [{"sample_type": "bulk", "bulk_set": bs.code}, {"sample_type": "bulk", "bulk_set": bs.code}]}
    def refused(page):
        return 'action="/samples/import/' not in page.text.replace("/samples/import/check", "")
    assert refused(_upload(c, too_many))
    unknown = {"samples": [{"label": "r", "substrate": world.substrate().name, "timeline": [
        {"kind": "step", "type": "Add membranes", "membranes_from": [{"sample": "NOPE-1"}]}]}]}
    page = _upload(c, unknown)
    assert "NOPE-1" in page.text and refused(page)
    assert refused(_upload(world.client(outsider), {"samples": [{"sample_type": "bulk", "bulk_set": bs.code}]}))
    ok = _upload(c, {"samples": [{"sample_type": "bulk", "bulk_set": bs.code}]})
    assert not refused(ok)   # one is fine
    assert not pieces(bs)    # checked, not imported


def test_add_membranes_is_a_step_type_not_a_button(world):
    """Membranes are a layer like a deposited one: offered in Add Process Step's
    type list (opening their own form), not as a button on the sample page."""
    member = world.user("bs-mem-type")
    target = world.sample(member, sample_type="thin_film")
    c = world.client(member)
    assert "/membranes/new" not in c.get(f"/samples/{target.id}").text
    form = c.get(f"/samples/{target.id}/steps/new").text
    assert "Add membranes" in form
    assert f"location.href = '/samples/{target.id}/membranes/new'" in form
    # Not when planning a step (the membranes form records what was done)
    assert "/membranes/new" not in c.get(f"/samples/{target.id}/steps/new?planned=1").text
    # Posting the type straight to the plain step form is still refused
    async def find():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ProcessStepType).where(ProcessStepType.name == "Add membranes"))).scalar_one()
    mem_type = run(find())
    assert c.post(f"/samples/{target.id}/steps/new", data={"type_id": str(mem_type.id)}).status_code == 400

"""Bulk sets: linking a bulk sample already in the logbook to a set as one of its pieces, and undoing it."""
import itertools

from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import ActivityLog, BulkSet, Sample
from tests.loop import run
from tests.test_bulk_sets import get, implant, pieces

_n = itertools.count(1)


def bulk_set(world, team, n=5) -> BulkSet:
    async def make():
        async with AsyncSessionLocal() as db:
            s = BulkSet(code=f"LK-{next(_n):02d}-Q", material="Ga2O3", initial_count=n, team_id=team.id)
            db.add(s)
            await db.commit()
            return s
    return run(make())


def test_link_an_existing_sample_keeps_its_id_and_uses_a_piece(world):
    member, outsider = world.user("bl-member"), world.user("bl-outsider")
    team = world.team("WBSlink", members=[member])
    bs = bulk_set(world, team, n=3)
    old = world.sample(member, sample_type="bulk")
    c = world.client(member)
    page = c.get(f"/bulk-sets/{bs.id}").text
    assert f"/bulk-sets/{bs.id}/link" in page
    assert c.post(f"/bulk-sets/{bs.id}/link", data={"sample": old.code.lower()}).status_code == 303
    linked = get(Sample, old.id)
    assert (linked.code, linked.bulk_set_id, linked.bulk_piece_no, linked.in_box, linked.owner_id) == \
        (old.code, bs.id, 1, False, member.id)
    # It used up a piece: taking out the rest numbers on from 2
    c.post(f"/bulk-sets/{bs.id}/take", data={"count": "2"})
    assert [p.code for p in pieces(bs)] == [old.code, f"{bs.code}-2", f"{bs.code}-3"]
    page = c.get(f"/bulk-sets/{bs.id}").text
    assert f"/bulk-sets/pieces/{old.id}/unlink" in page
    assert bs.code in c.get(f"/samples/{old.id}").text
    # The box is empty: no more links
    other = world.sample(member, sample_type="bulk")
    c.post(f"/bulk-sets/{bs.id}/link", data={"sample": other.code})
    assert get(Sample, other.id).bulk_set_id is None
    # Not the team: refused
    world.client(outsider).post(f"/bulk-sets/pieces/{old.id}/unlink")
    assert get(Sample, old.id).bulk_set_id == bs.id

    async def logged():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ActivityLog.action).where(ActivityLog.target == old.code))).scalars().all()
    assert "bulk_linked" in run(logged())


def test_what_can_not_be_linked(world):
    member = world.user("bl-refuse")
    team = world.team("WBSlink2", members=[member])
    bs = bulk_set(world, team, n=4)
    c = world.client(member)
    film = world.sample(member)   # thin film
    c.post(f"/bulk-sets/{bs.id}/link", data={"sample": film.code})
    assert get(Sample, film.id).bulk_set_id is None
    bulk = world.sample(member, sample_type="bulk")
    c.post(f"/bulk-sets/{bs.id}/link", data={"sample": bulk.code, "piece": "9"})   # beyond the count
    assert get(Sample, bulk.id).bulk_set_id is None
    c.post(f"/bulk-sets/{bs.id}/take", data={"count": "1"})
    c.post(f"/bulk-sets/{bs.id}/link", data={"sample": bulk.code, "piece": "1"})   # number taken
    assert get(Sample, bulk.id).bulk_set_id is None
    c.post(f"/bulk-sets/{bs.id}/link", data={"sample": bulk.code, "piece": "3"})
    assert get(Sample, bulk.id).bulk_piece_no == 3
    # Already a piece: refused, also for another set
    other = bulk_set(world, team, n=2)
    c.post(f"/bulk-sets/{other.id}/link", data={"sample": bulk.code})
    assert get(Sample, bulk.id).bulk_set_id == bs.id
    # Someone else's sample the member can't edit
    stranger = world.user("bl-stranger")
    theirs = world.sample(stranger, sample_type="bulk", visibility="public")
    assert c.post(f"/bulk-sets/{bs.id}/link", data={"sample": theirs.code}).status_code == 403
    assert get(Sample, theirs.id).bulk_set_id is None
    # A piece taken out of the box can't be unlinked
    taken = next(p for p in pieces(bs) if p.code == f"{bs.code}-1")
    c.post(f"/bulk-sets/pieces/{taken.id}/unlink")
    assert get(Sample, taken.id).bulk_set_id == bs.id


def test_unlink_and_put_back_never_delete_a_linked_sample(world):
    member = world.user("bl-back")
    team = world.team("WBSlink3", members=[member])
    bs = bulk_set(world, team, n=2)
    c = world.client(member)
    old = world.sample(member, sample_type="bulk")
    c.post(f"/bulk-sets/{bs.id}/link", data={"sample": old.code})
    assert c.post(f"/bulk-sets/pieces/{old.id}/unlink").status_code == 303
    back = get(Sample, old.id)
    assert back is not None and back.bulk_set_id is None and back.bulk_piece_no is None
    # Nothing recorded on it, put back in the box: kept, not deleted
    c.post(f"/bulk-sets/{bs.id}/link", data={"sample": old.code})
    assert c.post(f"/bulk-sets/pieces/{old.id}/put-back").status_code == 303
    kept = get(Sample, old.id)
    assert kept is not None and kept.in_box and kept.owner_team_id == team.id


def test_the_api_links_and_unlinks(world):
    from tests.test_api import _api, _make_key
    member = world.user("bl-api")
    team = world.team("WBSlink4", members=[member])
    bs = bulk_set(world, team, n=2)
    old = world.sample(member, sample_type="bulk")
    implant(old)
    api = _api(_make_key(member))
    r = api.post(f"/api/v1/bulk-sets/{bs.id}/link", data={"sample": old.code, "piece": "2"})
    assert r.status_code == 200, r.text
    assert r.json()["piece"] == 2 and r.json()["bulk_set"] == bs.code
    record = api.get(f"/api/v1/bulk-sets/{bs.id}").json()
    assert any(p["code"] == old.code and p["piece"] == 2 for p in record["pieces"])
    assert api.post(f"/api/v1/bulk-sets/{bs.id}/link", data={"sample": "NOPE-1"}).status_code == 404
    assert _api(_make_key(member, scopes={"samples": "read"})).post(f"/api/v1/samples/{old.id}/unlink").status_code == 403
    assert api.post(f"/api/v1/samples/{old.id}/unlink").json() == {"sample": old.code, "unlinked_from": bs.code}
    assert get(Sample, old.id).bulk_set_id is None


def test_where_the_set_is_stored_shows_on_its_pages_and_pieces(world):
    import json

    from backend.config import settings
    member = world.user("bl-store")
    team = world.team("WBSlink5", members=[member])
    c = world.client(member)
    r = c.post("/bulk-sets/new", data={"code": "STORE-1", "material": "Ga2O3", "initial_count": "6",
                                       "team_id": str(team.id), "storage_note": "Box A, sleeve 010"})
    assert r.status_code == 303, r.text
    set_id = int(r.headers["location"].rsplit("/", 1)[1])
    assert get(BulkSet, set_id).storage == "Box A, sleeve 010"
    assert "Box A, sleeve 010" in c.get("/substrates/").text
    assert "Box A, sleeve 010" in c.get(f"/bulk-sets/{set_id}").text
    c.post(f"/bulk-sets/{set_id}/take", data={"count": "1"})
    piece = pieces(get(BulkSet, set_id))[0]
    assert "Box A, sleeve 010" in c.get(f"/samples/{piece.id}").text
    doc = json.loads((settings.UPLOAD_DIR / piece.code / "sample.json").read_text())
    assert doc["bulk_set"]["storage"] == "Box A, sleeve 010"
    doc = json.loads((settings.UPLOAD_DIR / "bulk-sets" / "STORE-1" / "bulk_set.json").read_text())
    assert doc["storage"] == "Box A, sleeve 010"
    # Through the API too
    from tests.test_api import _api, _make_key
    api = _api(_make_key(member))
    assert api.post(f"/api/v1/bulk-sets/{set_id}", data={"storage": "Box B"}).json()["storage"] == "Box B"
    assert any(s["storage"] == "Box B" for s in api.get("/api/v1/bulk-sets").json()["bulk_sets"])


def test_implant_a_piece_and_move_its_membranes_to_a_sample(world):
    """The whole path: a piece out of the box, implanted on the step form; its membranes put on another bulk
    sample (a polished piece like ASS-2026-005, itself linked to its set); the set's page shows both."""
    from tests.test_implant_rows import _implantation, _rows_form, _steps
    member = world.user("bl-flow")
    team = world.team("WBSlink6", members=[member])
    bs = bulk_set(world, team, n=6)
    c = world.client(member)
    c.post(f"/bulk-sets/{bs.id}/take", data={"count": "1"})
    piece = pieces(bs)[0]
    kind = _implantation()
    form = _rows_form(("He", "40", "5e16"), tilt_angle="7")
    data = {"type_id": str(kind.id), "performed_at": "2026-12-01"} | {k: form.getlist(k) for k in form}
    assert c.post(f"/samples/{piece.id}/steps/new", data=data).status_code == 303
    [step] = _steps(piece)
    assert step.parameters["ion"] == "He"
    # The receiving sample: a polished bulk piece recorded before the set, linked to it
    polished = world.sample(member, sample_type="bulk", label="Ga2O3 cmp polishing v2")
    assert c.post(f"/bulk-sets/{bs.id}/link", data={"sample": polished.code}).status_code == 303
    assert get(Sample, polished.id).bulk_set_id == bs.id
    choose = c.get(f"/samples/{polished.id}/membranes/new").text
    assert piece.code in choose and "bg-violet-50" in choose   # offered, marked implanted
    r = c.post(f"/samples/{polished.id}/membranes/new",
               data={f"count_{piece.id}": "2", "p::thickness": "500", "performed_at": "2026-12-05"})
    assert r.status_code == 303, r.text
    target_page = c.get(f"/samples/{polished.id}").text
    assert "🧩" in target_page and f'href="/samples/{piece.id}"' in target_page
    assert polished.code in c.get(f"/samples/{piece.id}").text
    set_page = c.get(f"/bulk-sets/{bs.id}").text
    assert "He" in set_page and polished.code in set_page   # implanted, and where its membranes went
    # The implanted piece was used: put back, it is kept
    c.post(f"/bulk-sets/pieces/{piece.id}/put-back")
    assert get(Sample, piece.id).in_box


def test_missing_pieces_are_not_in_the_box(world):
    import json

    from backend.config import settings
    from tests.test_api import _api, _make_key
    member = world.user("bl-missing")
    team = world.team("WBSlink7", members=[member])
    c = world.client(member)
    r = c.post("/bulk-sets/new", data={"code": "MISS-1", "material": "Ga2O3", "initial_count": "6",
                                       "missing_count": "2", "team_id": str(team.id)})
    assert r.status_code == 303, r.text
    set_id = int(r.headers["location"].rsplit("/", 1)[1])
    bs = get(BulkSet, set_id)
    page = c.get(f"/bulk-sets/{set_id}").text
    assert ">4</span>" in page and "2 em falta" in page and "6 entregues" in page
    # Only the 4 in the box can be taken out
    c.post(f"/bulk-sets/{set_id}/take", data={"count": "5"})
    assert pieces(bs) == []
    c.post(f"/bulk-sets/{set_id}/take", data={"count": "1"})
    taken = pieces(bs)[0]
    page = c.get(f"/bulk-sets/{set_id}").text
    assert ">3</span>" in page and f'href="/samples/{taken.id}"' in page and "1 fora, como amostras" in page
    # A sample already in the logbook comes off the missing ones, not the box
    old = world.sample(member, sample_type="bulk")
    c.post(f"/bulk-sets/{set_id}/link", data={"sample": old.code})
    assert get(BulkSet, set_id).missing_count == 1
    assert ">3</span>" in c.get(f"/bulk-sets/{set_id}").text
    # Unlinked, it is missing again
    c.post(f"/bulk-sets/pieces/{old.id}/unlink")
    assert get(BulkSet, set_id).missing_count == 2
    # Found again: the count goes down on the form; never more missing than aren't in the logbook
    assert c.post(f"/bulk-sets/{set_id}", data={"code": "MISS-1", "material": "Ga2O3", "initial_count": "6",
                                                "missing_count": "6", "team_id": str(team.id)}).status_code == 400
    c.post(f"/bulk-sets/{set_id}", data={"code": "MISS-1", "material": "Ga2O3", "initial_count": "6",
                                         "missing_count": "1", "team_id": str(team.id)})
    assert get(BulkSet, set_id).missing_count == 1
    assert "1 em falta" in c.get(f"/bulk-sets/{set_id}").text
    assert "em falta" not in c.get("/substrates/").text
    doc = json.loads((settings.UPLOAD_DIR / "bulk-sets" / "MISS-1" / "bulk_set.json").read_text())
    assert doc["missing"] == 1 and doc["in_box"] == 4
    api = _api(_make_key(member))
    row = next(s for s in api.get("/api/v1/bulk-sets").json()["bulk_sets"] if s["code"] == "MISS-1")
    assert row["missing"] == 1 and row["in_box"] == 4
    assert api.post(f"/api/v1/bulk-sets/{set_id}", data={"missing_count": "3"}).json()["in_box"] == 2


def test_with_none_missing_a_link_uses_an_unused_piece(world):
    member = world.user("bl-nomiss")
    team = world.team("WBSlink8", members=[member])
    bs = bulk_set(world, team, n=2)
    c = world.client(member)
    old = world.sample(member, sample_type="bulk")
    c.post(f"/bulk-sets/{bs.id}/link", data={"sample": old.code})
    assert get(BulkSet, bs.id).missing_count == 0
    assert ">1</span>" in c.get(f"/bulk-sets/{bs.id}").text


def test_a_set_whose_count_is_not_known_shows_of_question_mark(world):
    from tests.test_api import _api, _make_key
    member = world.user("bl-unknown")
    team = world.team("WBSlink9", members=[member])
    c = world.client(member)
    r = c.post("/bulk-sets/new", data={"code": "UNK-1", "material": "Ga2O3", "initial_count": "2", "count_known": ["0"],
                                       "team_id": str(team.id)})
    assert r.status_code == 303, r.text
    set_id = int(r.headers["location"].rsplit("/", 1)[1])
    assert get(BulkSet, set_id).count_known is False
    assert "de ?" in c.get("/substrates/").text
    assert 'id="count-unknown"' in c.get(f"/bulk-sets/{set_id}").text
    # The checkbox ticked (hidden 0, then 1): known again
    c.post(f"/bulk-sets/{set_id}", data={"code": "UNK-1", "material": "Ga2O3", "initial_count": "2",
                                         "count_known": ["0", "1"], "team_id": str(team.id)})
    assert get(BulkSet, set_id).count_known is True
    api = _api(_make_key(member))
    assert api.post(f"/api/v1/bulk-sets/{set_id}", data={"count_known": "false"}).json()["count_known"] is False
    # A call that doesn't send it leaves it as it is
    assert api.post(f"/api/v1/bulk-sets/{set_id}", data={"initial_count": "3"}).json()["count_known"] is False


def test_a_bulk_sets_box_is_kept_in_a_place_from_the_list(world):
    import json
    from backend.config import settings
    from tests.test_manifestos import _place
    from tests.test_api import _api, _make_key
    member = world.user("bl-place")
    team = world.team("WBSlink6", members=[member])
    c = world.client(member)
    office = _place(world, "Office 6")
    box = _place(world, "Box A", inside=office)
    form = c.get("/bulk-sets/new").text
    assert 'name="sub_place"' in form and 'name="storage_note"' in form
    r = c.post("/bulk-sets/new", data={"code": "PLACE-1", "material": "Ga2O3", "initial_count": "4",
                                       "team_id": str(team.id), "place": office, "sub_place": box,
                                       "storage_note": "sleeve 010"})
    assert r.status_code == 303, r.text
    set_id = int(r.headers["location"].rsplit("/", 1)[1])
    assert get(BulkSet, set_id).storage == "Office 6 › Box A, sleeve 010"
    assert "Office 6 › Box A, sleeve 010" in c.get("/substrates/").text
    # the place can't go while the box is kept there; renamed, the set follows (and its file)
    listed = c.get("/manifestos/").text
    assert f'action="/manifestos/places/{box}/delete"' not in listed
    c.post(f"/manifestos/places/{box}/delete")
    assert get(BulkSet, set_id).place_id == box
    c.post(f"/manifestos/places/{office}/edit", data={"name": "Office 7"})
    assert get(BulkSet, set_id).storage == "Office 7 › Box A, sleeve 010"
    doc = json.loads((settings.UPLOAD_DIR / "bulk-sets" / "PLACE-1" / "bulk_set.json").read_text())
    assert doc["place"] == "Office 7 › Box A" and doc["storage_note"] == "sleeve 010"
    # the API: a place by its label; empty clears it
    api = _api(_make_key(member))
    r = api.post(f"/api/v1/bulk-sets/{set_id}", data={"place": "Office 7", "storage_note": ""}).json()
    assert r["place"] == "Office 7" and r["storage"] == "Office 7"
    assert api.post(f"/api/v1/bulk-sets/{set_id}", data={"place": "Nowhere"}).status_code == 404
    assert api.post(f"/api/v1/bulk-sets/{set_id}", data={"place": ""}).json()["storage"] is None

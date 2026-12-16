"""Manifestos (Catalogue → Manifestos, backend/manifestos.py): saved when printed, with where the samples are kept;
a sample is kept in one place, so filing it elsewhere warns, moves it, and marks the old manifesto for reprinting."""
import re

from backend.database import AsyncSessionLocal
from backend.models import ActivityLog, ManifestoSample
from sqlalchemy import select
from tests.loop import run
from tests.test_api import _api, _make_key


def _place(world, name, inside=None) -> int:
    """A place on the list (made through the page, as anyone can), its id."""
    client = world.client(world.user("placer"))
    from backend.models import StoragePlace
    r = client.post("/manifestos/places", data={"name": name, "parent_id": str(inside or "")})
    assert r.status_code == 303

    async def get():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(StoragePlace.id).where(StoragePlace.name == name)
                                     .order_by(StoragePlace.id.desc()))).scalars().first()
    return run(get())


def _new_id(response) -> int:
    assert response.status_code == 303, response.text[:500]
    return int(re.match(r"/manifestos/(\d+)\?print=1", response.headers["location"]).group(1))


def test_printing_saves_it_with_where_the_samples_are_kept(world):
    owner = world.user("mani")
    client = world.client(owner)
    a, b = world.sample(owner, label="mani a"), world.sample(owner, label="mani b")
    office = _place(world, "Office 1")
    drawer = _place(world, "Drawer 2", inside=office)

    sheet = client.get(f"/samples/sleeve?ids={a.id}&ids={b.id}").text
    assert 'action="/manifestos/save"' in sheet and 'name="place"' in sheet and 'name="sub_place"' in sheet
    assert f'value="{drawer}" data-parent="{office}"' in sheet
    assert "Onde vão ficar guardadas estas amostras?" in sheet and 'id="elsewhere"' not in sheet

    # no place, no manifesto
    r = client.post("/manifestos/save", data={"ids": [a.id, b.id], "title": "Box 1", "place": ""})
    assert r.status_code == 400 and "Escolha onde vão ficar guardadas" in r.text
    # a box of another place doesn't count: the place itself is taken
    other = _place(world, "Elsewhere")
    assert run(_chosen(other, drawer)) == other

    mid = _new_id(client.post("/manifestos/save", data={"ids": [b.id, a.id], "title": "Box 1", "place": office, "sub_place": drawer}))
    page = client.get(f"/manifestos/{mid}?print=1").text
    assert "window.print()" in page and "Office 1 › Drawer 2" in page and "Box 1" in page
    assert f"/manifestos/{mid}/print" in page and "Mudar as amostras" in page
    listing = client.get("/manifestos/").text
    assert "Office 1 › Drawer 2" in listing and f"/manifestos/{mid}" in listing and ">2<" in listing

    sample_page = client.get(f"/samples/{a.id}").text
    assert 'id="kept-in"' in sample_page and "Office 1 › Drawer 2" in sample_page and "manifesto “Box 1”" in sample_page
    # a place in use can't be deleted
    client.post(f"/manifestos/places/{drawer}/delete")
    assert "Office 1 › Drawer 2" in client.get(f"/samples/{a.id}").text


def test_samples_kept_elsewhere_warn_then_move_and_the_old_one_needs_reprinting(world):
    owner = world.user("mani2")
    client = world.client(owner)
    a, b, c = (world.sample(owner, label=f"m2 {x}") for x in "abc")
    shelf, box = _place(world, "Shelf"), _place(world, "Box A")
    first = _new_id(client.post("/manifestos/save", data={"ids": [a.id, b.id], "title": "Old", "place": shelf}))

    sheet = client.get(f"/samples/sleeve?ids={b.id}&ids={c.id}").text
    assert 'id="elsewhere"' in sheet and b.code in sheet[sheet.index('id="elsewhere"'):]
    assert "em “Old”, Shelf" in sheet and 'name="move"' in sheet

    r = client.post("/manifestos/save", data={"ids": [b.id, c.id], "title": "New", "place": box})
    assert r.status_code == 400 and "já estão guardadas noutro sítio" in r.text
    second = _new_id(client.post("/manifestos/save", data={"ids": [b.id, c.id], "title": "New", "place": box, "move": "1"}))

    async def rows():
        async with AsyncSessionLocal() as db:
            links = {m.sample_id: m.manifesto_id for m in (await db.execute(select(ManifestoSample))).scalars()}
            logs = (await db.execute(select(ActivityLog).where(ActivityLog.action == "manifesto_moved"))).scalars().all()
            return links, logs
    links, logs = run(rows())
    assert links[a.id] == first and links[b.id] == second and links[c.id] == second
    assert any(b.code in l.target and "Old" in l.detail for l in logs)

    old = client.get(f"/manifestos/{first}").text
    assert "imprima-o de novo" in old
    assert "tem de ser impresso de novo" in client.get("/manifestos/").text
    client.post(f"/manifestos/{first}/print")
    assert "imprima-o de novo" not in client.get(f"/manifestos/{first}").text


def test_the_sample_page_says_missing_or_not_known(world):
    owner = world.user("mani3")
    client = world.client(owner)
    lost, nowhere = world.sample(owner, condition="missing"), world.sample(owner)
    assert "Não se sabe" in client.get(f"/samples/{nowhere.id}").text
    page = client.get(f"/samples/{lost.id}").text
    kept = page[page.index('id="kept-in"'):][:400]
    assert "Desaparecida" in kept


def test_only_whoever_made_it_or_an_admin_deletes_it(world):
    owner, other = world.user("mani4"), world.user("mani5")
    a = world.sample(owner, visibility="public")
    mid = _new_id(world.client(owner).post("/manifestos/save", data={"ids": [a.id], "title": "T", "place": _place(world, "S")}))
    assert world.client(other).post(f"/manifestos/{mid}/delete").status_code == 403
    assert world.client(owner).post(f"/manifestos/{mid}/delete").status_code == 303
    assert "Não se sabe" in world.client(owner).get(f"/samples/{a.id}").text


def test_the_api_lists_creates_and_refuses_to_move_without_saying_so(world):
    owner = world.user("mani6")
    key = _make_key(owner)
    a, b = world.sample(owner), world.sample(owner)
    api = _api(key)
    r = api.post("/api/v1/storage-places", data={"name": "Lab 9"})
    assert r.status_code == 200
    r = api.post("/api/v1/storage-places", data={"name": "Box Z", "parent": "Lab 9"})
    assert r.status_code == 200 and r.json()["label"] == "Lab 9 › Box Z"
    assert api.post("/api/v1/storage-places", data={"name": "Box Z", "parent": "Lab 9"}).status_code == 400
    assert any(p["label"] == "Lab 9 › Box Z" for p in api.get("/api/v1/storage-places").json()["places"])
    assert api.post("/api/v1/manifestos", data={"samples": [a.id], "place": "Nowhere"}).status_code == 404
    r = api.post("/api/v1/manifestos", data={"samples": [a.id], "title": "Paper one", "place": "Lab 9 > Box Z", "printed": "true"})
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["printed_at"] and first["sample_list"][0]["code"] == a.code and first["storage"] == "Lab 9 › Box Z"
    r = api.post("/api/v1/manifestos", data={"samples": [a.id, b.id], "place": "Lab 9"})
    assert r.status_code == 409 and r.json()["detail"]["elsewhere"][0]["sample_id"] == a.id
    r = api.post("/api/v1/manifestos", data={"samples": [a.id, b.id], "place": "Lab 9", "move": "true"})
    assert r.status_code == 200 and r.json()["printed_at"] is None
    listed = {m["id"]: m for m in api.get("/api/v1/manifestos").json()["manifestos"]}
    assert listed[first["id"]]["outdated"] is True and listed[first["id"]]["samples"] == 0
    r = api.post(f"/api/v1/manifestos/{first['id']}", data={"place": "Lab 9"})
    assert r.status_code == 200 and r.json()["storage"] == "Lab 9"
    assert api.post(f"/api/v1/manifestos/{first['id']}/delete").status_code == 200


async def _chosen(place_id, sub_id):
    from backend import manifestos
    async with AsyncSessionLocal() as db:
        return (await manifestos.chosen_place(db, place_id, sub_id)).id

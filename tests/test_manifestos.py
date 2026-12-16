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
    assert "window.print()" in page and "Box 1" in page
    assert "sheet-storage" not in page   # the place isn't printed on the sheet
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
    assert "em dia" in client.get("/manifestos/").text   # the new one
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
    api.post(f"/api/v1/manifestos/{first['id']}", data={"printed": "true", "samples": [b.id], "move": "true"})
    r = api.post(f"/api/v1/manifestos/{first['id']}", data={"title": "Paper two"})
    assert r.json()["title"] == "Paper two" and r.json()["status"] == "changed" and r.json()["outdated"] is False
    assert api.post(f"/api/v1/manifestos/{first['id']}/delete").status_code == 200


async def _chosen(place_id, sub_id):
    from backend import manifestos
    async with AsyncSessionLocal() as db:
        return (await manifestos.chosen_place(db, place_id, sub_id)).id


def test_the_title_and_place_are_edited_on_its_page(world):
    owner = world.user("mani7")
    client = world.client(owner)
    a = world.sample(owner)
    desk, shelf = _place(world, "Desk 7"), _place(world, "Shelf 7")
    mid = _new_id(client.post("/manifestos/save", data={"ids": [a.id], "title": "First name", "place": desk}))
    page = client.get(f"/manifestos/{mid}").text
    form = page[page.index('id="manifesto-details"'):]
    assert f'action="/manifestos/{mid}/edit"' in form and 'name="title" id="sleeve-title" value="First name"' in form
    assert "<details" not in page

    # notes or the place (not printed): the paper still matches
    client.post(f"/manifestos/{mid}/edit", data={"title": "First name", "place": shelf, "notes": "top left"})
    assert "imprima-o de novo" not in client.get(f"/manifestos/{mid}").text
    assert "Shelf 7" in client.get(f"/samples/{a.id}").text
    # the notes are a box of several lines, kept as typed
    client.post(f"/manifestos/{mid}/edit", data={"title": "First name", "place": shelf, "notes": "top left\nsecond line"})
    page = client.get(f"/manifestos/{mid}").text
    assert '<textarea name="notes" rows="4">top left\nsecond line</textarea>' in page
    # a new title: changed, but the paper's samples are still right (no reprint needed)
    r = client.post(f"/manifestos/{mid}/edit", data={"title": "Better name", "place": shelf})
    assert r.status_code == 303
    page = client.get(f"/manifestos/{mid}").text
    assert "Better name" in page and "O título mudou" in page and "imprima-o de novo" not in page
    assert "mudou desde que foi impresso" in client.get("/manifestos/").text
    client.post(f"/manifestos/{mid}/print")
    assert "O título mudou" not in client.get(f"/manifestos/{mid}").text
    assert "Better name" in client.get("/manifestos/").text


def test_a_place_is_renamed_and_its_manifestos_follow(world):
    owner = world.user("mani8")
    client = world.client(owner)
    a = world.sample(owner)
    office = _place(world, "A very long office name 8")
    desk = _place(world, "Somebody's desk 8", inside=office)
    _place(world, "Taken 8")
    mid = _new_id(client.post("/manifestos/save", data={"ids": [a.id], "title": "T8", "place": office, "sub_place": desk}))
    assert f"/manifestos/places/{office}/edit" in client.get("/manifestos/").text
    client.post(f"/manifestos/places/{office}/edit", data={"name": "XY office"})
    client.post(f"/manifestos/places/{desk}/edit", data={"name": "XY desk"})
    assert "XY office › XY desk" in client.get(f"/samples/{a.id}").text
    client.post(f"/manifestos/places/{office}/edit", data={"name": "taken 8"})   # another place's name
    assert "XY office › XY desk" in client.get("/manifestos/").text
    api = _api(_make_key(owner))
    r = api.post(f"/api/v1/storage-places/{desk}", data={"name": "XY drawer"})
    assert r.status_code == 200 and r.json()["label"] == "XY office › XY drawer"


def test_a_loose_sample_is_kept_in_a_place_without_a_manifesto(world):
    owner, other = world.user("mani9"), world.user("mani10")
    client = world.client(owner)
    a, b = world.sample(owner), world.sample(owner)
    office = _place(world, "Office 9")
    drawer = _place(world, "Drawer 9", inside=office)

    page = client.get(f"/samples/{a.id}").text
    assert f'action="/samples/{a.id}/place"' in page and "Não se sabe" in page
    assert world.client(other).post(f"/samples/{a.id}/place", data={"place": office}).status_code == 403
    r = client.post(f"/samples/{a.id}/place", data={"place": office, "sub_place": drawer})
    assert r.status_code == 303
    kept = client.get(f"/samples/{a.id}").text
    kept = kept[kept.index('id="kept-in"'):][:600]
    assert "Office 9 › Drawer 9" in kept and "solta, sem manifesto" in kept
    assert client.post(f"/manifestos/places/{drawer}/delete").status_code == 303   # in use: stays
    assert "Office 9 › Drawer 9" in client.get(f"/samples/{a.id}").text

    # filing it with a manifesto warns (it's kept loose elsewhere) and then clears its own place
    sheet = client.get(f"/samples/sleeve?ids={a.id}&ids={b.id}").text
    assert "solta, em Office 9 › Drawer 9" in sheet
    mid = _new_id(client.post("/manifestos/save", data={"ids": [a.id, b.id], "title": "M9", "place": office, "move": "1"}))
    kept = client.get(f"/samples/{a.id}").text
    assert "manifesto “M9”" in kept and "solta, sem manifesto" not in kept

    # kept loose again: it leaves the manifesto, which needs printing again
    client.post(f"/samples/{a.id}/place", data={"place": office, "sub_place": drawer})
    assert "imprima-o de novo" in client.get(f"/manifestos/{mid}").text
    api = _api(_make_key(owner))
    r = api.post(f"/api/v1/samples/{b.id}/place", data={"place": "Office 9 > Drawer 9"})
    assert r.status_code == 200 and r.json() == {"sample": b.code, "place": "Office 9 › Drawer 9", "left_manifesto": mid}
    assert api.post(f"/api/v1/samples/{b.id}/place", data={"place": ""}).json()["place"] is None
    assert "Não se sabe" in client.get(f"/samples/{b.id}").text


def test_the_list_is_filtered_by_place_with_its_boxes(world):
    owner = world.user("mani9")
    client = world.client(owner)
    a, b, c = (world.sample(owner, label=f"filter {n}") for n in "abc")
    lab = _place(world, "Filter lab")
    shelf = _place(world, "Filter shelf", inside=lab)
    attic = _place(world, "Filter attic")
    in_lab = _new_id(client.post("/manifestos/save", data={"ids": [a.id], "title": "On the bench", "place": lab}))
    on_shelf = _new_id(client.post("/manifestos/save", data={"ids": [b.id], "title": "On the shelf", "place": lab,
                                                              "sub_place": shelf}))
    upstairs = _new_id(client.post("/manifestos/save", data={"ids": [c.id], "title": "Upstairs", "place": attic}))

    page = client.get("/manifestos/").text
    assert 'id="place-filter"' in page and "Todos os sítios" in page
    assert f'value="{shelf}"' in page and all(f"/manifestos/{m}\"" in page for m in (in_lab, on_shelf, upstairs))

    page = client.get(f"/manifestos/?place={lab}").text   # the place takes in its boxes
    assert f"/manifestos/{in_lab}\"" in page and f"/manifestos/{on_shelf}\"" in page
    assert f"/manifestos/{upstairs}\"" not in page and f'value="{lab}" selected' in page
    page = client.get(f"/manifestos/?place={shelf}").text
    assert f"/manifestos/{on_shelf}\"" in page and f"/manifestos/{in_lab}\"" not in page
    empty = _place(world, "Filter cellar")
    assert "Não há manifestos guardados aí." in client.get(f"/manifestos/?place={empty}").text

    api = _api(_make_key(owner))
    listed = {m["id"] for m in api.get("/api/v1/manifestos", params={"place": "Filter lab"}).json()["manifestos"]}
    assert listed == {in_lab, on_shelf}
    assert api.get("/api/v1/manifestos", params={"place": "Nowhere"}).status_code == 404


def test_a_place_has_a_box_sheet_of_what_is_kept_in_it(world):
    """/manifestos/places/{id}: the bulk sets' boxes, manifestos and loose samples kept in a place and in each of its
    boxes, a printed page per box; loose samples the viewer can't see are only counted."""
    from backend.models import BulkSet

    def bulk_set(world, team, n, **extra):   # codes of its own: test_bulk_sets' counter may be imported twice
        async def make():
            async with AsyncSessionLocal() as db:
                s = BulkSet(code=f"BOXSHEET-{len(made) + 1}", material="LiNbO3", initial_count=n, team_id=team.id, **extra)
                db.add(s)
                await db.commit()
                made.append(s)
                return s
        return run(make())
    made = []
    owner, other = world.user("boxer"), world.user("boxnosy")
    client = world.client(owner)
    office = _place(world, "Office B1")
    box_a, box_b = _place(world, "Box A1", inside=office), _place(world, "Box B1", inside=office)
    team = world.team("boxteam", members=[owner])
    kept = bulk_set(world, team, n=6, place_id=box_a, storage_note="sleeve 010", polishing="single", size="5 × 5 mm")
    unknown = bulk_set(world, team, n=1, place_id=box_a, count_known=False)
    loose = world.sample(owner, label="loose one", place_id=box_b)
    world.sample(other, place_id=box_b)   # personal: not this viewer's
    filed = world.sample(owner)
    _new_id(client.post("/manifestos/save", data={"ids": [filed.id], "title": "Filed in A", "place": office,
                                                  "sub_place": box_a}))

    page = client.get(f"/manifestos/places/{box_a}").text
    assert kept.code in page and "sleeve 010" in page and "5 × 5 mm" in page
    assert "Polida numa face" in page and "de 6" in page and unknown.code in page and "de ?" in page
    assert "Filed in A" in page and loose.code not in page

    # the office: its boxes, each a section (a page when printed), and links to each
    page = client.get(f"/manifestos/places/{office}").text
    assert page.count('class="place box"') == 2 and kept.code in page and loose.code in page and "loose one" in page
    assert "E 1 que não pode ver." in page
    assert f'href="/manifestos/places/{box_a}"' in page and f'href="/manifestos/places/{box_b}"' in page
    # a box links back up; the list of places links to each sheet
    assert f'href="/manifestos/places/{office}"' in client.get(f"/manifestos/places/{box_b}").text
    assert f'href="/manifestos/places/{box_b}"' in client.get("/manifestos/").text
    assert client.get("/manifestos/places/999999").status_code == 404


def test_the_manifesto_controls_are_a_panel_beside_the_sheet(world):
    owner = world.user("panel")
    client = world.client(owner)
    a = world.sample(owner)
    desk = _place(world, "Desk P1")
    mid = _new_id(client.post("/manifestos/save", data={"ids": [a.id], "title": "Panel", "place": desk}))
    page = client.get(f"/manifestos/{mid}").text
    # the controls and the sheet side by side in one layout (a bar on top in narrow windows)
    layout = page.index('<div class="layout">')
    assert layout < page.index('<div class="toolbar">') < page.index('<div class="sheet" id="sheet">')
    assert 'grid-template-areas: "sheet panel"' in page

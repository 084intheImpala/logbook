"""The Samples page: "My samples" (the default), "Shared with me" or "All samples", and searching on the
same page (/search moved there)."""
import uuid

import pytest

from backend.auth import is_mine, is_shared_with, samples_worked_on
from backend.database import AsyncSessionLocal
from backend.lineage import load_sample_full
from backend.models import User
from tests.loop import run


@pytest.fixture(scope="module")
def lab(world):
    me, other, admin = world.user("mine-me"), world.user("mine-other"), world.user("mine-admin", admin=True)
    mate = world.user("mine-mate")
    team = world.team("mineteam", members=[me, mate])
    tag = uuid.uuid4().hex[:8]
    label = lambda what: f"{what}-{tag}"
    samples = {
        "owned": world.sample(me, label=label("owned"), tags=[tag]),
        "team": world.sample(None, owner_team_id=team.id, label=label("teamowned"), tags=[tag]),
        "edit": world.sample(other, shared_edit=[me], label=label("editshared"), tags=[tag]),
        "view": world.sample(other, shared_view=[me], label=label("viewshared"), tags=[tag]),
        "public": world.sample(other, visibility="public", label=label("othersample"), tags=[tag]),
        "open": world.sample(None, visibility="public", label=label("ownerless"), tags=[tag]),
        "worked": world.sample(other, label=label("workedon"), tags=[tag]),             # personal, not shared
        "teamvis": world.sample(mate, visibility="team", label=label("teammates"), tags=[tag]),
        "teampersonal": world.sample(mate, label=label("matesown"), tags=[tag]),       # personal: not even shared
    }
    world.step(samples["worked"], "measured for them", performer=me)
    return dict(me=me, other=other, admin=admin, tag=tag, samples=samples, label=label,
                client=world.client(me), admin_client=world.client(admin))


MINE = {"owned"}                                                   # a team's samples are on Shared with me
SHARED = {"owned", "team", "edit", "view", "worked", "teamvis"}


def _listed(lab, html):
    return {k for k, s in lab["samples"].items() if s.label in html}


def test_mine_and_shared_with_me(lab):
    async def check():
        async with AsyncSessionLocal() as db:
            me = await db.get(User, lab["me"].id)
            admin = await db.get(User, lab["admin"].id)
            worked, admin_worked = await samples_worked_on(db, me), await samples_worked_on(db, admin)
            out = {}
            for k, s in lab["samples"].items():
                sample = await load_sample_full(db, s.id)
                out[k] = (is_mine(me, sample), is_shared_with(me, sample, worked),
                          is_mine(admin, sample) or is_shared_with(admin, sample, admin_worked))
            return out
    found = run(check())
    assert {k for k, (m, _, _) in found.items() if m} == MINE
    assert {k for k, (_, sh, _) in found.items() if sh} == SHARED          # all but the public ones and a mate's personal
    assert not any(a for _, _, a in found.values())                       # an admin's rights over everything don't count
    assert not is_mine(None, lab["samples"]["owned"]) and not is_shared_with(None, lab["samples"]["owned"])


def test_the_page_opens_on_mine(lab):
    html = lab["client"].get("/samples/").text
    assert _listed(lab, html) == MINE
    assert 'aria-current="true">As minhas' in html


def test_shared_with_me_lists_what_i_can_open_but_the_public_ones(lab):
    html = lab["client"].get("/samples/?show=shared").text
    assert _listed(lab, html) == SHARED
    assert 'aria-current="true">Partilhadas comigo' in html
    assert html.index(">As minhas") < html.index(">Partilhadas comigo") < html.index(">Todas")
    assert "Ainda não há amostras partilhadas consigo." in lab["admin_client"].get("/samples/?show=shared").text


def test_all_lists_every_sample(lab):
    html = lab["client"].get("/samples/?show=all").text
    assert _listed(lab, html) == set(lab["samples"])


def test_an_admin_s_mine_is_only_their_own(lab):
    html = lab["admin_client"].get("/samples/").text
    assert _listed(lab, html) == set()
    assert "Ver todas as amostras" in html                       # an empty Mine points to All


def test_searching_keeps_mine_or_all(lab):
    client = lab["client"]
    mine = client.get("/samples/", params={"tag": lab["tag"]}).text
    assert _listed(lab, mine) == MINE
    shared = client.get("/samples/", params={"tag": lab["tag"], "show": "shared"}).text
    assert _listed(lab, shared) == SHARED
    assert "1 amostra encontrada" in mine                        # the search results, not the tree
    every = client.get("/samples/", params={"tag": lab["tag"], "show": "all"}).text
    assert _listed(lab, every) == set(lab["samples"])
    text = client.get("/samples/", params={"q": lab["label"]("editshared"), "show": "shared"}).text
    assert _listed(lab, text) == {"edit"}
    # Switching keeps what was searched for
    assert f'href="/samples/?tag={lab["tag"]}&amp;show=all"' in mine


def test_the_old_search_address_lands_on_all_samples(lab):
    r = lab["client"].get("/search", params={"q": "x y", "tag": lab["tag"]})
    assert r.status_code == 303
    assert r.headers["location"] == f"/samples/?q=x+y&tag={lab['tag']}&show=all"
    r = lab["client"].get("/search", params={"show": "mine"})
    assert r.headers["location"] == "/samples/?show=mine"


def test_the_csv_export_follows_mine_or_all(lab):
    client = lab["client"]
    page = client.get("/samples/", params={"tag": lab["tag"]}).text
    assert f"/search/export.csv?tag={lab['tag']}&amp;show=mine" in page
    mine = client.get("/search/export.csv", params={"tag": lab["tag"], "show": "mine"}).text
    assert _listed(lab, mine) == MINE
    shared = client.get("/search/export.csv", params={"tag": lab["tag"], "show": "shared"}).text
    assert _listed(lab, shared) == SHARED
    every = client.get("/search/export.csv", params={"tag": lab["tag"]}).text
    assert _listed(lab, every) == set(lab["samples"])


def test_the_sidebar_has_no_search_tab(lab):
    html = lab["client"].get("/samples/").text
    assert 'href="/search"' not in html
    # headed by the logbook's name only (it isn't only for thin films)
    assert '<span class="text-lg font-semibold tracking-tight">CTN Logbook</span>' in html and "Thin Films" not in html
    nav = html[html.index("<nav"):html.index("</nav>")]
    assert "💡" not in nav and nav.count("<svg") >= 8   # every item a line icon in the text's colour, no emoji


def test_ticked_samples_stay_ticked_switching_mine_and_all(lab):
    owned = lab["samples"]["owned"]
    html = lab["client"].get(f"/samples/?show=all&sel={owned.id}").text
    assert f'value="{owned.id}" class="sleeve-box" aria-label="{owned.title}" data-ancestors="" checked' in html
    assert f'name="sel" value="{owned.id}"' in html               # sent with the next search
    assert f'href="/samples/?show=mine&amp;sel={owned.id}"' in html


def test_the_filters_line_up_along_the_bottom(lab):
    # a label on two lines (Material (film or substrate)) doesn't push its dropdown below the others
    html = lab["client"].get("/samples/").text
    assert '<div class="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-7 gap-3 items-end">' in html


def test_the_counts_are_of_samples_with_pieces_apart(world):
    from tests.test_studies import _cut
    me = world.user("counter")
    tag = uuid.uuid4().hex[:8]
    wafer = world.sample(me, label=f"wafer-{tag}", tags=[tag])
    a, b = _cut(wafer, "A"), _cut(wafer, "B")
    _cut(a, "A")                                                     # a piece of a piece
    client = world.client(me)
    html = client.get("/samples/").text
    assert 'aria-current="true">As minhas <span class="opacity-75">(1)</span>' in html   # the wafer, not its 3 pieces
    assert "1 amostra · 3 pedaços" in " ".join(html.split())
    found = client.get("/samples/", params={"q": f"wafer-{tag}-"}).text   # no match: nothing found
    assert "0 amostras encontradas" in found
    only_pieces = client.get("/samples/", params={"q": b.code}).text
    assert "1 pedaço encontrado" in " ".join(only_pieces.split()) and b.code in only_pieces   # still listed
    assert "0 amostras" not in only_pieces

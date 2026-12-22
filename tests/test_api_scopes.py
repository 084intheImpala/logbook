"""Personal, scoped API keys (backend/api_keys.py): what a key may do is its scopes and its owner's rights
together; the keys pages (/profile/api-keys, the admins' /admin/api-keys) and the API's AGENTS-API.md."""
import inspect
import re
from datetime import datetime

from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import ApiKey, Sample
from tests.loop import run
from tests.test_api import _api, _log, _make_key


def _keys_of(user) -> list[ApiKey]:
    async def go():
        async with AsyncSessionLocal() as db:
            return list((await db.execute(select(ApiKey).where(ApiKey.user_id == user.id).order_by(ApiKey.id))).scalars())
    return run(go())


def _sample(sample_id: int) -> Sample:
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(Sample, sample_id)
    return run(go())


ALL_BUT_ADMIN = {t: "write" for t in ("samples", "approvals", "studies", "procedures", "calendar", "catalogue",
                                      "opportunities", "suggestions", "profile")}


# ── Making keys ──────────────────────────────────────────────────────────────

def test_anyone_makes_their_own_keys_with_chosen_scopes(world):
    user = world.user("keyuser")
    c = world.client(user)
    page = c.get("/profile/api-keys")
    assert page.status_code == 200
    assert 'name="scope_samples"' in page.text and 'name="scope_admin"' not in page.text   # not an admin
    assert 'href="/profile/api-keys"' in c.get("/profile").text

    made = c.post("/profile/api-keys/new", data={"name": "script", "scope_samples": "read", "scope_studies": "write",
                                                 "scope_calendar": ""})
    assert made.status_code == 200
    key = re.search(r"lbk_[A-Za-z0-9_\-]{20,}", made.text).group(0)
    [row] = _keys_of(user)
    assert row.scopes == {"samples": "read", "studies": "write"} and row.can_delete is False
    assert row.prefix == key[:10] and key not in c.get("/profile/api-keys").text   # shown once
    assert any(e.target == "script" for e in _log("api_key_created"))
    me = _api(key).get("/api/v1/me").json()
    assert me["scopes"] == {"samples": "read", "studies": "write"} and me["can_delete"] is False


def test_only_admins_give_a_key_the_admin_topic(world):
    user = world.user("keynoadmin")
    c = world.client(user)
    assert c.post("/profile/api-keys/new", data={"name": "x", "scope_admin": "read"}).status_code == 403
    assert _keys_of(user) == []
    # and a key with nothing ticked isn't made
    r = c.post("/profile/api-keys/new", data={"name": "empty"})
    assert r.status_code == 303 and _keys_of(user) == []

    admin = world.user("keyadmin", admin=True)
    ca = world.client(admin)
    assert 'name="scope_admin"' in ca.get("/profile/api-keys").text
    assert ca.post("/profile/api-keys/new", data={"name": "admin key", "scope_admin": "write",
                                                  "can_delete": "1"}).status_code == 200
    [row] = _keys_of(admin)
    assert row.scopes == {"admin": "write"} and row.can_delete


def test_keys_are_personal(world):
    """Each person sees only their own keys and can revoke only those; old admin routes are gone."""
    alice, bob = world.user("keyalice", admin=True), world.user("keybob", admin=True)
    _make_key(alice, name="alice-secret-name")
    [mine] = _keys_of(alice)
    cb = world.client(bob)
    assert "alice-secret-name" not in cb.get("/profile/api-keys").text
    assert "alice-secret-name" not in cb.get("/admin/api-keys").text   # the overview names no keys
    assert mine.prefix not in cb.get("/admin/api-keys").text
    assert cb.post(f"/profile/api-keys/{mine.id}/revoke").status_code == 404
    assert _keys_of(alice)[0].revoked_at is None
    assert cb.post("/admin/api-keys/new", data={"name": "old"}).status_code in (404, 405)

    ca = world.client(alice)
    assert ca.post(f"/profile/api-keys/{mine.id}/revoke").status_code == 303
    assert _keys_of(alice)[0].revoked_at is not None


def test_admins_see_who_has_keys_and_can_revoke_them_all(world):
    holder, admin = world.user("keyholder"), world.user("keyoverseer", admin=True)
    one = _make_key(holder, scopes={"samples": "read"}, can_delete=False)
    _make_key(holder, scopes={"studies": "write"}, can_delete=True)
    _make_key(holder, revoked_at=datetime.now())   # not counted
    c = world.client(admin)
    page = c.get("/admin/api-keys").text
    row = page[page.index(holder.username):]
    row = row[:row.index("</tr>")]
    assert ">2<" in row and "pode apagar" in row and "Administração" not in row
    assert world.client(holder).get("/admin/api-keys").status_code == 403

    assert c.post(f"/admin/api-keys/people/{holder.id}/revoke-all").status_code == 303
    assert all(k.revoked_at is not None for k in _keys_of(holder))
    assert _api(one).get("/api/v1/me").status_code == 401
    assert holder.username not in c.get("/admin/api-keys").text
    assert world.client(holder).post(f"/admin/api-keys/people/{admin.id}/revoke-all").status_code == 403


# ── What a key may do ────────────────────────────────────────────────────────

def test_a_key_never_does_more_than_its_owner(world):
    owner, other = world.user("scopeowner"), world.user("scopeother")
    mine, theirs = world.sample(owner), world.sample(other)   # personal
    world.step(theirs, "hidden-words-xyz")
    key = _make_key(owner, scopes=ALL_BUT_ADMIN, can_delete=True)
    c = _api(key)
    assert c.get(f"/api/v1/samples/{mine.id}").status_code == 200
    assert c.get(f"/api/v1/samples/{theirs.id}").status_code == 403
    # as on the Samples page: listed by ID (a summary), but what's inside isn't searched
    assert theirs.code not in c.get("/api/v1/samples?q=hidden-words-xyz").text
    assert c.post(f"/api/v1/samples/{theirs.id}/condition", data={"condition": "missing"}).status_code == 403
    assert c.post(f"/api/v1/samples/{theirs.id}/delete", data={"confirm": theirs.code}).status_code == 403
    assert c.get(f"/api/v1/manifesto?ids={theirs.id}").status_code == 404
    # nor admin things, even with every topic it can have
    assert c.get("/api/v1/activity").status_code == 403
    assert c.post(f"/api/v1/samples/{mine.id}/recode", data={"code": "XX-2026-001"}).status_code == 403
    users = c.get("/api/v1/users").json()["users"]
    assert users and all("email" not in u for u in users)


def test_scopes_limit_what_the_owner_could_do(world):
    owner = world.user("scopelimit")
    sample = world.sample(owner)
    read = _api(_make_key(owner, scopes={"samples": "read"}, can_delete=False))
    assert read.get(f"/api/v1/samples/{sample.id}").status_code == 200
    r = read.post(f"/api/v1/samples/{sample.id}/condition", data={"condition": "missing"})
    assert r.status_code == 403 and "no write access to samples" in r.json()["detail"]
    assert read.get("/api/v1/studies").status_code == 403   # a topic it doesn't have

    write = _api(_make_key(owner, scopes={"samples": "write"}, can_delete=False))
    assert write.post(f"/api/v1/samples/{sample.id}/condition", data={"condition": "missing"}).status_code == 200
    r = write.post(f"/api/v1/samples/{sample.id}/delete", data={"confirm": sample.code})
    assert r.status_code == 403 and "can't delete" in r.json()["detail"]

    deleter = _api(_make_key(owner, scopes={"samples": "write"}, can_delete=True))
    assert deleter.post(f"/api/v1/samples/{sample.id}/delete", data={"confirm": sample.code}).status_code == 200


def test_a_coordinator_key_has_a_coordinators_rights(world):
    member, coordinator, outsider = world.user("scmember"), world.user("sccoord"), world.user("scout")
    world.team("SCT", members=[member], coordinators=[coordinator])
    sample = world.sample(member)
    for person, expected in ((coordinator, 200), (outsider, 403)):
        c = _api(_make_key(person, scopes={"samples": "write"}))
        assert c.post(f"/api/v1/samples/{sample.id}/condition", data={"condition": "missing"}).status_code == expected


def test_an_owner_hands_over_through_the_api_and_it_waits(world):
    owner, taker = world.user("hoowner"), world.user("hotaker")
    sample = world.sample(owner)
    c = _api(_make_key(owner, scopes={"samples": "write"}))
    assert c.post(f"/api/v1/samples/{sample.id}/owner", data={"user": taker.username, "pieces": "true"}).status_code == 403
    r = c.post(f"/api/v1/samples/{sample.id}/owner", data={"user": taker.username})
    assert r.status_code == 200 and r.json()["waiting_for_confirmation"] is True
    after = _sample(sample.id)
    assert after.owner_id == taker.id and after.requested_by_id == owner.id
    # the new owner answers with their own key
    t = _api(_make_key(taker, scopes={"samples": "write"}))
    assert sample.code in t.get("/api/v1/handovers").text
    assert t.post(f"/api/v1/samples/{sample.id}/confirm", data={"accept": "true"}).status_code == 200


def test_files_follow_the_topic_and_the_rights_of_what_they_hang_off(world):
    owner, other = world.user("fileowner"), world.user("fileother")
    sample = world.sample(owner)
    _, att = world.step(sample, "with a file", with_file="data")
    assert _api(_make_key(owner, scopes={"samples": "read"})).get(f"/api/v1/files/{att}").status_code == 200
    assert _api(_make_key(owner, scopes={"studies": "read"})).get(f"/api/v1/files/{att}").status_code == 403
    assert _api(_make_key(other, scopes={"samples": "read"})).get(f"/api/v1/files/{att}").status_code == 403
    no_delete = _api(_make_key(owner, scopes={"samples": "write"}, can_delete=False))
    assert no_delete.post(f"/api/v1/files/{att}/delete").status_code == 403
    assert _api(_make_key(other, scopes={"samples": "write"}, can_delete=True)).post(
        f"/api/v1/files/{att}/delete").status_code == 403
    assert _api(_make_key(owner, scopes={"samples": "write"}, can_delete=True)).post(
        f"/api/v1/files/{att}/delete").status_code == 200


# ── AGENTS-API.md ────────────────────────────────────────────────────────────────

def test_the_agents_md_lists_the_routes_the_person_could_use(world):
    user, admin = world.user("agentsuser"), world.user("agentsadmin", admin=True)
    r = world.client(user).get("/profile/api-keys/AGENTS-API.md")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    assert 'filename="AGENTS-API.md"' in r.headers["content-disposition"]
    old = world.client(user).get("/profile/api-keys/AGENTS.md")   # its old name still leads there
    assert old.status_code == 301 and old.headers["location"] == "/profile/api-keys/AGENTS-API.md"
    md = r.text
    assert md.startswith("# Using the Logbook's API") and "Authorization: Bearer $LOGBOOK_API_KEY" in md
    assert "`GET /api/v1/me`" in md and "`POST /api/v1/samples/{sample_id}/delete` · write + delete" in md
    assert "(`admin`)" not in md and "/api/v1/activity" not in md
    assert "(`admin`)" in world.client(admin).get("/profile/api-keys/AGENTS-API.md").text
    assert world.client(None).get("/profile/api-keys/AGENTS-API.md").status_code in (302, 303, 401)


def test_the_agents_md_gives_each_routes_fields(world):
    md = world.client(world.user("agentsfields", admin=True)).get("/profile/api-keys/AGENTS-API.md").text
    lines = md.splitlines()

    def takes(route: str) -> str:
        [i] = [i for i, line in enumerate(lines) if line.startswith(f"- `{route}`")]
        return lines[i + 1]

    study = takes("POST /api/v1/studies")
    assert study.startswith("  - Form: `title` (needed), ")
    assert "`visibility` (default `team`; one of: personal, team, public)" in study
    assert "`status` (default `ongoing`; one of: todo, ongoing, concluded)" in study and "`owners`" in study
    assert takes("GET /api/v1/samples").startswith("  - In the address: `q`")
    assert "`recode` (default `false`; true / false)" in takes("POST /api/v1/samples/{sample_id}/owner")   # its name in the form
    assert "`files` (a file, repeat it for several)" in takes("POST /api/v1/import/check")
    # read by hand from the form, so written in the guide (FORM_FIELDS)
    assert "`title` (needed)" in takes("POST /api/v1/opportunities") and "euraxess" in takes("POST /api/v1/opportunity-sources")
    assert "never as a JSON body" in md and "422" in md
    assert "_KINDS" not in md   # no names from the code


def test_every_route_is_explained_and_no_field_read_by_hand_is_left_out():
    """A route that reads request.form() itself must have its fields in api_guide.FORM_FIELDS."""
    from fastapi.routing import APIRoute

    from backend import api_guide
    from backend.routers import bulk_sets as bulk_set_routes
    from backend.routers.api import OPPORTUNITY_TEXT

    assert [f"{method} {path}" for method, path, _, doc, _ in api_guide.routes() if not doc] == []
    by_hand = {r.path.removeprefix(api_guide.API) for router in api_guide._routers() for r in router.routes
               if isinstance(r, APIRoute) and re.search(r"request\.form\(\)|_fields\(request", inspect.getsource(r.endpoint))}
    assert by_hand == set(api_guide.FORM_FIELDS)
    for path in ("/opportunities", "/opportunities/{opportunity_id}"):
        assert set(OPPORTUNITY_TEXT) <= set(api_guide.FORM_FIELDS[path])
    given_by_name = {"substrate_id", "team_id"}   # sent as `substrate` and `team`
    for path in ("/bulk-sets", "/bulk-sets/{set_id}"):
        assert set(bulk_set_routes.FIELDS) - given_by_name <= set(api_guide.FORM_FIELDS[path])


def test_a_study_made_as_the_agents_md_says(world):
    user = world.user("agentsstudy")
    c = _api(_make_key(user, name="study"))
    made = c.post("/api/v1/studies", data={"title": "Annealing of Ga2O3", "visibility": "team"})
    assert made.status_code == 200 and made.json()["title"] == "Annealing of Ga2O3"
    # what the guide warns about: a JSON body isn't read
    refused = c.post("/api/v1/studies", json={"title": "As JSON"})
    assert refused.status_code == 422 and refused.json()["detail"][0]["loc"] == ["body", "title"]

"""The admin API's files routes (backend/routers/api_files.py): a sample's files, downloading,
deleting, renaming, moving, attaching to several entries, and studies' references, files and note order."""
import pytest

from backend import doi
from backend.database import AsyncSessionLocal
from backend.models import Attachment
from tests.loop import run
from tests.test_api import _api, _log, _make_key

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


@pytest.fixture(scope="module")
def admin(world):
    return world.user("apifilesadmin", admin=True)


@pytest.fixture(scope="module")
def key(admin):
    return _make_key(admin)


def _attachment(att_id: int) -> Attachment | None:
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(Attachment, att_id)
    return run(go())


def _upload(c, sample, files, entity="sample", entity_id=None):
    data = {"entity_type": entity, "entity_id": entity_id} if entity != "sample" else {}
    r = c.post(f"/api/v1/samples/{sample.id}/files", data=data, files=files)
    assert r.status_code == 200, r.text
    return [a["id"] for a in r.json()["attached"]]


def test_listing_a_samples_files_by_entry(world, key):
    sample = world.sample(world.user("apifilelist"))
    step_id, step_file = world.step(sample, "anneal", with_file="log")
    c = _api(key)
    [photo] = _upload(c, sample, [("photos", ("a.png", PNG, "image/png"))])
    entries = c.get(f"/api/v1/samples/{sample.id}/files").json()["entries"]
    assert [e["key"] for e in entries] == ["sample", f"step:{step_id}"]
    [p] = entries[0]["files"]
    assert p["id"] == photo and p["type"] == "photo" and p["name"] == "a.png" and p["extra_copy"] is False
    [f] = entries[1]["files"]
    assert f["id"] == step_file and f["type"] == "file" and f["size"] == 3
    only = c.get(f"/api/v1/samples/{sample.id}/files?only=step:{step_id}").json()["entries"]
    assert [e["key"] for e in only] == [f"step:{step_id}"]
    assert c.get(f"/api/v1/samples/{sample.id}/files?only=step:999999").status_code == 404
    assert c.get("/api/v1/samples/999999/files").status_code == 404


def test_extra_copies_flagged_and_deleted_at_once(world, key):
    sample = world.sample(world.user("apifiledup"))
    step_id, first = world.step(sample, "dup", with_file="abc")

    async def copy():   # the same name and size again: an older repeated upload
        async with AsyncSessionLocal() as db:
            att = await db.get(Attachment, first)
            extra = Attachment(entity_type="step", entity_id=step_id, stored_filename=att.stored_filename,
                               original_filename=att.original_filename, mime_type="text/plain", file_size=3)
            db.add(extra)
            await db.commit()
            return extra.id
    second = run(copy())
    c = _api(key)
    files = c.get(f"/api/v1/samples/{sample.id}/files?only=step:{step_id}").json()["entries"][0]["files"]
    assert [(f["id"], f["extra_copy"]) for f in files] == [(first, False), (second, True)]
    assert c.post(f"/api/v1/samples/{sample.id}/files/delete").status_code == 400
    other = world.sample(world.user("apifiledup2"))
    _, foreign = world.step(other, "x", with_file="x")
    r = c.post(f"/api/v1/samples/{sample.id}/files/delete", data={"ids": [second, foreign]})
    assert r.status_code == 400 and str(foreign) in r.json()["detail"]
    r = c.post(f"/api/v1/samples/{sample.id}/files/delete", data={"ids": [second]})
    assert r.json() == {"ok": True, "deleted": [f"{step_id}-s.txt"]}
    assert _attachment(second) is None and _attachment(first) is not None
    entry = _log("file_deleted")[-1]
    assert entry.target == sample.code and "API key" in entry.detail and f"{step_id}-s.txt" in entry.detail


def test_downloading_a_file_and_its_thumbnail(world, key):
    sample = world.sample(world.user("apifiledl"))
    c = _api(key)
    [text] = _upload(c, sample, [("files", ("notes ç.txt", b"hello", "text/plain"))])
    r = c.get(f"/api/v1/files/{text}")
    assert r.status_code == 200 and r.content == b"hello" and r.headers["content-type"].startswith("text/plain")
    assert "notes" in r.headers["content-disposition"] and "attachment" in r.headers["content-disposition"]
    assert c.get(f"/api/v1/files/{text}/thumb").content == b"hello"   # no thumbnail of a text: the file
    [photo] = _upload(c, sample, [("photos", ("p.png", PNG, "image/png"))])
    assert c.get(f"/api/v1/files/{photo}/thumb").status_code == 200
    assert c.get("/api/v1/files/999999").status_code == 404
    assert _api(None).get(f"/api/v1/files/{text}").status_code == 401


def test_deleting_and_renaming_one_file(world, key):
    sample = world.sample(world.user("apifileone"))
    c = _api(key)
    [att] = _upload(c, sample, [("files", ("scan.raw", b"raw", "application/octet-stream"))])
    assert c.post(f"/api/v1/files/{att}/rename", data={"name": " "}).status_code == 400
    r = c.post(f"/api/v1/files/{att}/rename", data={"name": "XRD scan"})
    assert r.json()["name"] == "XRD scan.raw"
    assert _attachment(att).stored_filename.endswith("XRD scan.raw")
    assert c.get(f"/api/v1/files/{att}").content == b"raw"
    entry = _log("file_renamed")[-1]
    assert entry.target == sample.code and "scan.raw → XRD scan.raw" in entry.detail
    assert c.post(f"/api/v1/files/{att}/delete").json() == {"ok": True, "deleted": "XRD scan.raw"}
    assert _attachment(att) is None and _log("file_deleted")[-1].target == sample.code
    assert c.post(f"/api/v1/files/{att}/delete").status_code == 404
    assert c.post("/api/v1/files/999999/rename", data={"name": "x"}).status_code == 404


def test_moving_files_to_another_entry(world, key):
    sample = world.sample(world.user("apifilemove"))
    step_id, att = world.step(sample, "wrong one", with_file="data")
    other_step, _ = world.step(sample, "right one")
    c = _api(key)
    r = c.post(f"/api/v1/samples/{sample.id}/files/move", data={"ids": [att], "to": "step:999999"})
    assert r.status_code == 400
    r = c.post(f"/api/v1/samples/{sample.id}/files/move", data={"ids": [att], "to": f"step:{other_step}"})
    assert r.json() == {"ok": True, "moved": 1}
    moved = _attachment(att)
    assert (moved.entity_type, moved.entity_id) == ("step", other_step)
    assert c.get(f"/api/v1/files/{att}").content == b"data"
    assert c.post(f"/api/v1/samples/{sample.id}/files/move", data={"ids": [att], "to": "sample"}).json()["moved"] == 1


def test_attaching_the_same_files_to_several_entries(world, key):
    sample = world.sample(world.user("apifileattach"))
    a, _ = world.step(sample, "one")
    b, _ = world.step(sample, "two", analysis=True)
    c = _api(key)
    r = c.post("/api/v1/attach", data={"entries": [f"step:{a},analysis:{b}"]},
               files=[("files", ("shared.txt", b"same", "text/plain"))])
    assert r.json() == {"ok": True, "files": 1, "entries": [f"step:{a}", f"analysis:{b}"], "already_there": 0}
    entries = c.get(f"/api/v1/samples/{sample.id}/files").json()["entries"]
    [one] = next(e for e in entries if e["key"] == f"step:{a}")["files"]
    [two] = next(e for e in entries if e["key"] == f"analysis:{b}")["files"]
    assert _attachment(one["id"]).stored_filename == _attachment(two["id"]).stored_filename   # stored once
    again = c.post("/api/v1/attach", data={"entries": [f"step:{a}", f"analysis:{b}"]},
                   files=[("files", ("shared.txt", b"same", "text/plain"))]).json()
    assert again["already_there"] == 2
    assert c.post("/api/v1/attach", data={"entries": [f"step:{a}"]}).status_code == 400
    assert c.post("/api/v1/attach", files=[("files", ("x.txt", b"x", "text/plain"))]).status_code == 400
    assert c.post("/api/v1/attach", data={"entries": ["sample:1"]},
                  files=[("files", ("x.txt", b"x", "text/plain"))]).status_code == 400
    assert c.post("/api/v1/attach", data={"entries": ["step:999999"]},
                  files=[("files", ("x.txt", b"x", "text/plain"))]).status_code == 404


# ── Studies ──────────────────────────────────────────────────────────────────

def _new_study(c, title="API files study") -> int:
    return c.post("/api/v1/studies", data={"title": title}).json()["id"]


def test_a_studys_own_files(key):
    c = _api(key)
    sid = _new_study(c)
    assert c.post(f"/api/v1/studies/{sid}/files").status_code == 400
    files = c.post(f"/api/v1/studies/{sid}/files", files=[("files", ("draft.txt", b"draft", "text/plain"))]).json()["files"]
    assert [f["name"] for f in files] == ["draft.txt"]
    assert c.get(f"/api/v1/studies/{sid}/files").json()["files"] == files
    assert c.get(f"/api/v1/files/{files[0]['id']}").content == b"draft"
    other = _new_study(c, "another")
    assert c.post(f"/api/v1/studies/{other}/files/{files[0]['id']}/delete").status_code == 404
    assert c.post(f"/api/v1/studies/{sid}/files/{files[0]['id']}/delete").json()["deleted"] == "draft.txt"
    assert c.get(f"/api/v1/studies/{sid}/files").json()["files"] == []
    assert _log("file_deleted")[-1].target == "Study: API files study"
    assert c.get("/api/v1/studies/999999/files").status_code == 404


def test_study_references(key, monkeypatch):
    c = _api(key)
    sid = _new_study(c, "Refs study")
    assert c.post(f"/api/v1/studies/{sid}/references", data={"link": " "}).status_code == 400
    r = c.post(f"/api/v1/studies/{sid}/references", data={"link": "10.1000/unknown"}).json()   # lookups stubbed: none found
    assert r["reference"]["doi"] == "10.1000/unknown" and r["warning"].startswith("Couldn't look up 10.1000/unknown")
    monkeypatch.setattr(doi, "_fetch_csl", lambda d: {"title": "A paper", "container-title": "J. Films",
                                                      "issued": {"date-parts": [[2025]]}})
    r = c.post(f"/api/v1/studies/{sid}/references", data={"link": "https://doi.org/10.1000/xyz", "note": "read"},
               files=[("files", ("paper.pdf", b"%PDF", "application/pdf"))]).json()
    ref = r["reference"]
    assert (ref["title"], ref["journal"], ref["year"], ref["note"], r["warning"]) == ("A paper", "J. Films", 2025, "read", None)
    assert [f["name"] for f in ref["files"]] == ["paper.pdf"]

    edited = c.post(f"/api/v1/studies/{sid}/references/{ref['id']}", data={"note": "", "published": "true"}).json()["reference"]
    assert edited["note"] is None and edited["published"] is True and edited["title"] == "A paper" and edited["year"] == 2025
    assert c.post(f"/api/v1/studies/{sid}/references/{ref['id']}", data={"year": "soon"}).status_code == 400
    assert c.post(f"/api/v1/studies/{sid}/references/{ref['id']}", data={"link": ""}).status_code == 400
    assert c.post(f"/api/v1/studies/{sid}/references/999999", data={"note": "x"}).status_code == 404

    note = c.post(f"/api/v1/studies/{sid}/notes", data={"title": "about it", "about": f"reference:{ref['id']}"}).json()
    r = c.post(f"/api/v1/studies/{sid}/references/{ref['id']}/delete")
    assert r.json() == {"ok": True, "deleted": ref["id"]}
    study = c.get(f"/api/v1/studies/{sid}").json()
    assert ref["id"] not in [x["id"] for x in study["references"]]
    assert study["notes"][0]["id"] == note["id"] and study["notes"][0]["about"] is None   # the note stays
    entry = _log("study_reference_deleted")[-1]
    assert entry.target == "Study: Refs study" and "A paper" in entry.detail
    assert c.post(f"/api/v1/studies/{sid}/references/{ref['id']}/delete").status_code == 404


def test_moving_a_study_note(key):
    c = _api(key)
    sid = _new_study(c, "Ordered")
    ids = [c.post(f"/api/v1/studies/{sid}/notes", data={"title": t}).json()["id"] for t in ("one", "two", "three")]
    assert c.post(f"/api/v1/studies/{sid}/notes/{ids[2]}/move", data={"direction": "up"}).json()["notes"] == [ids[0], ids[2], ids[1]]
    assert c.post(f"/api/v1/studies/{sid}/notes/{ids[0]}/move", data={"direction": "up"}).json()["notes"] == [ids[0], ids[2], ids[1]]
    assert c.post(f"/api/v1/studies/{sid}/notes/{ids[0]}/move", data={"direction": "down"}).json()["notes"] == [ids[2], ids[0], ids[1]]
    assert c.post(f"/api/v1/studies/{sid}/notes/{ids[0]}/move", data={"direction": "sideways"}).status_code == 400
    assert c.post(f"/api/v1/studies/{sid}/notes/999999/move", data={"direction": "up"}).status_code == 404

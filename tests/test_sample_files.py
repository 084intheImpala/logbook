"""Manage files page: delete, move and rename several of a sample's files at once."""
from datetime import date

from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import Attachment
from tests.loop import run
from tests.test_files_trash import attachments, upload

TODAY = date.today().isoformat()


def _setup(world, name):
    owner = world.user(name)
    sample = world.sample(owner)
    step, _ = world.step(sample, "step")
    analysis, _ = world.step(sample, "analysis", analysis=True)
    client = world.client(owner)
    upload(client, sample, "step", step, "a.raw", f"{name}-a".encode())
    upload(client, sample, "step", step, "b.raw", f"{name}-b".encode())
    upload(client, sample, "step", step, "c.raw", f"{name}-c".encode())
    return owner, sample, step, analysis, client


def test_page_lists_files_with_ticks_for_an_editor(world):
    owner, sample, step, _, client = _setup(world, "mf-page")
    html = client.get(f"/samples/{sample.id}/files").text
    for att in attachments(entity_type="step", entity_id=step):
        assert f'name="att" value="{att.id}"' in html and f'name="name-{att.id}"' in html
    page = client.get(f"/samples/{sample.id}").text
    assert f'href="/samples/{sample.id}/files?only=step:{step}"' in page   # on the step's card
    assert f'href="/samples/{sample.id}/files"' not in page              # not for the whole sample
    assert f'href="/samples/{sample.id}/files?only=step:{step}"' in client.get(
        f"/samples/{sample.id}/steps/{step}/edit").text                    # and on its edit form


def test_opened_from_an_entry_it_shows_only_that_entrys_files(world):
    _, sample, step, analysis, client = _setup(world, "mf-only")
    upload(client, sample, "analysis", analysis, "xrd.raw", b"mf-only-xrd")
    xrd, = attachments(entity_type="analysis", entity_id=analysis)
    html = client.get(f"/samples/{sample.id}/files?only=analysis:{analysis}").text
    assert "xrd.raw" in html and "a.raw" not in html
    assert 'name="only" value="analysis:' in html
    assert f'value="step:{step}"' in html   # can still move them to another entry
    r = client.post(f"/samples/{sample.id}/files", data={"action": "rename", "only": f"analysis:{analysis}",
                                                         f"name-{xrd.id}": "scan.raw"})
    assert r.headers["location"] == f"/samples/{sample.id}/files?only=analysis:{analysis}"


def test_files_uploaded_twice_are_marked_as_extra_copies(world):
    _, sample, step, _, client = _setup(world, "mf-twice")
    a, b, c = attachments(entity_type="step", entity_id=step)
    upload(client, sample, "step", step, "a-again.raw", b"mf-twice-a")   # same content: not added again
    assert len(attachments(entity_type="step", entity_id=step)) == 3

    async def older_duplicate():   # e.g. uploaded before files had a hash: same name and size
        async with AsyncSessionLocal() as db:
            db.add(Attachment(entity_type="step", entity_id=step, stored_filename=a.stored_filename,
                              original_filename=a.original_filename, file_size=a.file_size))
            await db.commit()
    run(older_duplicate())
    *_, again = attachments(entity_type="step", entity_id=step)
    html = client.get(f"/samples/{sample.id}/files?only=step:{step}").text
    assert 'id="tick-extra"' in html
    assert f'value="{again.id}" class="att-tick extra-copy"' in html
    assert f'value="{a.id}" class="att-tick"' in html
    client.post(f"/samples/{sample.id}/files", data={"action": "delete", "att": str(again.id)})
    assert [x.id for x in attachments(entity_type="step", entity_id=step)] == [a.id, b.id, c.id]
    assert (settings.UPLOAD_DIR / a.stored_filename).exists()   # the first copy's file stays


def test_viewer_sees_files_but_cannot_change_them(world):
    owner, viewer = world.user("mf-owner"), world.user("mf-viewer")
    sample = world.sample(owner, shared_view=[viewer])
    step, _ = world.step(sample, "step")
    upload(world.client(owner), sample, "step", step, "keep.raw", b"mf-viewer")
    att, = attachments(entity_type="step", entity_id=step)
    client = world.client(viewer)
    html = client.get(f"/samples/{sample.id}/files").text
    assert "keep.raw" in html and 'name="att"' not in html
    client.post(f"/samples/{sample.id}/files", data={"action": "delete", "att": str(att.id)})
    client.post(f"/samples/{sample.id}/files", data={"action": "rename", f"name-{att.id}": "x.raw"})
    att2, = attachments(entity_type="step", entity_id=step)
    assert att2.original_filename == "keep.raw"


def test_stranger_cannot_open_the_page(world):
    owner, stranger = world.user("mf-own2"), world.user("mf-stranger")
    sample = world.sample(owner)
    assert world.client(stranger).get(f"/samples/{sample.id}/files").status_code == 403


def test_delete_ticked_moves_files_to_trash(world):
    _, sample, step, _, client = _setup(world, "mf-del")
    a, b, c = attachments(entity_type="step", entity_id=step)
    r = client.post(f"/samples/{sample.id}/files", data={"action": "delete", "att": [str(a.id), str(b.id)]})
    assert r.status_code == 303
    left, = attachments(entity_type="step", entity_id=step)
    assert left.id == c.id
    assert not (settings.UPLOAD_DIR / a.stored_filename).exists()
    assert (settings.UPLOAD_DIR / ".trash" / TODAY / a.stored_filename).exists()


def test_files_of_another_sample_are_ignored(world):
    _, sample, _, _, client = _setup(world, "mf-other")
    _, other, other_step, _, _ = _setup(world, "mf-other2")
    theirs = attachments(entity_type="step", entity_id=other_step)[0]
    client.post(f"/samples/{sample.id}/files", data={"action": "delete", "att": str(theirs.id)})
    assert len(attachments(entity_type="step", entity_id=other_step)) == 3


def test_move_ticked_to_another_entry_moves_the_file_on_disk(world):
    _, sample, step, analysis, client = _setup(world, "mf-move")
    a, b, _ = attachments(entity_type="step", entity_id=step)
    r = client.post(f"/samples/{sample.id}/files",
                    data={"action": "move", "att": [str(a.id), str(b.id)], "target": f"analysis:{analysis}"})
    assert r.status_code == 303
    moved = attachments(entity_type="analysis", entity_id=analysis)
    assert {m.id for m in moved} == {a.id, b.id}
    assert len(attachments(entity_type="step", entity_id=step)) == 1
    for m in moved:
        assert m.stored_filename != a.stored_filename and m.stored_filename != b.stored_filename
        assert (settings.UPLOAD_DIR / m.stored_filename).is_file()
    assert not (settings.UPLOAD_DIR / a.stored_filename).exists()


def test_move_to_an_entry_of_another_sample_is_refused(world):
    _, sample, step, _, client = _setup(world, "mf-move-x")
    _, _, other_step, _, _ = _setup(world, "mf-move-y")
    a = attachments(entity_type="step", entity_id=step)[0]
    client.post(f"/samples/{sample.id}/files", data={"action": "move", "att": str(a.id), "target": f"step:{other_step}"})
    assert len(attachments(entity_type="step", entity_id=step)) == 3


def test_move_of_a_shared_file_leaves_it_in_place(world):
    owner = world.user("mf-shared")
    sample, other = world.sample(owner), world.sample(owner)
    step, _ = world.step(sample, "s")
    analysis, _ = world.step(sample, "a", analysis=True)
    other_step, _ = world.step(other, "o")
    client = world.client(owner)
    upload(client, sample, "step", step, "same.raw", b"mf-shared-bytes")
    upload(client, other, "step", other_step, "same.raw", b"mf-shared-bytes")
    att, = attachments(entity_type="step", entity_id=step)
    client.post(f"/samples/{sample.id}/files", data={"action": "move", "att": str(att.id), "target": f"analysis:{analysis}"})
    moved, = attachments(entity_type="analysis", entity_id=analysis)
    copy, = attachments(entity_type="step", entity_id=other_step)
    assert moved.stored_filename == copy.stored_filename
    assert (settings.UPLOAD_DIR / copy.stored_filename).is_file()


def test_rename_changes_the_name_and_the_file_on_disk(world):
    _, sample, step, _, client = _setup(world, "mf-ren")
    a, b, c = attachments(entity_type="step", entity_id=step)
    r = client.post(f"/samples/{sample.id}/files", data={
        "action": "rename", f"name-{a.id}": "film XRD.raw", f"name-{b.id}": "no extension",
        f"name-{c.id}": c.original_filename})
    assert r.status_code == 303
    a2, b2, c2 = attachments(entity_type="step", entity_id=step)
    assert a2.original_filename == "film XRD.raw" and a2.stored_filename.endswith("/film XRD.raw")
    assert (settings.UPLOAD_DIR / a2.stored_filename).read_bytes() == b"mf-ren-a"
    assert b2.original_filename == "no extension.raw"
    assert c2.stored_filename == c.stored_filename


def test_raw_scan_sent_as_a_camera_raw_image_is_a_file_not_a_photo(world):
    """Windows browsers send XRD .raw files as image/x-panasonic-raw."""
    owner = world.user("mf-raw")
    sample = world.sample(owner)
    step, _ = world.step(sample, "xrd")
    client = world.client(owner)
    r = client.post(f"/files/upload/{sample.id}", data={"entity_type": "step", "entity_id": str(step)},
                    files={"photos": ("scan.raw", b"not a picture", "image/x-panasonic-raw")})
    assert r.status_code == 303
    att, = attachments(entity_type="step", entity_id=step)
    assert att.mime_type == "application/octet-stream"
    html = client.get(f"/samples/{sample.id}").text
    assert f'/files/{att.id}/thumb' not in html and "scan.raw" in html


def test_raw_already_stored_as_an_image_is_shown_as_a_file(world):
    from backend.database import AsyncSessionLocal
    from tests.loop import run
    owner = world.user("mf-oldraw")
    sample = world.sample(owner)
    step, att_id = world.step(sample, "xrd", with_file="data")

    async def mark():
        async with AsyncSessionLocal() as db:
            from backend.models import Attachment
            att = await db.get(Attachment, att_id)
            att.mime_type = "image/x-panasonic-raw"
            await db.commit()
    run(mark())
    client = world.client(owner)
    assert f'/files/{att_id}/thumb' not in client.get(f"/samples/{sample.id}").text
    assert "attachment" in client.get(f"/files/{att_id}").headers["content-disposition"]

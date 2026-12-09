"""Taking notes during an analysis: "Save" next to Notes saves and comes back to the form,
and a pasted screenshot arrives as one of the photos."""
import io
import re

from PIL import Image
from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import Analysis, AnalysisType, Attachment
from backend.seed import seed_types
from tests.loop import run


def _seed_raman():
    async def go():
        async with AsyncSessionLocal() as db:
            await seed_types(db)
            return (await db.execute(select(AnalysisType).where(AnalysisType.name == "Raman"))).scalar_one()
    return run(go())


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(out, "PNG")
    return out.getvalue()


def _analysis(sample_id: int) -> tuple[Analysis, list[Attachment]]:
    async def go():
        async with AsyncSessionLocal() as db:
            entry = (await db.execute(select(Analysis).where(Analysis.sample_id == sample_id))).scalar_one()
            atts = (await db.execute(select(Attachment).where(Attachment.entity_type == "analysis",
                                                              Attachment.entity_id == entry.id))).scalars().all()
            return entry, list(atts)
    return run(go())


def test_save_stays_on_the_form_with_the_screenshot(world):
    xrd = _seed_raman()
    owner = world.user("notes-stay")
    sample = world.sample(owner)
    client = world.client(owner)

    form = client.get(f"/samples/{sample.id}/analyses/new").text
    assert 'class="save-stay' in form and 'name="stay"' in form and "Saved" not in form

    r = client.post(f"/samples/{sample.id}/analyses/new",
                    data={"type_id": str(xrd.id), "notes": "Aligned on Si 004", "stay": "1"},
                    files={"photos": ("screenshot_2026-12-09_101500.png", _png(), "image/png")})
    assert r.status_code == 303
    entry, atts = _analysis(sample.id)
    assert r.headers["location"] == f"/samples/{sample.id}/analyses/{entry.id}/edit?saved=1#notes"
    assert entry.notes == "Aligned on Si 004"
    assert [a.original_filename for a in atts] == ["screenshot_2026-12-09_101500.png"]

    page = client.get(f"/samples/{sample.id}/analyses/{entry.id}/edit?saved=1").text
    assert 'class="saved-at' in page and "screenshot_2026-12-09_101500.png" in page
    assert 'class="saved-at' not in client.get(f"/samples/{sample.id}/analyses/{entry.id}/edit").text

    # Going on writing: saved again, still here; the main button goes back to the sample
    edit = f"/samples/{sample.id}/analyses/{entry.id}/edit"
    r = client.post(edit, data={"type_id": str(xrd.id), "notes": "Aligned on Si 004\nPeak at 33°", "stay": "1"})
    assert r.headers["location"].startswith(edit + "?saved=1")
    assert _analysis(sample.id)[0].notes == "Aligned on Si 004\nPeak at 33°"
    r = client.post(edit, data={"type_id": str(xrd.id), "notes": "Done", "stay": ""})
    assert r.status_code == 303 and r.headers["location"] == f"/samples/{sample.id}#analysis-{entry.id}"



# ── Procedures and study notes: Save stays, and a pasted screenshot is linked in the Markdown ──

def _shot(name="screenshot_2026-12-09_101500.png"):
    return {"photos": (name, _png(), "image/png")}


def test_procedure_save_stays_and_links_the_pasted_screenshot(world):
    client = world.client(world.user("proc-stay"))
    form = client.get("/procedures/new").text
    assert 'class="save-stay' in form and 'id="procedure-photos"' in form
    text = "1. Align\n\n![screenshot_2026-12-09_101500](pasted:screenshot_2026-12-09_101500.png)\n\n" \
           "![gone](pasted:screenshot_taken_out.png)\n\n2. Scan"
    r = client.post("/procedures/new", data={"title": "Rocking curve", "visibility": "team", "text": text,
                                             "stay": "1"}, files=_shot())
    assert r.status_code == 303
    proc_id = int(re.search(r"/procedures/(\d+)/edit\?saved=1$", r.headers["location"]).group(1))
    page = client.get(f"/procedures/{proc_id}/edit?saved=1").text
    assert 'class="saved-at' in page
    photo_id = int(re.search(r'class="figure-insert[^"]*" data-id="(\d+)"', page).group(1))
    assert f"1. Align\n\n![screenshot_2026-12-09_101500](/files/{photo_id})\n\n2. Scan" in page
    assert "pasted:screenshot_taken_out" not in page

    r = client.post(f"/procedures/{proc_id}/edit", data={"title": "Rocking curve", "visibility": "team", "text": "x"})
    assert r.headers["location"] == f"/procedures/{proc_id}"


def test_study_note_save_stays_and_links_the_pasted_screenshot(world):
    from tests.test_studies import _study
    client = world.client(world.user("note-stay"))
    study_id = _study(client)
    page = client.get(f"/studies/{study_id}").text
    assert 'class="save-stay' in page and 'id="study-note-photos"' in page and 'class="saved-at' not in page

    r = client.post(f"/studies/{study_id}/notes", data={
        "text": "Peak shift:\n\n![shot](pasted:screenshot_2026-12-09_101500.png)", "stay": "1"}, files=_shot())
    m = re.search(rf"/studies/{study_id}/notes/(\d+)/edit\?saved=1$", r.headers["location"])
    assert r.status_code == 303 and m
    edit = f"/studies/{study_id}/notes/{m.group(1)}/edit"
    form = client.get(edit + "?saved=1").text
    assert 'class="saved-at' in form and re.search(r"!\[shot\]\(/files/\d+\)", form)

    r = client.post(edit, data={"text": "Peak shift, done", "stay": "1"})
    assert r.headers["location"] == edit + "?saved=1"
    r = client.post(edit, data={"text": "Peak shift, done"})
    assert r.headers["location"] == f"/studies/{study_id}#note-{m.group(1)}"

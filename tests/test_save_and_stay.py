"""Taking notes during an analysis: "Save" next to Notes saves and comes back to the form,
and a pasted screenshot arrives as one of the photos."""
import io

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
    assert 'id="save-stay"' in form and 'name="stay"' in form and "Saved" not in form

    r = client.post(f"/samples/{sample.id}/analyses/new",
                    data={"type_id": str(xrd.id), "notes": "Aligned on Si 004", "stay": "1"},
                    files={"photos": ("screenshot_2026-12-09_101500.png", _png(), "image/png")})
    assert r.status_code == 303
    entry, atts = _analysis(sample.id)
    assert r.headers["location"] == f"/samples/{sample.id}/analyses/{entry.id}/edit?saved=1#notes"
    assert entry.notes == "Aligned on Si 004"
    assert [a.original_filename for a in atts] == ["screenshot_2026-12-09_101500.png"]

    page = client.get(f"/samples/{sample.id}/analyses/{entry.id}/edit?saved=1").text
    assert 'id="saved-at"' in page and "screenshot_2026-12-09_101500.png" in page
    assert 'id="saved-at"' not in client.get(f"/samples/{sample.id}/analyses/{entry.id}/edit").text

    # Going on writing: saved again, still here; the main button goes back to the sample
    edit = f"/samples/{sample.id}/analyses/{entry.id}/edit"
    r = client.post(edit, data={"type_id": str(xrd.id), "notes": "Aligned on Si 004\nPeak at 33°", "stay": "1"})
    assert r.headers["location"].startswith(edit + "?saved=1")
    assert _analysis(sample.id)[0].notes == "Aligned on Si 004\nPeak at 33°"
    r = client.post(edit, data={"type_id": str(xrd.id), "notes": "Done", "stay": ""})
    assert r.status_code == 303 and r.headers["location"] == f"/samples/{sample.id}#analysis-{entry.id}"


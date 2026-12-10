"""Duplicating an analysis onto other samples (/samples/{id}/analyses/{aid}/duplicate)."""
from datetime import date

from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import Analysis, AnalysisType
from tests.loop import run


def _analysis(sample, **fields):
    async def make():
        async with AsyncSessionLocal() as db:
            kind = (await db.execute(select(AnalysisType).order_by(AnalysisType.id).limit(1))).scalar_one()
            a = Analysis(sample_id=sample.id, analysis_type_id=kind.id, position=1, **fields)
            db.add(a)
            await db.commit()
            return a.id, kind.id
    return run(make())


def _analyses(sample):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Analysis).where(Analysis.sample_id == sample.id)
                                     .order_by(Analysis.id))).scalars().all()
    return run(go())


def test_the_form_starts_from_the_original_but_not_its_date_or_notes(world):
    owner = world.user("dup-form")
    sample = world.sample(owner)
    other = world.sample(owner)
    aid, type_id = _analysis(sample, parameters={"beam": "Cu Ka"}, notes="peak at 34", location="Lab 2",
                             performed_at=date(2026, 3, 4))
    c = world.client(owner)
    assert f"/samples/{sample.id}/analyses/{aid}/duplicate" in c.get(f"/samples/{sample.id}").text
    html = c.get(f"/samples/{sample.id}/analyses/{aid}/duplicate").text
    assert f'action="/samples/{sample.id}/analyses/{aid}/duplicate"' in html
    assert f'value="{type_id}" data-place' in html and "selected" in html.split(f'value="{type_id}" data-place')[1][:80]
    assert "beam: Cu Ka" in html          # parameters (here an extra one)
    assert "peak at 34" not in html       # notes aren't copied
    assert 'value="2026-03-04"' not in html   # nor the date
    # the original's sample can get a copy too; the other sample is offered
    assert f'name="run_samples" value="{sample.id}"' in html
    assert f'name="run_samples" value="{other.id}"' in html


def test_copies_go_only_on_the_samples_ticked_as_a_new_run(world):
    owner = world.user("dup-save")
    source, a, b = world.sample(owner), world.sample(owner), world.sample(owner)
    aid, type_id = _analysis(source, parameters={"beam": "Cu Ka"}, run_id="oldrun")
    c = world.client(owner)
    r = c.post(f"/samples/{source.id}/analyses/{aid}/duplicate",
               data={"type_id": str(type_id), "params_extra": "beam: Cu Ka", "location": "Lab 2",
                     "run_samples": [str(a.id), str(b.id)]})
    assert r.status_code == 303
    assert len(_analyses(source)) == 1   # the original's sample gets nothing unless ticked
    (copy_a,), (copy_b,) = _analyses(a), _analyses(b)
    for copy in (copy_a, copy_b):
        assert copy.parameters == {"beam": "Cu Ka"} and copy.location == "Lab 2"
    assert copy_a.run_id and copy_a.run_id == copy_b.run_id != "oldrun"


def test_nothing_ticked_or_samples_one_cant_edit(world):
    owner, viewer = world.user("dup-owner"), world.user("dup-viewer")
    source = world.sample(owner, shared_view=[viewer])
    theirs, mine = world.sample(owner), world.sample(viewer)
    aid, type_id = _analysis(source)
    c = world.client(viewer)
    # a viewer can copy it, but only onto samples they can edit
    assert c.get(f"/samples/{source.id}/analyses/{aid}/duplicate").status_code == 200
    r = c.post(f"/samples/{source.id}/analyses/{aid}/duplicate", data={"type_id": str(type_id)})
    assert r.status_code == 400
    r = c.post(f"/samples/{source.id}/analyses/{aid}/duplicate",
               data={"type_id": str(type_id), "run_samples": [str(theirs.id), str(source.id)]})
    assert r.status_code == 400 and _analyses(theirs) == [] and len(_analyses(source)) == 1
    r = c.post(f"/samples/{source.id}/analyses/{aid}/duplicate",
               data={"type_id": str(type_id), "run_samples": [str(mine.id)]})
    assert r.status_code == 303 and len(_analyses(mine)) == 1


def test_someone_who_cant_see_the_sample_cant_copy(world):
    owner, stranger = world.user("dup-private"), world.user("dup-stranger")
    source = world.sample(owner)
    aid, _ = _analysis(source)
    assert world.client(stranger).get(f"/samples/{source.id}/analyses/{aid}/duplicate").status_code == 403

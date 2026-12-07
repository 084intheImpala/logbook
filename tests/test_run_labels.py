""""Also add to other samples": pieces show their sample's label too."""
from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import ProcessStep, ProcessStepType, Sample
from backend.seed import seed_types
from tests.loop import run


def _piece(parent, label):
    async def go():
        async with AsyncSessionLocal() as db:
            await seed_types(db)
            cut_type = (await db.execute(select(ProcessStepType.id).where(ProcessStepType.name == "Cut"))).scalar_one()
            step = ProcessStep(sample_id=parent.id, step_type_id=cut_type, position=50)
            db.add(step)
            await db.flush()
            piece = Sample(code=f"{parent.code}-{label}", owner_id=parent.owner_id, cut_step_id=step.id,
                           label=label, visibility="personal")
            db.add(piece)
            await db.commit()
            return piece
    return run(go())


def test_pieces_in_the_run_picker_show_the_label_chain(world):
    owner = world.user("runlabel")
    film = world.sample(owner, label="ITO on glass")
    piece = _piece(film, "A")
    sub = _piece(piece, "A2")
    unlabelled = _piece(film, "")
    other = world.sample(owner, label="Other film")
    html = world.client(owner).get(f"/samples/{other.id}/steps/new").text
    assert "ITO on glass › A</span>" in html
    assert "ITO on glass › A › A2</span>" in html
    assert f'data-search="{unlabelled.code.lower()} ito on glass"' in html

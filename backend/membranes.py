"""Membranes put on a sample: the "Add membranes" step (lineage.MEMBRANES_TYPE_NAME).

Ion implanting a bulk piece (usually one taken out of a bulk set's box, backend/bulk_sets.py) lets
thin membranes be lifted off it; they are then put on other samples. The step goes on the sample
that receives them and names the pieces they came from and how many from each
(models.MembraneSource). The receiving sample's film stack gets a membrane layer of the pieces'
material (layers.stack); each source piece's page lists where its membranes went.
"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend import timeline as tl
from backend.auth import can_view
from backend.lineage import MEMBRANES_TYPE_NAME
from backend.models import MembraneSource, ProcessStep, ProcessStepType, Sample
from backend.seed_data import PROCESS_STEP_TYPES

IMPLANT_TYPE_NAME = "Ion Implantation"
MAX_COUNT = 1000


class MembraneError(Exception):
    def __init__(self, text: str, **values):
        super().__init__(text)
        self.text, self.values = text, values


async def step_type(db: AsyncSession) -> ProcessStepType:
    found = (await db.execute(select(ProcessStepType).where(ProcessStepType.name == MEMBRANES_TYPE_NAME))).scalar_one_or_none()
    if found is None:   # renamed or deleted by an admin: recreate it
        found = ProcessStepType(**next(t for t in PROCESS_STEP_TYPES if t["name"] == MEMBRANES_TYPE_NAME))
        db.add(found)
        await db.flush()
    return found


async def sources_of(db: AsyncSession, step_ids) -> dict[int, list[MembraneSource]]:
    """Step id → where its membranes came from."""
    step_ids = list(step_ids)
    out: dict[int, list[MembraneSource]] = {}
    if step_ids:
        for row in (await db.execute(select(MembraneSource).where(MembraneSource.step_id.in_(step_ids))
                                     .order_by(MembraneSource.id))).scalars():
            out.setdefault(row.step_id, []).append(row)
    return out


async def given(db: AsyncSession, sample_id: int) -> list[dict]:
    """Where the membranes taken from `sample_id` went: [{sample, step, count}], by date."""
    rows = (await db.execute(select(MembraneSource, ProcessStep, Sample)
                             .join(ProcessStep, ProcessStep.id == MembraneSource.step_id)
                             .join(Sample, Sample.id == ProcessStep.sample_id)
                             .where(MembraneSource.source_sample_id == sample_id))).all()
    out = [{"sample": s, "step": step, "count": m.count} for m, step, s in rows]
    out.sort(key=lambda r: (r["step"].performed_at is None, r["step"].performed_at or 0, r["step"].id))
    return out


async def implantations(db: AsyncSession, sample_ids) -> dict[int, list[ProcessStep]]:
    """Sample id → its own Ion Implantation steps (done, not planned)."""
    sample_ids = list(sample_ids)
    out: dict[int, list[ProcessStep]] = {}
    if sample_ids:
        rows = await db.execute(select(ProcessStep).join(ProcessStepType).options(selectinload(ProcessStep.step_type))
                                .where(ProcessStepType.name == IMPLANT_TYPE_NAME, ProcessStep.sample_id.in_(sample_ids),
                                       ProcessStep.planned.is_(False)).order_by(ProcessStep.position))
        for step in rows.scalars():
            out.setdefault(step.sample_id, []).append(step)
    return out


async def candidates(db: AsyncSession, user, target: Sample, keep=()) -> list[dict]:
    """Bulk samples the membranes could come from, that `user` can see (and those in `keep`, already
    named on the step): implanted ones first, then by ID. [{sample, implants: [summary]}]."""
    from backend.layers import summary
    keep = set(keep)
    rows = (await db.execute(select(Sample).where(Sample.sample_type == "bulk", Sample.id != target.id)
                             .order_by(Sample.code))).scalars().all()
    rows = [s for s in rows if s.id in keep or can_view(user, s)]
    implants = await implantations(db, [s.id for s in rows])
    out = [{"sample": s, "implants": [summary(step) for step in implants.get(s.id, [])]} for s in rows]
    out.sort(key=lambda c: not c["implants"])
    return out


async def save(db: AsyncSession, user, sample: Sample, step: ProcessStep | None, sources: dict[int, int],
               params: dict, performed_at, notes: str, location: str | None = None) -> ProcessStep:
    """Add (step None) or change the sample's Add membranes step and its sources ({source sample id: count});
    who did it is set by the caller (performers.apply_performer). Only bulk samples `user` can see may be
    sources (or ones already on the step). Raises MembraneError. Flushed, not committed."""
    sources = {sid: n for sid, n in sources.items() if n > 0}
    if not sources:
        raise MembraneError("Say which piece the membranes came from, and how many.")
    if any(n > MAX_COUNT for n in sources.values()):
        raise MembraneError("At most {n} membranes from one piece.", n=MAX_COUNT)
    before = {m.source_sample_id: m for m in (await sources_of(db, [step.id])).get(step.id, [])} if step else {}
    for sid in sources:
        src = await db.get(Sample, sid)
        if src is None or src.id == sample.id or src.sample_type != "bulk" or (
                sid not in before and not can_view(user, src)):
            raise MembraneError("The membranes must come from a bulk sample you can see.")
    new, moved = step is None, step is not None and step.performed_at != performed_at
    if new:
        step = ProcessStep(sample_id=sample.id, step_type_id=(await step_type(db)).id)
        db.add(step)
    step.parameters = params or None
    step.performed_at, step.notes, step.location = performed_at, notes.strip() or None, location or None
    await db.flush()
    if new or moved:
        await tl.place_new(db, step)
    for sid, row in before.items():
        if sid not in sources:
            await db.delete(row)
    for sid, n in sources.items():
        if sid in before:
            before[sid].count = n
        else:
            db.add(MembraneSource(step_id=step.id, source_sample_id=sid, count=n))
    await db.flush()
    return step

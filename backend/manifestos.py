"""Manifestos (Catalogue → Manifestos, routers/manifestos.py): the printed sheet of samples filed together
in one sleeve, box or bag (routers/sleeve.py lays it out), saved when it is printed with where it is kept.

A sample is kept in one place, so it is in one manifesto at most. Filing it in a new one takes it out of
the old one, which is then marked `outdated`: its paper no longer says what is in it, until printed again.
Before that happens the page warns (`elsewhere`) and asks to confirm.
"""
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend import activity
from backend.models import BulkSet, Manifesto, ManifestoSample, Sample, StoragePlace, User


class Problem(Exception):
    """A message for the person (English, translated by the page), with values for its {placeholders}."""

    def __init__(self, text: str, **values):
        super().__init__(text)
        self.text, self.values = text, values


def can_delete(user: User, manifesto: Manifesto) -> bool:
    """Anyone may file samples and reprint; only whoever made it, or an admin, may delete it."""
    return user.is_admin or manifesto.created_by_id == user.id


async def sample_ids(db: AsyncSession, manifesto_id: int) -> list[int]:
    return list((await db.execute(select(ManifestoSample.sample_id)
                                  .where(ManifestoSample.manifesto_id == manifesto_id)
                                  .order_by(ManifestoSample.position, ManifestoSample.id))).scalars())


async def counts(db: AsyncSession) -> dict[int, int]:
    rows = await db.execute(select(ManifestoSample.manifesto_id, func.count()).group_by(ManifestoSample.manifesto_id))
    return dict(rows.all())


async def of_sample(db: AsyncSession, sample_id: int) -> Manifesto | None:
    """The manifesto the sample is filed in, if any."""
    return (await db.execute(select(Manifesto).join(ManifestoSample, ManifestoSample.manifesto_id == Manifesto.id)
                             .where(ManifestoSample.sample_id == sample_id))).scalar_one_or_none()


async def elsewhere(db: AsyncSession, ids: list[int], manifesto_id: int | None = None) -> list[dict]:
    """The samples among `ids` already kept elsewhere: filed in another manifesto than `manifesto_id`, or kept
    loose in a place: [{sample, manifesto (None if loose), place}], in the order of `ids`."""
    if not ids:
        return []
    query = (select(Sample, Manifesto).join(ManifestoSample, ManifestoSample.sample_id == Sample.id)
             .join(Manifesto, Manifesto.id == ManifestoSample.manifesto_id).where(Sample.id.in_(ids)))
    if manifesto_id:
        query = query.where(Manifesto.id != manifesto_id)
    found = {s.id: {"sample": s, "manifesto": m, "place": m.place} for s, m in (await db.execute(query)).all()}
    filed = set((await db.execute(select(ManifestoSample.sample_id).where(ManifestoSample.sample_id.in_(ids)))).scalars())
    for s in (await db.execute(select(Sample).where(Sample.id.in_(ids), Sample.place_id.is_not(None)))).scalars():
        if s.id not in filed:
            found[s.id] = {"sample": s, "manifesto": None, "place": s.place}
    return [found[i] for i in ids if i in found]


async def places(db: AsyncSession) -> list[StoragePlace]:
    """The places, each followed by the boxes / drawers in it, by name."""
    every = list((await db.execute(select(StoragePlace))).scalars())
    inside: dict[int | None, list[StoragePlace]] = {}
    for p in every:
        inside.setdefault(p.parent_id, []).append(p)
    out = []
    for top in sorted(inside.get(None, []), key=lambda p: p.name.lower()):
        out.append(top)
        out += sorted(inside.get(top.id, []), key=lambda p: p.name.lower())
    return out


def within(place_id: int, places: list[StoragePlace]) -> set[int]:
    """The place and the boxes / drawers in it: what "kept in" it means when the manifestos are filtered by place."""
    return {place_id} | {p.id for p in places if p.parent_id == place_id}


async def chosen_place(db: AsyncSession, place_id: int | str | None, sub_place_id: int | str | None = None) -> StoragePlace | None:
    """The place picked on a form: the box / drawer if one was chosen (it must be in the place), else the place."""
    def number(v):
        return int(v) if v not in (None, "") and str(v).isdigit() else None
    place = await db.get(StoragePlace, number(place_id)) if number(place_id) else None
    sub = await db.get(StoragePlace, number(sub_place_id)) if number(sub_place_id) else None
    if sub is not None and (place is None or sub.parent_id == place.id):
        return sub
    return place


async def find_place(db: AsyncSession, ref: str) -> StoragePlace | None:
    """A place by id or by its label ("Marco Peres' office › Box A"; also "… > Box A"), for the API."""
    ref = (ref or "").strip()
    if ref.isdigit():
        return await db.get(StoragePlace, int(ref))
    wanted = [part.strip().lower() for part in ref.replace(">", "›").split("›")]
    for p in await places(db):
        if [part.strip().lower() for part in p.label.split("›")] == wanted:
            return p
    return None


async def add_place(db: AsyncSession, name: str, parent_id: int | None = None) -> StoragePlace:
    """A new place, or a box / drawer in `parent_id` (itself a place, not a box: one level)."""
    name = " ".join((name or "").split())[:120]
    if not name:
        raise Problem("Give the place a name.")
    parent = await db.get(StoragePlace, parent_id) if parent_id else None
    if parent_id and (parent is None or parent.parent_id is not None):
        raise Problem("A box or drawer goes in a place, not in another box.")
    clash = (await db.execute(select(StoragePlace).where(
        StoragePlace.parent_id.is_(None) if parent is None else StoragePlace.parent_id == parent.id))).scalars()
    if any(p.name.lower() == name.lower() for p in clash):
        raise Problem("There is already a place called {name} there.", name=name)
    place = StoragePlace(name=name, parent_id=parent.id if parent else None, parent=parent)
    db.add(place)
    await db.flush()
    return place


def retitle(manifesto: Manifesto, title: str) -> None:
    """A new title. Once printed, it is marked changed (not outdated: the samples on its paper are still right)."""
    title = (title or "").strip()[:200]
    if title and title != manifesto.title:
        manifesto.title = title
        if manifesto.printed_at:
            manifesto.changed = True


async def keep_loose(db: AsyncSession, user: User, sample: Sample, place: StoragePlace | None) -> Manifesto | None:
    """Keep the sample loose in `place` (None: not known). Filed with a manifesto, it leaves it (that one then
    needs printing again), which is returned."""
    left = await of_sample(db, sample.id)
    if left is not None and place is not None:
        await db.execute(delete(ManifestoSample).where(ManifestoSample.sample_id == sample.id))
        left.outdated = True
        activity.log(db, user, "manifesto_moved", sample.code or f"#{sample.id}",
                     detail=f"“{left.title}” ({left.storage}) → {place.label}")
    sample.place_id, sample.place = (place.id, place) if place else (None, None)
    await db.flush()
    return left if place is not None else None


async def rename_place(db: AsyncSession, place: StoragePlace, name: str) -> None:
    """A new name for a place (its manifestos, and their samples' pages, follow)."""
    name = " ".join((name or "").split())[:120]
    if not name:
        raise Problem("Give the place a name.")
    same_level = (await db.execute(select(StoragePlace).where(
        StoragePlace.parent_id.is_(None) if place.parent_id is None else StoragePlace.parent_id == place.parent_id,
        StoragePlace.id != place.id))).scalars()
    if any(p.name.lower() == name.lower() for p in same_level):
        raise Problem("There is already a place called {name} there.", name=name)
    place.name = name
    await db.flush()


async def remove_place(db: AsyncSession, place: StoragePlace) -> None:
    """Delete a place nothing is kept in (no manifesto, no box in it)."""
    used = (await db.execute(select(func.count()).select_from(Manifesto).where(Manifesto.place_id == place.id))).scalar()
    used += (await db.execute(select(func.count()).select_from(Sample).where(Sample.place_id == place.id))).scalar()
    used += (await db.execute(select(func.count()).select_from(BulkSet).where(BulkSet.place_id == place.id))).scalar()
    inner = (await db.execute(select(func.count()).select_from(StoragePlace).where(StoragePlace.parent_id == place.id))).scalar()
    if used or inner:
        raise Problem("{place} is still in use: move what is kept there first.", place=place.label)
    await db.delete(place)
    await db.flush()


async def save(db: AsyncSession, user: User, ids: list[int], title: str, place: StoragePlace | None, notes: str | None = None,
               manifesto: Manifesto | None = None, move: bool = False, printed: bool = True) -> Manifesto:
    """Save a manifesto (a new one, or `manifesto` with its samples replaced by `ids`, in that order).
    Samples filed in another manifesto move here only with `move`; that one is then outdated.
    `printed`: it is being printed now (so it is up to date)."""
    title = (title or "").strip()
    if place is None:
        raise Problem("Choose where these samples will be kept.")
    ids = list(dict.fromkeys(ids))
    found = set((await db.execute(select(Sample.id).where(Sample.id.in_(ids)))).scalars()) if ids else set()
    ids = [i for i in ids if i in found]
    if not ids:
        raise Problem("A manifesto needs at least one sample.")
    others = await elsewhere(db, ids, manifesto.id if manifesto else None)
    if others and not move:
        raise Problem("{n} of these samples are already kept elsewhere: confirm to move them here.", n=len(others))

    if manifesto is None:
        manifesto = Manifesto(created_by_id=user.id, title="")
        db.add(manifesto)
    manifesto.title = title[:200] or "Manifesto"
    manifesto.place_id, manifesto.place = place.id, place
    if notes is not None:
        manifesto.notes = notes.strip() or None
    await db.flush()

    # Samples it had that are no longer on it, and samples taken from other manifestos
    old = await sample_ids(db, manifesto.id)
    dropped = [i for i in old if i not in ids]
    if dropped or [i for i in old if i in ids] != [i for i in ids if i in old]:
        manifesto.outdated = True   # its paper no longer matches (printed again below if `printed`)
    moved_from: dict[int, list[str]] = {}
    for o in others:
        if o["manifesto"] is not None:
            moved_from.setdefault(o["manifesto"].id, []).append(o["sample"].code or f"#{o['sample'].id}")
    # filed with this manifesto, a sample is kept where it is: no place of its own
    await db.execute(update(Sample).where(Sample.id.in_(ids)).values(place_id=None))
    await db.execute(delete(ManifestoSample).where(ManifestoSample.sample_id.in_(ids)))
    await db.execute(delete(ManifestoSample).where(ManifestoSample.manifesto_id == manifesto.id))
    await db.flush()
    for position, sample_id in enumerate(ids):
        db.add(ManifestoSample(manifesto_id=manifesto.id, sample_id=sample_id, position=position))
    for other_id, codes in moved_from.items():
        other = await db.get(Manifesto, other_id)
        other.outdated = True
        activity.log(db, user, "manifesto_moved", ", ".join(codes),
                     detail=f"“{other.title}” ({other.storage}) → “{manifesto.title}” ({manifesto.storage})")
    if printed:
        manifesto.printed_at = datetime.now().replace(microsecond=0)
        manifesto.outdated = manifesto.changed = False
    await db.flush()
    return manifesto


async def printed(db: AsyncSession, manifesto: Manifesto) -> None:
    """It was printed again: its paper says what is in it."""
    manifesto.printed_at = datetime.now().replace(microsecond=0)
    manifesto.outdated = manifesto.changed = False
    await db.flush()


async def remove(db: AsyncSession, manifesto: Manifesto) -> None:
    """Delete it: its samples are no longer filed anywhere."""
    await db.execute(delete(ManifestoSample).where(ManifestoSample.manifesto_id == manifesto.id))
    await db.delete(manifesto)
    await db.flush()


async def contents(db: AsyncSession, user: User, place: StoragePlace) -> list[dict]:
    """What is kept in a place, for its box sheet (/manifestos/places/{id}): a section for the place itself, then one
    for each box / drawer in it (a box has none of its own). Each section: `place`, `sets` (the bulk sets' boxes kept
    there, by code and note: `set`, `in_box`, `out` = its pieces that are samples, out of the box), `manifestos`
    (with `count`) and `samples` (kept loose: those the viewer can see; `hidden` counts the others)."""
    from backend import bulk_sets
    from backend.auth import can_view
    every = await places(db)
    ids = [place.id] + [p.id for p in every if p.parent_id == place.id]
    by_id = {p.id: p for p in every}
    sections = {i: {"place": by_id.get(i, place), "sets": [], "manifestos": [], "samples": [], "hidden": 0} for i in ids}
    piece_counts = await bulk_sets.counts(db)
    for s in (await db.execute(select(BulkSet).where(BulkSet.place_id.in_(ids)))).scalars():
        out = [p for p in await bulk_sets.pieces(db, s.id) if not p.in_box]
        sections[s.place_id]["sets"].append({"set": s, "out": out,
                                             "in_box": bulk_sets.in_box(s, piece_counts.get(s.id, {}).get("out", 0))})
    manifesto_counts = await counts(db)
    for m in (await db.execute(select(Manifesto).where(Manifesto.place_id.in_(ids)))).scalars():
        sections[m.place_id]["manifestos"].append({"manifesto": m, "count": manifesto_counts.get(m.id, 0)})
    for s in (await db.execute(select(Sample).where(Sample.place_id.in_(ids)))).scalars():
        if can_view(user, s):
            sections[s.place_id]["samples"].append(s)
        else:
            sections[s.place_id]["hidden"] += 1
    for sec in sections.values():
        sec["sets"].sort(key=lambda r: ((r["set"].storage_note or "").lower(), r["set"].code))
        sec["manifestos"].sort(key=lambda r: r["manifesto"].title.lower())
        sec["samples"].sort(key=lambda s: s.code or "")
    return [sections[i] for i in ids]

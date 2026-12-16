"""Boxes of substrate pieces, "bulk sets" in the code (routers/bulk_sets.py; models.BulkSet). They live in the
substrate library: each box holds one kind (`substrate_id`, e.g. Gallium oxide), and Catalogue → Substrates lists
each kind with its boxes.

A box has its code, as written on it, the specs of what is in it (doping, orientation, size…) and how many pieces
it came with, and belongs to a team (e.g. WBS): the pieces in the box are the team's, ready to use. They are a
count, not samples. Taking pieces out makes each one a sample, on the box's kind of substrate, owned by a person
or kept by the team: used as it is, a bulk sample <code>-<n> (the lowest numbers free), with a timeline of its own
(an implantation, the membranes taken from it…); to grow a film on, a thin-film sample with its owner's usual ID
(<initials>-<year>-<n>), still piece <n> of the box. A piece can go back in the box: an unused one is deleted,
which frees its number; a used one stays a sample, owned by the team, marked in_box, and can be taken out again.

A bulk sample already in the logbook (from before the set was added) can be linked to the set as one
of its pieces (`link`): it keeps its own ID, gets the lowest free number and uses up one unused piece;
`unlink` undoes it. Put back in the box, a linked sample is always kept (it was never the box's to delete).

Pieces delivered but not found (lost, or taken without being recorded) are `missing_count`: they are not in
the box. A sample already in the logbook that is linked to the set was such a piece: linking takes it off the
missing count (or, with none missing, off the unused pieces); unlinking puts it back on the missing count.

In the box = the set's initial count − the pieces out (in_box false) − the missing ones. Taking and putting back is for
the set's team and admins; whoever added the set, its team and admins change its details.
"""
import re

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.activity import log as log_activity
from backend.models import (Analysis, Attachment, BulkSet, MembraneSource, ProcessStep, Project, Sample, StoragePlace, StudySample,
                            Substrate, Team, User)
from backend.sample_ids import retired_codes

CODE_RE = re.compile(r"^[A-Z0-9](?:[A-Z0-9-]{0,18}[A-Z0-9])?$")
SAMPLE_PREFIX_RE = re.compile(r"^[A-Z0-9]{2,6}-\d{4}(-|$)")   # looks like a generated sample ID, or its start
MAX_TAKE = 200
FILES = "bulk_set"   # Attachment.entity_type of a set's own files (spec sheets, photos of the box)


class BulkError(Exception):
    """A message (English, with {placeholders}) and its values, for t() on the pages."""

    def __init__(self, text: str, **values):
        super().__init__(text)
        self.text, self.values = text, values


def normalize_code(text: str) -> str:
    return re.sub(r"\s+", "-", (text or "").strip().upper())


def piece_code(bulk_set: BulkSet, n: int) -> str:
    return f"{bulk_set.code}-{n}"


def _teams(user: User) -> set[int]:
    return {m.team_id for m in user.memberships}


def can_use(user: User | None, bulk_set: BulkSet) -> bool:
    """Take pieces out of the box and put them back: the set's team, and admins
    (a set without a team: whoever added it)."""
    if user is None:
        return False
    if user.is_admin:
        return True
    if bulk_set.team_id is not None:
        return bulk_set.team_id in _teams(user)
    return bulk_set.created_by_id == user.id


def can_edit(user: User | None, bulk_set: BulkSet) -> bool:
    """Change the set's details: whoever added it, its team, admins."""
    return user is not None and (can_use(user, bulk_set) or bulk_set.created_by_id == user.id)


async def code_error(db: AsyncSession, code: str, set_id: int | None = None) -> BulkError | None:
    """Why `code` can't be a set's code, or None. Its pieces are <code>-<n>, so it mustn't be
    taken by another set, be someone's initials or a project's or team's prefix, look like the
    start of a sample ID, or start any sample ID already given (other than this set's pieces)."""
    if not CODE_RE.match(code):
        return BulkError("The code must be 1 to 20 capital letters, digits or dashes (e.g. LN-24-03).")
    if SAMPLE_PREFIX_RE.match(code):
        return BulkError("{code} looks like the start of a sample ID; choose another code.", code=code)
    other = (await db.execute(select(BulkSet).where(BulkSet.code == code, BulkSet.id != (set_id or 0)))).scalar_one_or_none()
    if other:
        return BulkError("The code {code} is already another bulk set's.", code=code)
    user = (await db.execute(select(User).where(User.initials == code))).scalar_one_or_none()
    if user:
        return BulkError("{code} are {name}'s initials; choose another code.", code=code, name=user.display_name)
    if (await db.execute(select(Project).where(Project.code == code))).scalar_one_or_none():
        return BulkError("The code {code} is a partner project's code; choose another.", code=code)
    from backend.sample_import import team_prefix
    if any(team_prefix(t) == code for t in (await db.execute(select(Team))).scalars()):
        return BulkError("The code {code} is a team's prefix; choose another.", code=code)
    clash = (await db.execute(select(Sample.code).where(
        or_(Sample.code == code, Sample.code.like(f"{code}-%")),
        or_(Sample.bulk_set_id.is_(None), Sample.bulk_set_id != (set_id or 0))).limit(1))).scalar()
    if clash or any(c == code or c.startswith(f"{code}-") for c in await retired_codes(db)):
        return BulkError("Sample {sample} already starts with {code}; choose another code.",
                         code=code, sample=clash or code)
    return None


async def pieces(db: AsyncSession, set_id: int) -> list[Sample]:
    """The set's pieces that are samples (out, or used and put back), by number."""
    return list((await db.execute(select(Sample).where(Sample.bulk_set_id == set_id)
                                  .order_by(Sample.bulk_piece_no, Sample.id))).scalars())


async def counts(db: AsyncSession) -> dict[int, dict]:
    """Set id → {"out": pieces out, "back": used pieces put back}, for the list."""
    out: dict[int, dict] = {}
    for set_id, in_box, n in (await db.execute(select(Sample.bulk_set_id, Sample.in_box, func.count())
                                               .where(Sample.bulk_set_id.is_not(None))
                                               .group_by(Sample.bulk_set_id, Sample.in_box))).all():
        row = out.setdefault(set_id, {"out": 0, "back": 0})
        row["back" if in_box else "out"] += n
    return out


def in_box(bulk_set: BulkSet, out: int) -> int:
    """How many are in the box: those never taken out and the used ones put back, less the missing ones."""
    return max(bulk_set.initial_count - out - (bulk_set.missing_count or 0), 0)


def fresh(bulk_set: BulkSet, made: int) -> int:
    """How many never-used pieces are in the box (`made`: the set's pieces that are samples)."""
    return max(bulk_set.initial_count - made - (bulk_set.missing_count or 0), 0)


async def used(db: AsyncSession, sample: Sample) -> bool:
    """Has anything happened to the piece: an entry of its own, a file, a study, membranes taken from it?"""
    checks = (
        select(ProcessStep.id).where(ProcessStep.sample_id == sample.id),
        select(Analysis.id).where(Analysis.sample_id == sample.id),
        select(Attachment.id).where(Attachment.entity_type == "sample", Attachment.entity_id == sample.id),
        select(StudySample.id).where(StudySample.sample_id == sample.id),
        select(MembraneSource.id).where(MembraneSource.source_sample_id == sample.id),
    )
    for query in checks:
        if (await db.execute(query.limit(1))).first():
            return True
    return False


async def take(db: AsyncSession, user: User, bulk_set: BulkSet, count: int, owner: User | None,
               keep_in_team: bool = False, returned: list[Sample] = (), film: bool = False) -> list[Sample]:
    """Take `count` new pieces out of the box, and the used pieces in `returned` (put back earlier), for
    `owner` (default `user`) or, `keep_in_team`, for the set's team. New pieces get the lowest free
    numbers, and the box's kind as their substrate: bulk samples <code>-<n>, or with `film` thin-film
    samples with the owner's (or the team's) usual ID. Logged. Flushed, not committed. Raises BulkError."""
    if not can_use(user, bulk_set):
        raise BulkError("Only the {team} team can take pieces out of this box.",
                        team=bulk_set.team.name if bulk_set.team else "?")
    if count < 0 or count > MAX_TAKE:
        raise BulkError("Take between 1 and {n} pieces at a time.", n=MAX_TAKE)
    existing = await pieces(db, bulk_set.id)
    available = fresh(bulk_set, len(existing))
    if count > available:
        raise BulkError("Only {n} unused pieces are in the box.", n=available)
    returned = [s for s in returned if s.bulk_set_id == bulk_set.id and s.in_box]
    if not count and not returned:
        raise BulkError("Say how many pieces to take out, or which ones.")
    if keep_in_team and bulk_set.team_id is None:
        raise BulkError("This set has no team to keep the pieces.")
    owner = None if keep_in_team else (owner or user)
    initials = None
    if film and count:
        if bulk_set.substrate_id is None:
            raise BulkError("Choose which substrate of the library this box holds first: a thin-film sample needs it.")
        if owner:
            initials = owner.initials
            if not initials:
                raise BulkError("{name} hasn't set their initials yet, so their samples can't get an ID.",
                                name=owner.display_name)
        else:
            from backend.sample_import import team_prefix
            initials = team_prefix(bulk_set.team) if bulk_set.team else None
            if not initials:
                raise BulkError("The team name {name} can't be used for sample IDs (it needs 2 to 6 letters or digits).",
                                name=bulk_set.team.name if bulk_set.team else "?")
    taken_numbers = {s.bulk_piece_no for s in existing}
    taken_codes = set((await db.execute(select(Sample.code).where(Sample.code.like(f"{bulk_set.code}-%")))).scalars())
    taken_codes |= await retired_codes(db)
    made, n = [], 0
    while len(made) < count:
        n += 1
        if n in taken_numbers or (not film and piece_code(bulk_set, n) in taken_codes):
            continue
        if film:
            from backend.sample_ids import next_code
            piece = Sample(code=await next_code(db, initials), sample_type="thin_film")
        else:
            piece = Sample(code=piece_code(bulk_set, n), sample_type="bulk")
        piece.bulk_set_id, piece.bulk_piece_no, piece.substrate_id = bulk_set.id, n, bulk_set.substrate_id
        piece.substrate_dimensions, piece.visibility = bulk_set.size, "team"
        db.add(piece)
        made.append(piece)
        if film:
            await db.flush()   # the next ID is worked out from those given
    for piece in made + list(returned):
        piece.in_box = False
        piece.owner_id, piece.owner_team_id = (owner.id, None) if owner else (None, bulk_set.team_id)
        piece.requested_by_id = None
    await db.flush()
    whom = owner.display_name if owner else (bulk_set.team.name if bulk_set.team else "—")
    codes = [p.code for p in made + list(returned)]
    log_activity(db, user, "bulk_taken", ", ".join(codes), owner, f"{bulk_set.code} → {whom}")
    return made + list(returned)


def linked(piece: Sample) -> bool:
    """Is this piece a sample that was already in the logbook, linked to the set (its own ID kept)?
    (A thin-film piece has its owner's ID, but was taken out of the box: not linked.)"""
    return bool(piece.bulk_set and piece.sample_type == "bulk"
                and piece.code != piece_code(piece.bulk_set, piece.bulk_piece_no))


async def link(db: AsyncSession, user: User, bulk_set: BulkSet, sample: Sample, number: int | None = None) -> int:
    """Make `sample` (a bulk sample already in the logbook) one of the set's pieces, out of the box, keeping
    its ID and owner: piece `number`, or the lowest free one. It was out of the box already: it comes off the
    missing count, or with none missing uses up one unused piece. Logged. Flushed,
    not committed; returns the number. Raises BulkError. (The caller checks the user may edit the sample.)"""
    if not can_use(user, bulk_set):
        raise BulkError("Only the {team} team can add pieces to this set.",
                        team=bulk_set.team.name if bulk_set.team else "?")
    if sample.bulk_set_id is not None:
        raise BulkError("{sample} is already a piece of {code}.", sample=sample.code,
                        code=sample.bulk_set.code if sample.bulk_set else "?")
    if sample.sample_type != "bulk":
        raise BulkError("Only a bulk sample can be a piece of a bulk set.")
    if sample.cut_step_id is not None:
        raise BulkError("{sample} was cut from another sample: link that one instead.", sample=sample.code)
    existing = await pieces(db, bulk_set.id)
    from_missing = (bulk_set.missing_count or 0) > 0
    if not from_missing and fresh(bulk_set, len(existing)) < 1:
        raise BulkError("No unused piece is left in the box: raise the number of pieces the set came with first.")
    taken = {s.bulk_piece_no for s in existing}
    if number is None:
        number = next(n for n in range(1, len(taken) + 2) if n not in taken)
    elif number < 1 or number > bulk_set.initial_count:
        raise BulkError("The piece number goes from 1 to {n}.", n=bulk_set.initial_count)
    elif number in taken:
        raise BulkError("Piece {n} of {code} is already in the logbook.", n=number, code=bulk_set.code)
    sample.bulk_set_id, sample.bulk_piece_no, sample.in_box = bulk_set.id, number, False
    sample.bulk_set = bulk_set
    if from_missing:
        bulk_set.missing_count -= 1
    await db.flush()
    log_activity(db, user, "bulk_linked", sample.code, sample.owner_id, f"{bulk_set.code}, piece {number}")
    return number


async def unlink(db: AsyncSession, user: User, piece: Sample) -> BulkSet:
    """Undo `link`: the sample stays as it is, no longer a piece of the set (its unused piece is back in the
    count). Only for linked samples, not pieces taken out of the box. It isn't in the box, so it goes on the
    missing count. Logged. Flushed; returns the set."""
    bulk_set = piece.bulk_set
    if bulk_set is None or not linked(piece):
        raise BulkError("{sample} isn't a sample linked to a bulk set.", sample=piece.code)
    if not can_use(user, bulk_set):
        raise BulkError("Only the {team} team can change this set's pieces.",
                        team=bulk_set.team.name if bulk_set.team else "?")
    log_activity(db, user, "bulk_unlinked", piece.code, piece.owner_id, bulk_set.code)
    piece.bulk_set_id, piece.bulk_piece_no, piece.in_box, piece.bulk_set = None, None, False, None
    bulk_set.missing_count = (bulk_set.missing_count or 0) + 1
    await db.flush()
    return bulk_set


async def put_back(db: AsyncSession, user: User, piece: Sample) -> str:
    """Put a piece back in its box: "deleted" if it was never used (its number is free again),
    "kept" otherwise (it stays a sample, the team's, in_box). Logged. Flushed, not committed."""
    bulk_set = piece.bulk_set
    if bulk_set is None or piece.in_box:
        raise BulkError("{sample} isn't a piece out of a bulk set's box.", sample=piece.code)
    if not can_use(user, bulk_set):
        raise BulkError("Only the {team} team can put pieces back in this box.",
                        team=bulk_set.team.name if bulk_set.team else "?")
    if (await db.execute(select(Sample.id).join(ProcessStep, Sample.cut_step_id == ProcessStep.id)
                         .where(ProcessStep.sample_id == piece.id).limit(1))).first():
        raise BulkError("{sample} was cut into pieces: it can't go back in the box.", sample=piece.code)
    if not linked(piece) and not await used(db, piece):
        log_activity(db, user, "bulk_returned", piece.code, piece.owner_id, f"{bulk_set.code} (unused, deleted)")
        from backend.routers.samples import delete_one
        await delete_one(db, piece, user, f"{bulk_set.code}: back in the box, unused")
        return "deleted"
    log_activity(db, user, "bulk_returned", piece.code, piece.owner_id, f"{bulk_set.code} (used, kept)")
    piece.in_box = True
    piece.owner_id, piece.owner_team_id, piece.requested_by_id = None, bulk_set.team_id, None
    await db.flush()
    return "kept"


def _float(text) -> float | None:
    text = str(text or "").strip().replace(",", ".")
    try:
        return float(text) if text else None
    except ValueError:
        return None


async def apply(db: AsyncSession, bulk_set: BulkSet, data: dict) -> BulkError | None:
    """Set the set's details from `data` (the form's or the API's fields, as text). Returns why they
    can't be saved, or None. The initial count can't go below the pieces already taken out of it."""
    from backend.models import POLISHING
    from backend.params import parse_date
    code = normalize_code(data.get("code", bulk_set.code or ""))
    if (error := await code_error(db, code, bulk_set.id)) is not None:
        return error
    if bulk_set.id and code != bulk_set.code and await pieces(db, bulk_set.id):
        return BulkError("Pieces were taken out of this set already: its code can't change.")
    kind = bulk_set.substrate
    if "substrate_id" in data:   # the library kind the box holds (resolved by the caller), or "" for none
        raw_kind = str(data["substrate_id"] or "").strip()
        kind = await db.get(Substrate, int(raw_kind)) if raw_kind.isdigit() else None
        if raw_kind and kind is None:
            return BulkError("No such substrate in the library.")
    material = str(data.get("material", bulk_set.material or "")).strip()
    if not material and kind:
        material = kind.material
    if not material:
        return BulkError("Say what the material is.")
    raw = str(data.get("initial_count", bulk_set.initial_count if bulk_set.initial_count is not None else "")).strip()
    if not raw.isdigit() or int(raw) > 100000:
        return BulkError("Say how many pieces the set came with.")
    made = len(await pieces(db, bulk_set.id)) if bulk_set.id else 0
    if int(raw) < made:
        return BulkError("{n} pieces are already out of the box (or were used): the set had at least that many.", n=made)
    missing = str(data.get("missing_count", bulk_set.missing_count or 0)).strip() or "0"
    if not missing.isdigit() or int(missing) > int(raw) - made:
        return BulkError("Missing pieces: from 0 to {n} (the pieces it came with, less those in the logbook).",
                         n=int(raw) - made)
    team_id = str(data.get("team_id", bulk_set.team_id or "")).strip()
    team = await db.get(Team, int(team_id)) if team_id.isdigit() else None
    if bulk_set.id and (kind.id if kind else None) != bulk_set.substrate_id:
        # its pieces were on the box's kind: they follow it to the new one
        for piece in await pieces(db, bulk_set.id):
            if piece.substrate_id in (None, bulk_set.substrate_id):
                piece.substrate_id = kind.id if kind else None
    bulk_set.substrate_id, bulk_set.substrate = (kind.id, kind) if kind else (None, None)
    bulk_set.code, bulk_set.material, bulk_set.initial_count = code, material[:100], int(raw)
    bulk_set.missing_count = int(missing)
    if str(data.get("count_known", "")).strip():   # sent (the form always sends it): is the count known?
        bulk_set.count_known = str(data["count_known"]).strip().lower() not in ("0", "false", "no", "off")
        if not bulk_set.count_known:
            bulk_set.missing_count = 0   # nothing to be missing from: the count is what was seen
    bulk_set.team_id = team.id if team else None
    if "storage" in data and "storage_note" not in data:   # the API's older name for where in the place
        data = {**data, "storage_note": data["storage"]}
    for key, size in (("orientation", 50), ("size", 100), ("supplier", 120), ("batch_no", 100), ("storage_note", 200)):
        if key in data:
            setattr(bulk_set, key, str(data[key] or "").strip()[:size] or None)
    if "place_id" in data:   # a place from the list (resolved by the caller), or "" for none
        place = await db.get(StoragePlace, int(data["place_id"])) if str(data["place_id"] or "").isdigit() else None
        bulk_set.place_id, bulk_set.place = (place.id, place) if place else (None, None)
    if "notes" in data:
        bulk_set.notes = str(data["notes"] or "").strip() or None
    if "thickness_um" in data:
        bulk_set.thickness_um = _float(data["thickness_um"])
    if "polishing" in data:
        bulk_set.polishing = data["polishing"] if data["polishing"] in POLISHING else None
    if "received_on" in data:
        bulk_set.received_on = parse_date(str(data["received_on"] or ""))
    return None


async def remove(db: AsyncSession, user: User, bulk_set: BulkSet) -> BulkError | None:
    """Delete the set and its files, unless pieces of it are samples. Logged."""
    from backend.utils import delete_attachment
    if n := len(await pieces(db, bulk_set.id)):
        return BulkError("Can't delete {code}: {n} of its pieces are in the logbook.", code=bulk_set.code, n=n)
    for att in (await db.execute(select(Attachment).where(Attachment.entity_type == FILES,
                                                          Attachment.entity_id == bulk_set.id))).scalars():
        await delete_attachment(att, db)
    log_activity(db, user, "bulk_set_deleted", bulk_set.code)
    await db.delete(bulk_set)
    await db.flush()
    return None


async def history(db: AsyncSession, piece_ids) -> dict[int, dict]:
    """Piece id → {"implants": [summary], "membranes": [{sample, count}]}, for the set's page."""
    from backend.layers import summary
    from backend.membranes import implantations
    piece_ids = list(piece_ids)
    out = {pid: {"implants": [], "membranes": []} for pid in piece_ids}
    for pid, steps in (await implantations(db, piece_ids)).items():
        out[pid]["implants"] = [summary(s) for s in steps]
    if piece_ids:
        rows = await db.execute(select(MembraneSource.source_sample_id, MembraneSource.count, Sample)
                                .join(ProcessStep, ProcessStep.id == MembraneSource.step_id)
                                .join(Sample, Sample.id == ProcessStep.sample_id)
                                .where(MembraneSource.source_sample_id.in_(piece_ids)))
        for pid, n, target in rows.all():
            out[pid]["membranes"].append({"sample": target, "count": n})
    return out


# ── A bulk piece that can't be placed: which set could it be from? ────────────

UNKNOWN_SET_TAG = "unknown bulk set"   # on a bulk sample from no set that could be found (owned by the team)


def _norm(text) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _orientation(text) -> str:
    """(010), 010, <010>, "010 " → 010; (-201) → -201."""
    return re.sub(r"[^0-9-]", "", str(text or ""))


def suggest(sets: list[BulkSet], dopant: str = "", orientation: str = "", thickness_um=None, written: str = "",
            limit: int = 10) -> list[tuple[BulkSet, list[str]]]:
    """The sets a piece could come from, best first, with why each matches: its material/dopant (`dopant`
    is looked for in the set's material, e.g. "Fe" or "undoped"), its orientation, its thickness (±15%), and
    what is written on the piece or its box, compared with the set's code (faded labels: a close match counts).
    A set that contradicts what is known (another orientation, another dopant) is left out."""
    from difflib import SequenceMatcher
    want_dop, want_ori, want_txt = _norm(dopant), _orientation(orientation), _norm(written)
    thick = _float(thickness_um)
    out = []
    for s in sets:
        score, why = 0.0, []
        material = _norm(s.material)
        if want_dop:
            if want_dop in material:
                score += 2
                why.append(s.material)
            elif "doping unknown" in (s.material or "") or "?" in (s.material or ""):
                score += 0.5
                why.append("doping not known")
            else:
                continue
        if want_ori:
            if s.orientation and _orientation(s.orientation) == want_ori:
                score += 2
                why.append(s.orientation)
            elif s.orientation:
                continue
            else:
                score += 0.25
                why.append("orientation not known")
        if thick and s.thickness_um:
            if abs(s.thickness_um - thick) <= 0.15 * s.thickness_um:
                score += 1
                why.append(f"{s.thickness_um:g} µm")
        if want_txt:
            code = _norm(s.code)
            ratio = max(SequenceMatcher(None, want_txt, code).ratio(),
                        1.0 if want_txt in code or code in want_txt else 0.0)
            if ratio >= 0.5:
                score += 3 * ratio
                why.append(f"“{written.strip()}” ≈ {s.code}")
        if score > 0:
            out.append((score, s, why))
    out.sort(key=lambda x: (-x[0], x[1].code))
    return [(s, why) for _, s, why in out[:limit]]


async def found(db: AsyncSession, user: User, bulk_set: BulkSet) -> Sample:
    """A piece of the set turned up outside its box (it was one of the missing ones, or the set's count
    wasn't known): record it as a piece, kept by the set's team, out of the box. Raises BulkError."""
    if not can_use(user, bulk_set):
        raise BulkError("Only the {team} team can add pieces to this set.",
                        team=bulk_set.team.name if bulk_set.team else "?")
    if bulk_set.missing_count:
        bulk_set.missing_count -= 1          # it was missing: now it's a sample, not in the box
    elif not bulk_set.count_known:
        bulk_set.initial_count += 1          # one more piece of a set whose count wasn't known
    elif fresh(bulk_set, len(await pieces(db, bulk_set.id))) < 1:
        raise BulkError("No unused piece is left in the box: raise the number of pieces the set came with first.")
    [piece] = await take(db, user, bulk_set, 1, None, keep_in_team=bulk_set.team_id is not None)
    return piece

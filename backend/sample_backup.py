"""A copy of each sample's record, kept next to its files as a backup.

`uploads/<sample ID>/sample.json` holds everything the database knows about
one sample: its details, who owns it and who it's shared with, the substrate
and project, the studies it is in, its own timeline (parameters, notes, who did it, when, the
files) and, for a piece, which Cut step it came from. If the database is
lost, `uploads/` still says what every file is and what was done.

A piece's inherited entries aren't repeated: they're in its parent's file,
and `cut_from` says where to look.

Studies get the same: `uploads/studies/<id>-<title>/study.json`, next to
their notes' files, holds the study's details, co-owners, samples (by ID),
references and notes (text, what each is about, files). So do procedures:
`uploads/procedures/<id>-<title>/procedure.json`, next to their files.

Files are rewritten after any request that changed the database (see
`write_pending`) and for every sample and study at start-up (`write_all`),
so the database stays the source of truth and a missed write fixes itself.
"""
import json
import logging
import os
from datetime import date, datetime

from sqlalchemy import event, or_, select
from sqlalchemy.orm import Session, selectinload

from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.lineage import _full_options
from backend.models import (Analysis, Attachment, BulkSet, Device, Manifesto, ManifestoSample, StoragePlace, MembraneSource, Procedure, ProcedureOwner, ProcessStep, Sample, SampleShare,
                            Study, StudyNote, StudyOwner, StudyReference, StudySample)
from backend.utils import _safe, procedure_folder, study_folder

log = logging.getLogger("uvicorn.error")

FILE_NAME = "sample.json"
FORMAT = 15   # 2: adds visibility, previous_codes, and status / proposed_by on entries; 3: devices; 4: sample_type "project" replaces "commercial" and "collaboration"; 5: planned on entries; 6: on_step_id / on_substrate / partial on steps; 7: a Deposition's base_pressure is in 10⁻⁶ Torr, not mTorr; 8: studies; 9: procedure on entries; 10: owner_team; 11: condition, condition_on, condition_note (missing / destroyed); 12: bulk_set (a piece of a bulk set), membranes_from on Add membranes steps; 13: bulk_set.storage (where its box is); 14: manifesto (the printed sheet it is filed with, and where that is kept); 15: place (where a loose sample is kept)

STUDY_FILE_NAME = "study.json"
STUDY_FORMAT = 5   # 2: references have an id; a note can be about one; 3: status, and files on references;
                   # 4: repo_url, and `published` on references (the study's publications);
                   # 5: `files`, the study's own files
PROCEDURE_FILE_NAME = "procedure.json"
PROCEDURE_FORMAT = 1
BULK_SET_FILE_NAME = "bulk_set.json"   # in uploads/bulk-sets/<code>/, with the set's files
BULK_SET_FORMAT = 5   # 2: storage (where the box is); 3: missing, count_known; 4: place (storage = place, then where in it); 5: substrate (the library kind the box holds), sample_type of each piece

# What changed since the last write: ("sample" | "step" | "analysis" | "study" |
# "study_note", id); ("study_title", id) for a study whose own details changed
# (they are in its samples' files too); ("procedure", id), and ("procedure_title",
# id) for a procedure whose title may be in the files of the samples that
# followed it; ("gone" | "study_gone" | "procedure_gone", folder) for a deleted
# sample / study / procedure. Filled as the database is changed.
_pending: set[tuple[str, int | str]] = set()


def folder_for(code: str | None, sample_id: int) -> str:
    """The sample's folder in uploads/ (the same one its files go in)."""
    return _safe(code or f"sample-{sample_id}")


@event.listens_for(Session, "after_flush")
def _note_changes(session, _context):
    for obj in (*session.new, *session.dirty):
        if isinstance(obj, Sample):
            _pending.add(("sample", obj.id))
            _note_other(obj)
        elif isinstance(obj, Study):   # its title is in its samples' files
            _pending.update({("study", obj.id), ("study_title", obj.id)})
        elif isinstance(obj, Procedure):
            _pending.update({("procedure", obj.id), ("procedure_title", obj.id)})
        elif isinstance(obj, BulkSet):
            _pending.add(("bulk_set", obj.id))
        elif isinstance(obj, Manifesto):   # its title and storage are in its samples' files
            _pending.add(("manifesto", obj.id))
        elif isinstance(obj, StoragePlace):   # a renamed place: in the files of the samples kept there
            _pending.add(("place", obj.id))
        else:
            _note_other(obj)
    for obj in session.deleted:
        if isinstance(obj, Sample):
            _pending.add(("gone", folder_for(obj.code, obj.id)))
            _note_other(obj)
        elif isinstance(obj, Study):
            _pending.add(("study_gone", study_folder(obj.id, obj.title)))
        elif isinstance(obj, Procedure):
            _pending.add(("procedure_gone", procedure_folder(obj.id, obj.title)))
        elif isinstance(obj, BulkSet):
            _pending.add(("bulk_set_gone", bulk_set_folder(obj.code)))
        else:
            _note_other(obj)


def _note_other(obj):
    if isinstance(obj, Sample) and obj.bulk_set_id:   # (called for samples too) its set lists its pieces
        _pending.add(("bulk_set", obj.bulk_set_id))
    elif isinstance(obj, MembraneSource):
        _pending.add(("step", obj.step_id))
    elif isinstance(obj, ManifestoSample):
        _pending.add(("sample", obj.sample_id))
    elif isinstance(obj, StudySample):
        _pending.update({("sample", obj.sample_id), ("study", obj.study_id)})
    elif isinstance(obj, (ProcessStep, Analysis, SampleShare, Device)):
        _pending.add(("sample", obj.sample_id))
    elif isinstance(obj, (StudyOwner, StudyReference, StudyNote)):
        _pending.add(("study", obj.study_id))
    elif isinstance(obj, ProcedureOwner):
        _pending.add(("procedure", obj.procedure_id))
    elif isinstance(obj, Attachment) and obj.entity_type in ("sample", "step", "analysis", "study", "study_note", "study_reference",
                                                                  "procedure", "bulk_set"):
        _pending.add((obj.entity_type, obj.entity_id))


def _person(user) -> dict | None:
    return {"username": user.username, "name": user.name, "initials": user.initials} if user else None


def _attachment(att: Attachment) -> dict:
    return {
        "file": att.stored_filename, "original_name": att.original_filename, "size": att.file_size,
        "mime_type": att.mime_type, "uploaded_by": att.uploaded_by, "uploaded_at": att.uploaded_at,
    }


def _entry(kind: str, entry, type_name: str, attachments: dict, membranes: dict | None = None) -> dict:
    return {
        **({"device": entry.device.label if entry.device else None} if kind == "analysis" else {}),
        "id": entry.id, "kind": kind, "type": type_name, "position": entry.position,
        "performed_at": entry.performed_at, "location": entry.location,
        "performed_by": _person(entry.performer) or ({"name": entry.performed_by} if entry.performed_by else None),
        "parameters": entry.parameters, "notes": entry.notes, "run_id": entry.run_id,
        # "pending" entries were proposed by a teammate and aren't approved yet
        "status": entry.status, "proposed_by": _person(entry.proposer),
        "planned": entry.planned,   # planned, not done yet
        # The procedure followed (its own file: uploads/procedures/<id>-<title>/procedure.json)
        "procedure": {"id": entry.procedure.id, "title": entry.procedure.title} if entry.procedure else None,
        # A deposition's layer: on another deposition's (step id), on the substrate, covering only part
        **({"on_step_id": entry.on_step_id, "on_substrate": entry.on_substrate, "partial": entry.partial}
           if kind == "step" else {}),
        # Add membranes: the bulk pieces the membranes came from, and how many from each
        **({"membranes_from": membranes[entry.id]} if kind == "step" and membranes and entry.id in membranes else {}),
        "created_at": entry.created_at,
        "files": [_attachment(a) for a in attachments.get((kind, entry.id), [])],
    }


def _document(sample: Sample, parent: tuple | None, attachments: dict, studies: list[dict] = (),
              membranes: dict | None = None, manifesto: dict | None = None) -> dict:
    entries = [_entry("step", s, s.step_type.name, attachments, membranes) for s in sample.process_steps]
    entries += [_entry("analysis", a, a.analysis_type.name, attachments) for a in sample.analyses]
    entries.sort(key=lambda e: (e["position"] is None, e["position"] or 0, e["id"]))
    sub, project = sample.substrate, sample.project
    return {
        "format": FORMAT,
        "written_at": datetime.now().replace(microsecond=0),
        "id": sample.id, "code": sample.code, "previous_codes": sample.previous_codes, "label": sample.label, "sample_type": sample.sample_type,
        "is_reference": sample.is_reference,
        "condition": sample.condition, "condition_on": sample.condition_on, "condition_note": sample.condition_note,
        "visibility": sample.visibility, "tags": sample.tags, "description": sample.description,
        "film_material": sample.film_material, "substrate_dimensions": sample.substrate_dimensions,
        "external_id": sample.external_id, "supplier": sample.supplier, "created_at": sample.created_at,
        "owner": _person(sample.owner), "owner_team": sample.owner_team.name if sample.owner_team else None,
        "requested_by": _person(sample.requested_by),
        "shared_with": [{**_person(sh.user), "can_edit": sh.can_edit} for sh in sample.shares],
        "substrate": None if sub is None else {
            "name": sub.name, "material": sub.material, "orientation": sub.orientation,
            "thickness_um": sub.thickness_um, "polishing": sub.polishing, "size": sub.size,
            "supplier": sub.supplier, "batch_no": sub.batch_no, "notes": sub.notes},
        "project": None if project is None else {
            "name": project.name, "code": project.code, "institution": project.institution,
            "country": project.country, "contact_name": project.contact_name,
            "contact_email": project.contact_email, "notes": project.notes},
        # Pieces inherit the parent's timeline up to this step (kept in the parent's file)
        "cut_from": None if parent is None else {
            "sample": parent[0], "cut_step_id": sample.cut_step_id, "cut_position": parent[1]},
        "files": [_attachment(a) for a in attachments.get(("sample", sample.id), [])],
        "devices": [{"label": d.label, "notes": d.notes} for d in sample.devices],
        # A piece taken out of a bulk set's box (its own file: uploads/bulk-sets/<code>/bulk_set.json)
        "bulk_set": None if sample.bulk_set is None else {
            "code": sample.bulk_set.code, "piece": sample.bulk_piece_no, "in_box": sample.in_box,
            "storage": sample.bulk_set.storage},
        "studies": list(studies),   # the studies it is in (their notes and references aren't copied here)
        "manifesto": manifesto,     # the printed manifesto it is filed with: {id, title, storage}
        "place": sample.place.label if sample.place else None,   # where it is kept loose, without a manifesto
        "timeline": entries,
    }


def _json_default(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"Can't store {type(value).__name__}")


def _write(folder: str, document: dict, name: str = FILE_NAME) -> None:
    directory = settings.UPLOAD_DIR / folder
    directory.mkdir(parents=True, exist_ok=True)
    temp = directory / f".{name}.tmp"
    temp.write_text(json.dumps(document, indent=2, ensure_ascii=False, default=_json_default), encoding="utf-8")
    os.replace(temp, directory / name)   # a crash never leaves half a file


async def documents(db, sample_ids: list[int] | None) -> list[tuple[Sample, dict]]:
    """The given samples (None: all) with their sample.json documents (also served by the API)."""
    query = select(Sample).options(*_full_options())
    if sample_ids is not None:
        query = query.where(Sample.id.in_(sample_ids))
    samples = list((await db.execute(query)).scalars())
    if not samples:
        return []

    own_steps = {s.id: s.id for sm in samples for s in sm.process_steps}
    own_analyses = {a.id: a.id for sm in samples for a in sm.analyses}
    conditions = [(Attachment.entity_type == "sample") & Attachment.entity_id.in_([sm.id for sm in samples])]
    if own_steps:
        conditions.append((Attachment.entity_type == "step") & Attachment.entity_id.in_(list(own_steps)))
    if own_analyses:
        conditions.append((Attachment.entity_type == "analysis") & Attachment.entity_id.in_(list(own_analyses)))
    attachments: dict[tuple[str, int], list[Attachment]] = {}
    for att in (await db.execute(select(Attachment).where(or_(*conditions)).order_by(Attachment.id))).scalars():
        attachments.setdefault((att.entity_type, att.entity_id), []).append(att)

    cut_ids = {sm.cut_step_id for sm in samples if sm.cut_step_id}
    cuts = {}
    if cut_ids:
        rows = await db.execute(select(ProcessStep.id, Sample.id, Sample.code, ProcessStep.position)
                                .join(Sample, Sample.id == ProcessStep.sample_id).where(ProcessStep.id.in_(cut_ids)))
        cuts = {step_id: (code or f"sample-{sid}", position)
                for step_id, sid, code, position in rows}

    studies: dict[int, list[dict]] = {}
    rows = await db.execute(select(StudySample.sample_id, Study.id, Study.title)
                            .join(Study, Study.id == StudySample.study_id)
                            .where(StudySample.sample_id.in_([sm.id for sm in samples])).order_by(Study.title))
    for sample_id, study_id, title in rows:
        studies.setdefault(sample_id, []).append({"id": study_id, "title": title})

    membranes: dict[int, list[dict]] = {}
    if own_steps:
        rows = await db.execute(select(MembraneSource.step_id, MembraneSource.count, Sample.id, Sample.code)
                                .outerjoin(Sample, Sample.id == MembraneSource.source_sample_id)
                                .where(MembraneSource.step_id.in_(list(own_steps))).order_by(MembraneSource.id))
        for step_id, count, sid, code in rows:
            membranes.setdefault(step_id, []).append({"sample": code, "sample_id": sid, "count": count})

    manifestos = {sample_id: {"id": m.id, "title": m.title, "storage": m.storage} for sample_id, m in (
        await db.execute(select(ManifestoSample.sample_id, Manifesto)
                         .join(Manifesto, Manifesto.id == ManifestoSample.manifesto_id)
                         .where(ManifestoSample.sample_id.in_([sm.id for sm in samples]))))}

    return [(sm, _document(sm, cuts.get(sm.cut_step_id), attachments, studies.get(sm.id, []), membranes,
                           manifestos.get(sm.id))) for sm in samples]


async def _write_samples(db, sample_ids: list[int] | None) -> int:
    written = await documents(db, sample_ids)
    for sm, document in written:
        _write(folder_for(sm.code, sm.id), document)
    return len(written)


def _study_document(study: Study, notes_files: dict[int, list[Attachment]], codes: dict[int, str],
                    reference_files: dict[int, list[Attachment]], study_files: list[Attachment]) -> dict:
    def about(note: StudyNote) -> dict | None:
        if note.reference_id:   # by its id in `references`
            return {"kind": "reference", "id": note.reference_id}
        if not note.sample_id:
            return None
        kind, entry_id = (("step", note.step_id) if note.step_id else ("analysis", note.analysis_id)
                          if note.analysis_id else ("sample", None))
        # A step or analysis by its id in that sample's sample.json `timeline`
        # (the sample is one of the study's, a piece cut from one, or the
        # sample a piece inherited the step from)
        return {"sample": codes.get(note.sample_id), "sample_id": note.sample_id, "kind": kind, "id": entry_id}

    return {
        "format": STUDY_FORMAT,
        "written_at": datetime.now().replace(microsecond=0),
        "id": study.id, "title": study.title, "description": study.description, "repo_url": study.repo_url,
        "visibility": study.visibility,
        "status": study.status,   # todo | ongoing | concluded
        "created_at": study.created_at, "created_by": _person(study.created_by),
        "owners": [_person(o.user) for o in study.owners],
        "samples": [{"id": l.sample.id, "code": l.sample.code, "label": l.sample.label, "added_at": l.created_at}
                    for l in study.sample_links if l.sample is not None],
        "files": [_attachment(a) for a in study_files],   # the study's own, not a note's or a reference's
        "references": [{"id": r.id, "doi": r.doi, "url": r.url, "title": r.title, "authors": r.authors, "journal": r.journal,
                        "year": r.year, "note": r.note, "published": r.published, "added_by": _person(r.added_by), "created_at": r.created_at,
                        "files": [_attachment(a) for a in reference_files.get(r.id, [])]}
                       for r in study.references],
        "notes": [{"id": n.id, "position": n.position, "noted_on": n.noted_on, "title": n.title, "text": n.text,
                   "about": about(n), "author": _person(n.author), "created_at": n.created_at,
                   "files": [_attachment(a) for a in notes_files.get(n.id, [])]}
                  for n in sorted(study.notes, key=lambda n: (n.position is None, n.position or 0, n.id))],
    }


async def study_documents(db, study_ids: list[int] | None) -> list[tuple[Study, dict]]:
    """The given studies (None: all) with their study.json documents (also served by the API)."""
    query = select(Study).options(selectinload(Study.references), selectinload(Study.notes))
    if study_ids is not None:
        if not study_ids:
            return []
        query = query.where(Study.id.in_(study_ids))
    studies = list((await db.execute(query)).scalars())
    note_ids = [n.id for st in studies for n in st.notes]
    ref_ids = [r.id for st in studies for r in st.references]
    files: dict[int, list[Attachment]] = {}
    ref_files: dict[int, list[Attachment]] = {}
    own_files: dict[int, list[Attachment]] = {}
    for kind, ids, into in (("study_note", note_ids, files), ("study_reference", ref_ids, ref_files),
                            ("study", [st.id for st in studies], own_files)):
        if ids:
            for att in (await db.execute(select(Attachment).where(
                    Attachment.entity_type == kind, Attachment.entity_id.in_(ids)).order_by(Attachment.id))).scalars():
                into.setdefault(att.entity_id, []).append(att)
    note_sample_ids = {n.sample_id for st in studies for n in st.notes if n.sample_id}
    codes = dict((await db.execute(select(Sample.id, Sample.code).where(Sample.id.in_(note_sample_ids)))).all()) \
        if note_sample_ids else {}
    return [(st, _study_document(st, files, codes, ref_files, own_files.get(st.id, []))) for st in studies]


async def _write_studies(db, study_ids: list[int] | None) -> int:
    written = await study_documents(db, study_ids)
    for st, document in written:
        _write(study_folder(st.id, st.title), document, STUDY_FILE_NAME)
    return len(written)


def _procedure_document(procedure: Procedure, files: list[Attachment]) -> dict:
    return {
        "format": PROCEDURE_FORMAT,
        "written_at": datetime.now().replace(microsecond=0),
        "id": procedure.id, "title": procedure.title,
        # The step or analysis type it is for (none: a general procedure)
        "technique": ({"kind": "step" if procedure.step_type_id else "analysis", "type": procedure.technique}
                      if procedure.technique else None),
        "summary": procedure.summary, "text": procedure.text,   # Markdown
        "visibility": procedure.visibility, "created_at": procedure.created_at, "updated_at": procedure.updated_at,
        "created_by": _person(procedure.created_by), "owners": [_person(o.user) for o in procedure.owners],
        "files": [_attachment(a) for a in files],
    }


async def _write_procedures(db, procedure_ids: list[int] | None) -> int:
    query = select(Procedure)
    if procedure_ids is not None:
        if not procedure_ids:
            return 0
        query = query.where(Procedure.id.in_(procedure_ids))
    procedures = list((await db.execute(query)).scalars())
    files: dict[int, list[Attachment]] = {}
    if procedures:
        for att in (await db.execute(select(Attachment).where(
                Attachment.entity_type == "procedure", Attachment.entity_id.in_([p.id for p in procedures]))
                .order_by(Attachment.id))).scalars():
            files.setdefault(att.entity_id, []).append(att)
    for p in procedures:
        _write(procedure_folder(p.id, p.title), _procedure_document(p, files.get(p.id, [])), PROCEDURE_FILE_NAME)
    return len(procedures)


def bulk_set_folder(code: str) -> str:
    return f"bulk-sets/{_safe(code)}"


async def bulk_set_documents(db, set_ids: list[int] | None) -> list[tuple[BulkSet, dict]]:
    """The given bulk sets (None: all) with their bulk_set.json documents (also served by the API)."""
    query = select(BulkSet)
    if set_ids is not None:
        if not set_ids:
            return []
        query = query.where(BulkSet.id.in_(set_ids))
    sets = list((await db.execute(query.order_by(BulkSet.code))).scalars())
    if not sets:
        return []
    ids = [s.id for s in sets]
    files: dict[int, list[Attachment]] = {}
    for att in (await db.execute(select(Attachment).where(Attachment.entity_type == "bulk_set",
                                                          Attachment.entity_id.in_(ids)).order_by(Attachment.id))).scalars():
        files.setdefault(att.entity_id, []).append(att)
    pieces: dict[int, list[Sample]] = {}
    for piece in (await db.execute(select(Sample).where(Sample.bulk_set_id.in_(ids))
                                   .order_by(Sample.bulk_piece_no))).scalars():
        pieces.setdefault(piece.bulk_set_id, []).append(piece)
    out = []
    for s in sets:
        mine = pieces.get(s.id, [])
        out.append((s, {
            "format": BULK_SET_FORMAT, "written_at": datetime.now().replace(microsecond=0),
            "id": s.id, "code": s.code, "substrate": s.substrate.name if s.substrate else None,
            "material": s.material, "orientation": s.orientation,
            "thickness_um": s.thickness_um, "polishing": s.polishing, "size": s.size, "supplier": s.supplier,
            "batch_no": s.batch_no, "storage": s.storage,
            "place": s.place.label if s.place else None, "storage_note": s.storage_note, "notes": s.notes, "received_on": s.received_on,
            "team": s.team.name if s.team else None, "created_by": _person(s.created_by), "created_at": s.created_at,
            # In the box = initial_count − the pieces out (in_box false) − the missing ones
            "initial_count": s.initial_count, "count_known": s.count_known, "missing": s.missing_count,
            "in_box": max(s.initial_count - sum(not p.in_box for p in mine) - (s.missing_count or 0), 0),
            "pieces": [{"code": p.code, "piece": p.bulk_piece_no, "sample_type": p.sample_type, "in_box": p.in_box,
                        "owner": _person(p.owner), "owner_team": p.owner_team.name if p.owner_team else None,
                        "condition": p.condition} for p in mine],
            "files": [_attachment(a) for a in files.get(s.id, [])],
        }))
    return out


async def _write_bulk_sets(db, set_ids: list[int] | None) -> int:
    written = await bulk_set_documents(db, set_ids)
    for s, document in written:
        _write(bulk_set_folder(s.code), document, BULK_SET_FILE_NAME)
    return len(written)


async def write_pending() -> None:
    """Rewrite the files of the samples changed since the last call. Never
    raises: a failed backup mustn't fail the request that was saved."""
    if not _pending:
        return
    changed = set(_pending)
    _pending.difference_update(changed)
    try:
        async with AsyncSessionLocal() as db:
            ids = {i for kind, i in changed if kind == "sample"}
            for kind, model in (("step", ProcessStep), ("analysis", Analysis)):
                wanted = [i for k, i in changed if k == kind]
                if wanted:
                    ids |= set((await db.execute(select(model.sample_id).where(model.id.in_(wanted)))).scalars())
            wanted = [i for k, i in changed if k == "study_title"]
            if wanted:
                ids |= set((await db.execute(select(StudySample.sample_id)
                                             .where(StudySample.study_id.in_(wanted)))).scalars())
            wanted_places = [i for k, i in changed if k == "place"]
            wanted = [i for k, i in changed if k == "manifesto"]
            if wanted_places:   # its boxes / drawers are labelled with its name too
                wanted_places += list((await db.execute(select(StoragePlace.id).where(
                    StoragePlace.parent_id.in_(wanted_places)))).scalars())
                in_sets = list((await db.execute(select(BulkSet.id).where(BulkSet.place_id.in_(wanted_places)))).scalars())
                changed |= {("bulk_set", i) for i in in_sets}
                if in_sets:
                    ids |= set((await db.execute(select(Sample.id).where(Sample.bulk_set_id.in_(in_sets)))).scalars())
                wanted += list((await db.execute(select(Manifesto.id).where(Manifesto.place_id.in_(wanted_places)))).scalars())
                ids |= set((await db.execute(select(Sample.id).where(Sample.place_id.in_(wanted_places)))).scalars())
            if wanted:
                ids |= set((await db.execute(select(ManifestoSample.sample_id)
                                             .where(ManifestoSample.manifesto_id.in_(wanted)))).scalars())
            wanted = [i for k, i in changed if k == "procedure_title"]
            if wanted:
                for model in (ProcessStep, Analysis):
                    ids |= set((await db.execute(select(model.sample_id)
                                                 .where(model.procedure_id.in_(wanted)))).scalars())
            await _write_samples(db, sorted(ids))

            study_ids = {i for kind, i in changed if kind == "study"}
            for kind, model in (("study_note", StudyNote), ("study_reference", StudyReference)):
                wanted = [i for k, i in changed if k == kind]
                if wanted:
                    study_ids |= set((await db.execute(select(model.study_id)
                                                       .where(model.id.in_(wanted)))).scalars())
            if ids:   # a sample's ID or label is in its studies' files
                study_ids |= set((await db.execute(select(StudySample.study_id)
                                                   .where(StudySample.sample_id.in_(list(ids))))).scalars())
            await _write_studies(db, sorted(study_ids))
            await _write_procedures(db, sorted({i for kind, i in changed if kind == "procedure"}))
            await _write_bulk_sets(db, sorted({i for kind, i in changed if kind == "bulk_set"}))

            for kind, folder in changed:
                if kind == "gone":
                    (settings.UPLOAD_DIR / folder / FILE_NAME).unlink(missing_ok=True)
                elif kind == "study_gone":
                    (settings.UPLOAD_DIR / folder / STUDY_FILE_NAME).unlink(missing_ok=True)
                elif kind == "procedure_gone":
                    (settings.UPLOAD_DIR / folder / PROCEDURE_FILE_NAME).unlink(missing_ok=True)
                elif kind == "bulk_set_gone":
                    (settings.UPLOAD_DIR / folder / BULK_SET_FILE_NAME).unlink(missing_ok=True)
    except Exception:
        log.exception("Could not write sample backup files")
        _pending.update(changed)


async def write_all() -> tuple[int, int, int]:
    """Write the file of every sample, study and procedure (and bulk set). Returns how many of the first three."""
    async with AsyncSessionLocal() as db:
        counts = await _write_samples(db, None), await _write_studies(db, None), await _write_procedures(db, None)
        await _write_bulk_sets(db, None)
        return counts


if __name__ == "__main__":
    import asyncio
    samples, studies, procedures = asyncio.run(write_all())
    print(f"Wrote sample.json for {samples} samples, study.json for {studies} studies and "
          f"procedure.json for {procedures} procedures in {settings.UPLOAD_DIR}")

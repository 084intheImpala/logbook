"""The API (see backend/routers/api.py for the rules every route follows): files.

A sample's files by entry (as Manage files lists them, extra copies flagged),
a file's bytes or thumbnail, deleting, renaming and moving files, attaching the
same files to several entries at once (as the Add files tab), and the rest of
studies: references, the study's own files and the order of its notes.
Uploading to a sample or entry is `POST /samples/{id}/files` in api.py.
"""
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.activity import log as log_activity
from backend.api_keys import allows, forbid, require_api_key, scope, via_api
from backend.auth import can_edit_entry
from backend.config import settings
from backend.database import get_db
from backend.images import is_photo
from backend.lineage import load_sample_full
from backend.models import Attachment, BulkSet, Procedure, Sample, Study, StudyNote, StudyReference, Substrate, User
from backend.bulk_sets import FILES as BULK_SET_FILES
from backend.procedures import FILES as PROCEDURE_FILES
from backend.routers import attach as attach_routes
from backend.routers import files as file_routes
from backend.routers import sample_files as sample_file_routes
from backend.routers import studies as study_routes
from backend.routers.api import _base, _note_or_404, _one, _study
from backend.studies import NOTE_FILES, REFERENCE_FILES, STUDY_FILES, is_study_owner, move_note, ordered_notes
from backend.utils import chosen_files, delete_attachment

router = APIRouter(prefix="/api/v1", tags=["api"], dependencies=[Depends(require_api_key)])

SAMPLE_KINDS = ("sample", "step", "analysis")   # files that hang off a sample or its entries


def _file(att: Attachment) -> dict:
    return {"id": att.id, "name": att.original_filename, "size": att.file_size,
            "type": "photo" if is_photo(att) else "file", "mime_type": att.mime_type, "sha256": att.sha256,
            "uploaded_by": att.uploaded_by, "uploaded_at": att.uploaded_at, "url": f"{_base()}/api/v1/files/{att.id}"}


async def _where(db: AsyncSession, att: Attachment) -> tuple[str, int | None]:
    """What the file belongs to, for the activity log: (target, the sample owner it concerns)."""
    kind, owner_id = att.entity_type, att.entity_id
    if kind in SAMPLE_KINDS:
        sample = await db.get(Sample, await file_routes._entity_sample_id(db, kind, owner_id))
        return sample.title, sample.owner_id
    if kind == NOTE_FILES:
        kind, owner_id = STUDY_FILES, (await db.get(StudyNote, owner_id)).study_id
    elif kind == REFERENCE_FILES:
        kind, owner_id = STUDY_FILES, (await db.get(StudyReference, owner_id)).study_id
    if kind == STUDY_FILES:
        return f"Study: {(await db.get(Study, owner_id)).title}", None
    if kind == PROCEDURE_FILES:
        return f"Procedure: {(await db.get(Procedure, owner_id)).title}", None
    if kind == "substrate":
        return f"Substrate: {(await db.get(Substrate, owner_id)).name}", None
    if kind == BULK_SET_FILES:
        return f"Bulk set: {(await db.get(BulkSet, owner_id)).code}", None
    return kind, None


def _topic(att: Attachment) -> str:
    """The key topic a file comes under: that of what it hangs off."""
    if att.entity_type in (STUDY_FILES, NOTE_FILES, REFERENCE_FILES):
        return "studies"
    if att.entity_type == PROCEDURE_FILES:
        return "procedures"
    return "catalogue" if att.entity_type in ("substrate", BULK_SET_FILES) else "samples"


def _need(request: Request, att: Attachment, level: str = "read", delete: bool = False) -> None:
    """For the routes on any file (scope(None)): the key needs the file's topic at `level`."""
    topic = _topic(att)
    if not allows(request.state.api_key_obj, topic, level):
        forbid(f"This key has no {level} access to {topic}.")
    if delete and not request.state.api_key_obj.can_delete:
        forbid("This key can't delete.")


async def _delete(request: Request, db: AsyncSession, admin: User, attachments: list[Attachment]) -> list[str]:
    """Delete the files as the pages do (to the trash, unless another entry shares them) and log it."""
    target, subject = await _where(db, attachments[0])
    names = [a.original_filename for a in attachments]
    for att in attachments:
        await delete_attachment(att, db)
    log_activity(db, admin, "file_deleted", target, subject, via_api(request, ", ".join(names)))
    await db.commit()
    return names


# ── A sample's files ─────────────────────────────────────────────────────────

async def _groups(db: AsyncSession, sample_id: int, admin: User, editable: bool = False) -> list[dict]:
    """The sample's files by entry, as Manage files lists them; `editable`: only the entries `admin` may change."""
    await _one(db, sample_id, admin)
    groups = await sample_file_routes._groups(db, await load_sample_full(db, sample_id), admin)
    return [g for g in groups if g["editable"]] if editable else groups


@router.get("/samples/{sample_id}/files")
async def sample_files(sample_id: int, only: str = "", db: AsyncSession = Depends(get_db),
                       admin: User = Depends(scope("samples"))):
    """The sample's own files by where they hang (the sample, then each step and analysis in
    timeline order), as Manage files lists them; `only` (step:<id> / analysis:<id>) for one entry's.
    `extra_copy`: it repeats an earlier file of the same entry (same content, or same name and size)."""
    groups = await _groups(db, sample_id, admin)
    if only:
        groups = [g for g in groups if g["key"] == only]
        if not groups:
            raise HTTPException(status_code=404, detail=f"{only} isn't one of this sample's entries")
    return {"entries": [{"key": g["key"], "kind": g["kind"], "id": g["entity"][1], "type": g["label"],
                         "date": g["date"], "planned": bool(g.get("planned")),
                         "files": [_file(a) | {"extra_copy": a.id in g["extra_copies"]} for a in g["attachments"]]}
                        for g in groups]}


def _ticked(groups: list[dict], ids: list[int]) -> list[tuple[Attachment, dict]]:
    """The (file, its group) pairs for `ids`; 400 naming any that aren't the sample's own."""
    by_id = {a.id: (a, g) for g in groups for a in g["attachments"]}
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise HTTPException(status_code=400, detail="Give the files as ids=1&ids=2…")
    missing = [str(i) for i in ids if i not in by_id]
    if missing:
        raise HTTPException(status_code=400, detail=f"Not files of this sample: {', '.join(missing)}")
    return [by_id[i] for i in ids]


@router.post("/samples/{sample_id}/files/delete")
async def delete_sample_files(request: Request, sample_id: int, ids: list[int] = Form([]),
                              db: AsyncSession = Depends(get_db),
                              admin: User = Depends(scope("samples", "write", delete=True))):
    """Delete several of the sample's own files at once (e.g. the extra copies): those of entries you may change."""
    chosen = _ticked(await _groups(db, sample_id, admin, editable=True), ids)
    return {"ok": True, "deleted": await _delete(request, db, admin, [a for a, _ in chosen])}


@router.post("/samples/{sample_id}/files/move")
async def move_sample_files(sample_id: int, ids: list[int] = Form([]), to: str = Form(...),
                            db: AsyncSession = Depends(get_db), admin: User = Depends(scope("samples", "write"))):
    """Move files to another of the sample's own entries (`to`: sample, step:<id> or analysis:<id>),
    files on disk too; one the target already has (a shared copy) is just dropped. From and to entries
    you may change."""
    groups = await _groups(db, sample_id, admin, editable=True)
    chosen = _ticked(groups, ids)
    target = next((g for g in groups if g["key"] == to), None)
    if target is None:
        raise HTTPException(status_code=400, detail=f"{to} isn't one of this sample's entries")
    moved = await sample_file_routes.move_files(db, chosen, target)
    await db.commit()
    return {"ok": True, "moved": moved}


# ── One file ─────────────────────────────────────────────────────────────────

@router.get("/files/{file_id}")
async def download(request: Request, file_id: int, db: AsyncSession = Depends(get_db),
                   user: User = Depends(scope(None))):
    """The file's bytes, with its stored type and its name in Content-Disposition. Needs read access to
    what it hangs off (samples, studies, procedures or catalogue), and to see it on the pages."""
    att = await file_routes._attachment(db, file_id)
    _need(request, att)
    return file_routes.serve(await file_routes._readable_attachment(db, file_id, user))


@router.get("/files/{file_id}/thumb")
async def thumbnail(request: Request, file_id: int, db: AsyncSession = Depends(get_db),
                    user: User = Depends(scope(None))):
    """A small JPEG preview (made now if missing); the file itself if none can be made. Access as for the file."""
    _need(request, await file_routes._attachment(db, file_id))
    return await file_routes.serve_thumbnail(db, await file_routes._readable_attachment(db, file_id, user))


@router.post("/files/{file_id}/delete")
async def delete_file(request: Request, file_id: int, db: AsyncSession = Depends(get_db),
                      admin: User = Depends(scope(None))):
    """Delete a file (of a sample, entry, study, note, reference, procedure or substrate) as the pages
    do, if you may change what it hangs off: to the trash, unless another entry shares it. Needs write
    access to that topic, and the delete tick."""
    _need(request, await file_routes._attachment(db, file_id), "write", delete=True)
    att, _ = await file_routes.writable_attachment(db, file_id, admin)
    return {"ok": True, "deleted": (await _delete(request, db, admin, [att]))[0]}


@router.post("/files/{file_id}/rename")
async def rename_file(request: Request, file_id: int, name: str = Form(...), db: AsyncSession = Depends(get_db),
                      admin: User = Depends(scope(None))):
    """A new name (the old extension is kept if it has none); the file on disk is renamed too, unless shared.
    Who may: as for deleting it (write access to its topic; no delete tick needed)."""
    _need(request, await file_routes._attachment(db, file_id), "write")
    att, _ = await file_routes.writable_attachment(db, file_id, admin)
    if not name.strip():
        raise HTTPException(status_code=400, detail="Give the new name")
    old = att.original_filename
    await sample_file_routes.rename_file(db, att, name)
    if att.original_filename != old:
        target, subject = await _where(db, att)
        log_activity(db, admin, "file_renamed", target, subject, via_api(request, f"{old} → {att.original_filename}"))
    await db.commit()
    return _file(att)


# ── Add files to several entries ─────────────────────────────────────────────

@router.post("/attach")
async def attach(entries: list[str] = Form([]), photos: list[UploadFile | str] = File([]),
                 files: list[UploadFile | str] = File([]), db: AsyncSession = Depends(get_db),
                 admin: User = Depends(scope("samples", "write"))):
    """As the Add files tab: the same `files` (kept as they are) and `photos` (may be downscaled) on
    every entry of `entries` (step:<id> / analysis:<id>, repeated or comma-separated; each one you may
    change), stored once and shared. An entry that already has a file (same content) doesn't get it again."""
    values = list(dict.fromkeys(v.strip() for e in entries for v in e.split(",") if v.strip()))
    targets = [await attach_routes.target_entry(db, v) for v in values]
    if refused := [v for v, (_, entry) in zip(values, targets) if not can_edit_entry(admin, entry.sample, entry)]:
        forbid(f"You can't change {', '.join(refused)}.")
    uploads = [(f, True) for f in chosen_files(photos)] + [(f, False) for f in chosen_files(files)]
    if not targets or not uploads:
        raise HTTPException(status_code=400, detail="Give the entries (entries=step:3) and the files ('files' or 'photos')")
    for f, _ in uploads:
        if f.size is not None and f.size > settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024:
            raise HTTPException(status_code=413, detail=f"{f.filename} exceeds the {settings.MAX_UPLOAD_SIZE_MB} MB limit")
    added, already = await attach_routes.attach_to(db, admin, targets, uploads)
    await db.commit()
    return {"ok": True, "files": added, "entries": values, "already_there": already}


# ── Studies: the study's own files ───────────────────────────────────────────

async def _study_files(db: AsyncSession, study_id: int) -> list[Attachment]:
    return list((await db.execute(select(Attachment).where(
        Attachment.entity_type == STUDY_FILES, Attachment.entity_id == study_id)
        .order_by(Attachment.uploaded_at, Attachment.id))).scalars())


@router.get("/studies/{study_id}/files")
async def study_files(study_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(scope("studies"))):
    """The study's own files (a draft, a summary figure), not a note's or a reference's."""
    await _study(db, study_id, user)
    return {"files": [_file(a) for a in await _study_files(db, study_id)]}


@router.post("/studies/{study_id}/files")
async def add_study_files(study_id: int, photos: list[UploadFile | str] = File([]),
                          files: list[UploadFile | str] = File([]), db: AsyncSession = Depends(get_db),
                          admin: User = Depends(scope("studies", "write"))):
    """Add files to the study as a whole: `files` (kept as they are), `photos` (may be downscaled). Co-owners."""
    await _study(db, study_id, admin, "owner")
    if not (chosen_files(photos) or chosen_files(files)):
        raise HTTPException(status_code=400, detail="Send the files as 'files' (or 'photos')")
    await study_routes._save_files(db, admin, STUDY_FILES, study_id, photos, files)
    await db.commit()
    return {"files": [_file(a) for a in await _study_files(db, study_id)]}


@router.post("/studies/{study_id}/files/{file_id}/delete")
async def delete_study_file(request: Request, study_id: int, file_id: int, db: AsyncSession = Depends(get_db),
                            admin: User = Depends(scope("studies", "write", delete=True))):
    """Delete one of the study's own files. Co-owners."""
    await _study(db, study_id, admin, "owner")
    att = await db.get(Attachment, file_id)
    if att is None or att.entity_type != STUDY_FILES or att.entity_id != study_id:
        raise HTTPException(status_code=404, detail="File not found in this study")
    return {"ok": True, "deleted": (await _delete(request, db, admin, [att]))[0]}


# ── Studies: references ──────────────────────────────────────────────────────

async def _reference(db: AsyncSession, ref: StudyReference) -> dict:
    files = (await db.execute(select(Attachment).where(
        Attachment.entity_type == REFERENCE_FILES, Attachment.entity_id == ref.id).order_by(Attachment.id))).scalars()
    return {"id": ref.id, "doi": ref.doi, "url": ref.url, "title": ref.title, "authors": ref.authors,
            "journal": ref.journal, "year": ref.year, "note": ref.note, "published": ref.published,
            "files": [_file(a) for a in files]}


async def _reference_or_404(db: AsyncSession, study: Study, reference_id: int, user: User) -> StudyReference:
    """The reference, if `user` may change it (a co-owner, or whoever added it), as on the page."""
    ref = await db.get(StudyReference, reference_id)
    if ref is None or ref.study_id != study.id:
        raise HTTPException(status_code=404, detail="Reference not found in this study")
    if not (is_study_owner(user, study) or ref.added_by_id == user.id):
        forbid("Only the co-owners, or whoever added it, can change it.")
    return ref


@router.post("/studies/{study_id}/references")
async def add_reference(study_id: int, link: str = Form(...), title: str = Form(""), note: str = Form(""),
                        published: bool = Form(False), files: list[UploadFile | str] = File([]),
                        db: AsyncSession = Depends(get_db), admin: User = Depends(scope("studies", "write"))):
    """A paper (`link` a DOI, looked up at doi.org for its title, authors, journal, year) or a link,
    with a `note` and `files`; `published`: one of the study's own publications. Anyone who sees the study."""
    study = await _study(db, study_id, admin)
    ref, unfound = await study_routes.new_reference(db, admin, study, link, title, note, published, files)
    if ref is None:
        raise HTTPException(status_code=400, detail="Give a DOI or a link.")
    await db.commit()
    return {"reference": await _reference(db, ref),
            "warning": f"Couldn't look up {unfound}; the reference was added without its title." if unfound else None}


@router.post("/studies/{study_id}/references/{reference_id}")
async def edit_reference(study_id: int, reference_id: int, link: str | None = Form(None),
                         title: str | None = Form(None), authors: str | None = Form(None),
                         journal: str | None = Form(None), year: str | None = Form(None), note: str | None = Form(None),
                         published: bool | None = Form(None), files: list[UploadFile | str] = File([]),
                         db: AsyncSession = Depends(get_db), admin: User = Depends(scope("studies", "write"))):
    """Change what is sent (empty clears it) and add any `files`. A new DOI is looked up,
    filling what is left empty. The co-owners, or whoever added it."""
    study = await _study(db, study_id, admin)
    ref = await _reference_or_404(db, study, reference_id, admin)
    if year is not None and year.strip() and not year.strip().isdigit():
        raise HTTPException(status_code=400, detail="year is a number")

    def kept(sent, now):
        return sent if sent is not None else (str(now) if now is not None else "")
    changed, unfound = await study_routes.change_reference(
        db, admin, ref, kept(link, ref.doi or ref.url), kept(title, ref.title), kept(authors, ref.authors),
        kept(journal, ref.journal), kept(year, ref.year), kept(note, ref.note),
        ref.published if published is None else published, files)
    if not changed:
        raise HTTPException(status_code=400, detail="Give a DOI or a link.")
    await db.commit()
    return {"reference": await _reference(db, ref), "warning": f"Couldn't look up {unfound}." if unfound else None}


@router.post("/studies/{study_id}/references/{reference_id}/delete")
async def delete_reference(request: Request, study_id: int, reference_id: int, db: AsyncSession = Depends(get_db),
                           admin: User = Depends(scope("studies", "write", delete=True))):
    """Delete the reference and its files; the notes about it stay, about the study as a whole.
    The co-owners, or whoever added it."""
    study = await _study(db, study_id, admin)
    ref = await _reference_or_404(db, study, reference_id, admin)
    label = study_routes._reference_label(ref)
    await study_routes.remove_reference(db, ref)
    log_activity(db, admin, "study_reference_deleted", f"Study: {study.title}", None, via_api(request, label))
    await db.commit()
    return {"ok": True, "deleted": reference_id}


# ── Studies: note order ──────────────────────────────────────────────────────

@router.post("/studies/{study_id}/notes/{note_id}/move")
async def move_study_note(study_id: int, note_id: int, direction: str = Form(...), db: AsyncSession = Depends(get_db),
                          user: User = Depends(scope("studies", "write"))):
    """Move the note one place `up` or `down`; returns the notes' ids in their new order. Co-owners."""
    study = await _study(db, study_id, user, "owner")
    note = await _note_or_404(db, study, note_id)
    if direction not in ("up", "down"):
        raise HTTPException(status_code=400, detail="direction is up or down")
    await move_note(db, note, direction)
    await db.commit()
    return {"notes": [n.id for n in await ordered_notes(db, study_id)]}

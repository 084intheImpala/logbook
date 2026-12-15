"""Shared utilities."""
import hashlib
import os
import re
import mimetypes
import unicodedata
from datetime import date
from pathlib import Path
from fastapi import UploadFile
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.concurrency import run_in_threadpool
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from backend import images
from backend.models import Attachment, Analysis, BulkSet, AnalysisType, ProcessStep, ProcessStepType, Procedure, Sample, Study, StudyNote, StudyReference, Substrate
from backend.config import settings
from backend.trash import move_to_trash


def public_url(path: str) -> str:
    """`path` on the address users open (BASE_URL), not the one the request came in on:
    behind an HTTPS proxy the app itself is reached over plain http."""
    return settings.BASE_URL.rstrip("/") + path


def chosen_files(files: list) -> list[UploadFile]:
    """Browsers send an empty string for a file input left empty; keep real files only.
    (Parsed uploads are Starlette's UploadFile, the base class of FastAPI's.)"""
    return [f for f in files if isinstance(f, StarletteUploadFile) and f.filename]


_PASTED = re.compile(r"!\[([^\]]*)\]\(pasted:([^)\n]+)\)")


def link_pasted(text: str | None, saved: dict[str, int]) -> str | None:
    """Screenshots pasted into a Markdown text go in as ![name](pasted:<file name>) (see
    _save_stay.html), as they aren't uploaded yet: point them at the saved file, /files/<id>,
    by the name it was uploaded with. One whose file wasn't sent (taken out) is dropped."""
    if not text or "pasted:" not in text:
        return text
    linked = _PASTED.sub(lambda m: f"![{m.group(1)}](/files/{saved[m.group(2)]})" if m.group(2) in saved else "", text)
    return re.sub(r"\n{3,}", "\n\n", linked).strip() or None


async def save_upload(
    file: UploadFile | None,
    entity_type: str,
    entity_id: int,
    db: AsyncSession,
    uploaded_by: str | None = None,
    photo: bool = False,
) -> Attachment | None:
    """Save an uploaded file to disk and create an Attachment record.

    With `photo=True` the image may be downscaled/converted (see images.py);
    other files are stored exactly as uploaded. Images get a thumbnail.
    Files keep their original names, in one folder per sample and one
    subfolder per entry (see upload_folder), e.g.
    ASS-2026-001/2026-10-22_XRD-HRXRD/scan 01.raw.
    A file identical to one already stored isn't stored again: the new
    attachment points at the stored file, as copy_attachment does. The same
    file added twice to the same entry gives back the attachment it has.
    Returns the Attachment (not yet committed) or None if no file provided."""
    if not file or not file.filename:
        return None
    content = await file.read()
    if not content:
        return None
    filename = file.filename
    mime = file.content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if mime.startswith("image/") and mime.split(";")[0].strip().lower() not in images.PHOTO_TYPES:
        # e.g. Windows sends "image/x-…-raw" for an XRD .raw scan: not a picture
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if photo:
        processed = await run_in_threadpool(images.process_photo, content, filename)
        if processed:
            content, filename, mime = processed

    digest = hashlib.sha256(content).hexdigest()
    stored = await stored_copy(db, digest)
    if stored:
        same_entry = (await db.execute(select(Attachment).where(
            Attachment.stored_filename == stored.stored_filename, Attachment.entity_type == entity_type,
            Attachment.entity_id == entity_id))).scalars().first()
        if same_entry:
            return same_entry
        stored_name, thumbnail = stored.stored_filename, stored.thumbnail_filename
    else:
        folder = await upload_folder(db, entity_type, entity_id, date.today())
        stored_name = write_new_file(folder, clean_filename(filename), content)
        thumbnail = await _write_thumbnail(content, stored_name)
    attachment = Attachment(
        entity_type=entity_type,
        entity_id=entity_id,
        stored_filename=stored_name,
        original_filename=filename,
        file_size=len(content),
        sha256=digest,
        mime_type=mime,
        uploaded_by=uploaded_by,
        thumbnail_filename=thumbnail,
    )
    db.add(attachment)
    return attachment


async def stored_copy(db: AsyncSession, digest: str) -> Attachment | None:
    """The oldest attachment whose stored file has this content and is still on disk."""
    for attachment in (await db.execute(
            select(Attachment).where(Attachment.sha256 == digest).order_by(Attachment.id))).scalars():
        if (settings.UPLOAD_DIR / attachment.stored_filename).is_file():
            return attachment
    return None


def file_sha256(path: Path) -> str:
    """SHA-256 of a file on disk, read in chunks (files can be large)."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe(text: str) -> str:
    """Letters, digits, '.', '_' and '-' only, for the folder names we make up."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()   # ção → cao
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-._") or "file"


def record_folder(parent: str, record_id: int, title: str) -> str:
    """The folder in uploads/ of a study or procedure (its files and its
    .json): <parent>/<id>-<title>, named when it's first needed. It keeps that
    name if the title changes, so the files stay together."""
    base = settings.UPLOAD_DIR / parent
    if base.is_dir():
        for path in sorted(base.glob(f"{record_id}-*")):
            if path.is_dir():
                return f"{parent}/{path.name}"
    return f"{parent}/{record_id}-{_safe(title)[:60]}"


def study_folder(study_id: int, title: str) -> str:
    """A study's folder: studies/<id>-<title> (its notes' files and study.json)."""
    return record_folder("studies", study_id, title)


def procedure_folder(procedure_id: int, title: str) -> str:
    """A procedure's folder: procedures/<id>-<title> (its files and procedure.json)."""
    return record_folder("procedures", procedure_id, title)


async def upload_folder(db: AsyncSession, entity_type: str, entity_id: int, fallback_day: date) -> str:
    """The folder (relative to UPLOAD_DIR) for a file of this sample, step,
    analysis or substrate: the sample's ID, plus <date>_<technique> for a step
    or analysis (the entry's date, or `fallback_day` if it has none), e.g.
    ASS-2026-001/2026-10-22_XRD-HRXRD. Substrates: substrates/<name>; bulk sets: bulk-sets/<code>; a
    study's own files, notes and references: studies/<id>-<title>; a procedure: procedures/<id>-<title>
    (see record_folder)."""
    if entity_type == "substrate":
        name = (await db.execute(select(Substrate.name).where(Substrate.id == entity_id))).scalar_one_or_none()
        return f"substrates/{_safe(name or str(entity_id))}"
    if entity_type == "bulk_set":
        code = (await db.execute(select(BulkSet.code).where(BulkSet.id == entity_id))).scalar_one_or_none()
        return f"bulk-sets/{_safe(code or str(entity_id))}"
    if entity_type == "procedure":
        title = (await db.execute(select(Procedure.title).where(Procedure.id == entity_id))).scalar_one_or_none()
        return procedure_folder(entity_id, title or "")
    if entity_type == "study":
        title = (await db.execute(select(Study.title).where(Study.id == entity_id))).scalar_one_or_none()
        return study_folder(entity_id, title or "")
    if entity_type in ("study_note", "study_reference"):
        model = StudyNote if entity_type == "study_note" else StudyReference
        row = (await db.execute(select(Study.id, Study.title).join(model, model.study_id == Study.id)
                                .where(model.id == entity_id))).first()
        return study_folder(*row) if row else "studies/unsorted"
    if entity_type == "sample":
        sample_id, entry_folder = entity_id, None
    else:
        model, type_model, type_fk = ((ProcessStep, ProcessStepType, ProcessStep.step_type_id) if entity_type == "step"
                                      else (Analysis, AnalysisType, Analysis.analysis_type_id))
        row = (await db.execute(select(model.sample_id, type_model.name, model.performed_at)
                                .join(type_model, type_model.id == type_fk).where(model.id == entity_id))).first()
        if row is None:
            return "unsorted"
        sample_id, type_name, day = row
        entry_folder = f"{(day or fallback_day).isoformat()}_{_safe(type_name)[:40]}"
    code = (await db.execute(select(Sample.code).where(Sample.id == sample_id))).scalar_one_or_none()
    folder = _safe(code or f"sample-{sample_id}")
    return f"{folder}/{entry_folder}" if entry_folder else folder


WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def clean_filename(filename: str) -> str:
    """The uploaded file's own name, unchanged except for what a file system
    can't hold: any folders in it, characters Windows forbids (<>:"|?*),
    control characters, trailing dots/spaces and reserved names like CON."""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).rstrip(". ")
    if not name.strip("."):
        return "file"
    if name.split(".")[0].upper() in WINDOWS_RESERVED:
        name = f"_{name}"
    return name


MAX_STORED_NAME = 240   # Attachment.stored_filename is 255, and thumbnails add "thumbs/" and ".jpg"


def _candidate_names(folder: str, name: str):
    """name, then name (2), name (3), … each cut to fit in MAX_STORED_NAME with the folder."""
    stem, suffix = Path(name).stem, Path(name).suffix
    n = 1
    while True:
        tag = "" if n == 1 else f" ({n})"
        room = MAX_STORED_NAME - len(folder) - 1 - len(suffix) - len(tag)   # very long names only
        yield f"{stem[:room]}{tag}{suffix}"
        n += 1


def write_new_file(folder: str, name: str, content: bytes) -> str:
    """Write `content` to UPLOAD_DIR/folder/name, adding " (2)", " (3)", … to
    the name if it's taken. Returns the path relative to UPLOAD_DIR."""
    directory = settings.UPLOAD_DIR / folder
    directory.mkdir(parents=True, exist_ok=True)
    for candidate in _candidate_names(folder, name):
        try:
            with open(directory / candidate, "xb") as f:   # "x": fails if it exists, so two uploads can't collide
                f.write(content)
            return f"{folder}/{candidate}"
        except FileExistsError:
            continue


async def relocate_file(attachment: Attachment, db: AsyncSession, folder: str, name: str) -> None:
    """After an attachment is renamed or moved to another entry, move its file
    on disk to UPLOAD_DIR/folder/name (with " (2)", … if taken), thumbnail
    too, so uploads/ keeps matching the logbook. A file other attachments
    share (see copy_attachment) stays where it is, as does a missing one."""
    source = settings.UPLOAD_DIR / attachment.stored_filename
    shared = (await db.execute(select(func.count()).select_from(Attachment).where(
        Attachment.stored_filename == attachment.stored_filename, Attachment.id != attachment.id))).scalar()
    if shared or not source.is_file():
        return
    target = next(f"{folder}/{c}" for c in _candidate_names(folder, clean_filename(name))
                  if f"{folder}/{c}" == attachment.stored_filename or not (settings.UPLOAD_DIR / folder / c).exists())
    if target == attachment.stored_filename:
        return
    (settings.UPLOAD_DIR / folder).mkdir(parents=True, exist_ok=True)
    os.replace(source, settings.UPLOAD_DIR / target)
    attachment.stored_filename = target
    old_thumb = attachment.thumbnail_filename
    if old_thumb and (settings.UPLOAD_DIR / old_thumb).is_file():
        new_thumb = thumbnail_name(target)
        (settings.UPLOAD_DIR / new_thumb).parent.mkdir(parents=True, exist_ok=True)
        os.replace(settings.UPLOAD_DIR / old_thumb, settings.UPLOAD_DIR / new_thumb)
        attachment.thumbnail_filename = new_thumb


def thumbnail_name(stored_name: str) -> str:
    """Thumbnails sit in a thumbs/ folder next to the file: …/thumbs/<file name>.jpg"""
    path = Path(stored_name)
    return (path.parent / "thumbs" / f"{path.name}.jpg").as_posix()


async def _write_thumbnail(content: bytes, stored_name: str) -> str | None:
    thumb = await run_in_threadpool(images.make_thumbnail, content)
    if thumb is None:
        return None
    name = thumbnail_name(stored_name)
    (settings.UPLOAD_DIR / name).parent.mkdir(parents=True, exist_ok=True)
    (settings.UPLOAD_DIR / name).write_bytes(thumb)
    return name


async def ensure_thumbnail(attachment: Attachment) -> str | None:
    """Create a missing thumbnail (e.g. for files uploaded before thumbnails
    existed, or before Pillow was installed). Caller commits."""
    if attachment.thumbnail_filename is None:
        path = settings.UPLOAD_DIR / attachment.stored_filename
        if path.exists():
            attachment.thumbnail_filename = await _write_thumbnail(path.read_bytes(), attachment.stored_filename)
    return attachment.thumbnail_filename


def copy_attachment(attachment: Attachment, entity_type: str, entity_id: int, db: AsyncSession) -> Attachment:
    """Attach an already stored file to another entry too (e.g. every sample in
    a run). The file on disk is shared, not duplicated."""
    copy = Attachment(
        entity_type=entity_type, entity_id=entity_id,
        stored_filename=attachment.stored_filename, original_filename=attachment.original_filename,
        file_size=attachment.file_size, sha256=attachment.sha256, mime_type=attachment.mime_type,
        uploaded_by=attachment.uploaded_by, thumbnail_filename=attachment.thumbnail_filename,
    )
    db.add(copy)
    return copy


async def copy_attachment_once(attachment: Attachment, entity_type: str, entity_id: int,
                               db: AsyncSession) -> Attachment | None:
    """copy_attachment, unless that entry already has this file (the same
    stored file, or the same content): then None, and nothing is added."""
    same = Attachment.stored_filename == attachment.stored_filename
    if attachment.sha256:
        same = same | (Attachment.sha256 == attachment.sha256)
    there = (await db.execute(select(Attachment.id).where(
        Attachment.entity_type == entity_type, Attachment.entity_id == entity_id, same))).first()
    return None if there else copy_attachment(attachment, entity_type, entity_id, db)


async def delete_attachment(attachment: Attachment, db: AsyncSession):
    """Remove an attachment's record from the session, and move its files to
    the trash (see trash.py) unless another attachment shares them (see
    copy_attachment)."""
    shared = (await db.execute(select(func.count()).select_from(Attachment).where(
        Attachment.stored_filename == attachment.stored_filename, Attachment.id != attachment.id))).scalar()
    if not shared:
        for name in (attachment.stored_filename, attachment.thumbnail_filename):
            if name:
                move_to_trash(name)
    await db.delete(attachment)
    await db.flush()   # so the next check doesn't count this one as sharing


async def delete_attachments_of(db: AsyncSession, sample_ids=(), step_ids=(), analysis_ids=()):
    """Delete the attachments of these samples, steps and analyses (before
    the rows themselves go: attachments aren't linked by a foreign key)."""
    conditions = [(Attachment.entity_type == kind) & Attachment.entity_id.in_(list(ids))
                  for kind, ids in (("sample", sample_ids), ("step", step_ids), ("analysis", analysis_ids)) if ids]
    if not conditions:
        return
    for attachment in (await db.execute(select(Attachment).where(or_(*conditions)))).scalars().all():
        await delete_attachment(attachment, db)

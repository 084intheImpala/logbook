"""Manage files: all of a sample's photos and files on one page, to delete
several at once, move them to another of its steps or analyses (e.g. uploaded
to the wrong one) or rename them. Only the sample's own files: inherited
entries' files are managed on the sample they're recorded on.

Opened from a step or analysis (`?only=analysis:12`), it shows only that
entry's files. Files uploaded twice to the same place (same content) are
marked, so the extra copies can be ticked and deleted at once."""
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth import can_edit, can_edit_entry, load_sample, require_login
from backend.database import get_db
from backend.i18n import t
from backend.lineage import load_sample_full, own_items
from backend.models import Attachment, User
from backend.templating import templates
from backend.utils import clean_filename, delete_attachment, relocate_file, upload_folder

router = APIRouter(dependencies=[Depends(require_login)])

KIND = {"process": "step", "analysis": "analysis"}   # timeline kind → Attachment.entity_type


async def _groups(db: AsyncSession, sample, user: User) -> list[dict]:
    """The sample's own files grouped by where they hang: the sample itself
    (spec sheet), then each step and analysis in timeline order. Each group:
    key ("sample" / "step:3"), label, entry (or None), editable, attachments."""
    groups = [{"key": "sample", "entry": None, "kind": "sample", "label": None, "date": None,
               "editable": can_edit(user, sample), "entity": ("sample", sample.id)}]
    for item in own_items(sample, planned=True):
        kind = KIND[item.kind]
        groups.append({"key": f"{kind}:{item.entry.id}", "entry": item.entry, "kind": kind,
                       "label": item.technique, "date": item.entry.performed_at, "planned": item.entry.planned,
                       "editable": can_edit_entry(user, sample, item.entry), "entity": (kind, item.entry.id)})
    by_entity = {g["entity"]: g for g in groups}
    for g in groups:
        g["attachments"] = []
    conditions = [(Attachment.entity_type == k) & (Attachment.entity_id == i) for k, i in by_entity]
    rows = (await db.execute(select(Attachment).where(or_(*conditions))
                             .order_by(Attachment.uploaded_at, Attachment.id))).scalars()
    for att in rows:
        by_entity[(att.entity_type, att.entity_id)]["attachments"].append(att)
    for g in groups:
        g["extra_copies"] = _extra_copies(g["attachments"])
    return groups


def _extra_copies(attachments) -> set[int]:
    """Ids of the attachments that repeat an earlier one of the same place:
    the same content, or the same name and size (uploads already refuse the
    same content twice, but not older files or a photo resized differently)."""
    seen, extra = set(), set()
    for att in attachments:
        keys = {("name", att.original_filename, att.file_size)} | ({("sha", att.sha256)} if att.sha256 else set())
        if keys & seen:
            extra.add(att.id)
        seen |= keys
    return extra


def _only(groups, key: str | None):
    """The group asked for with `?only=` (a step's or analysis's), if it's one of the sample's."""
    return next((g for g in groups if key and g["key"] == key), None)


def _back(sample_id: int, only) -> RedirectResponse:
    query = f"?only={only['key']}" if only else ""
    return RedirectResponse(f"/samples/{sample_id}/files{query}", status_code=303)


@router.get("/samples/{sample_id}/files", response_class=HTMLResponse)
async def manage_files(request: Request, sample_id: int, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(require_login)):
    await load_sample(db, sample_id, current_user, "view")
    sample = await load_sample_full(db, sample_id)
    groups = await _groups(db, sample, current_user)
    only = _only(groups, request.query_params.get("only"))
    shown = [only] if only else groups
    return templates.TemplateResponse("samples/files.html", {
        "request": request,
        "current_user": current_user,
        "sample": sample,
        "groups": shown,
        "only": only,
        "targets": [g for g in groups if g["editable"]],   # files can still go to another entry
        "any_editable": any(g["editable"] and g["attachments"] for g in shown),
        "any_extra": any(g["editable"] and g["extra_copies"] for g in shown),
        "flash": request.session.pop("flash", None),
        "flash_error": request.session.pop("flash_error", None),
    })


def _renamed(old: str, new: str) -> str:
    """The new name as a file can hold it; the old extension is kept if the new name has none."""
    new = clean_filename(new.strip())[:200]
    if not Path(new).suffix and Path(old).suffix:
        new += Path(old).suffix
    return new


async def rename_file(db: AsyncSession, att: Attachment, name: str) -> None:
    """Give the file a new name, and its file on disk too (unless shared); also for the API."""
    att.original_filename = _renamed(att.original_filename, name)
    await relocate_file(att, db, Path(att.stored_filename).parent.as_posix(), att.original_filename)


async def move_files(db: AsyncSession, chosen: list[tuple[Attachment, dict]], target: dict) -> int:
    """Move the (attachment, its group) pairs to the `target` group (from `_groups`),
    files on disk too; one the target already shares is just dropped. How many
    moved (those already in the target don't count). Also for the API."""
    entity_type, entity_id = target["entity"]
    moved = 0
    for att, group in chosen:
        if group is target:
            continue
        if any(a.stored_filename == att.stored_filename for a in target["attachments"]):
            await delete_attachment(att, db)   # already there (shared copy): just drop this one
        else:
            att.entity_type, att.entity_id = entity_type, entity_id
            folder = await upload_folder(db, entity_type, entity_id,
                                         att.uploaded_at.date() if att.uploaded_at else date.today())
            await relocate_file(att, db, folder, att.original_filename)
            target["attachments"].append(att)
        moved += 1
    return moved


@router.post("/samples/{sample_id}/files")
async def change_files(request: Request, sample_id: int, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(require_login)):
    """action=delete / move (the ticked `att` ids; move to `target`) or rename
    (every `name-<id>` that changed)."""
    await load_sample(db, sample_id, current_user, "view")
    sample = await load_sample_full(db, sample_id)
    groups = await _groups(db, sample, current_user)
    editable = {att.id: (att, g) for g in groups if g["editable"] for att in g["attachments"]}
    form = await request.form()
    action = form.get("action")
    back = _back(sample_id, _only(groups, form.get("only")))

    if action == "rename":
        renamed = 0
        for key, value in form.items():
            if not key.startswith("name-") or not key[5:].isdigit():
                continue
            att, _ = editable.get(int(key[5:]), (None, None))
            if att is None or not str(value).strip() or str(value).strip() == att.original_filename:
                continue
            await rename_file(db, att, str(value))
            renamed += 1
        await db.commit()
        request.session["flash"] = t(request, "Renamed {n} file(s).", n=renamed)
        return back

    ids = [int(v) for v in form.getlist("att") if str(v).isdigit()]
    chosen = [editable[i] for i in dict.fromkeys(ids) if i in editable]
    if not chosen:
        request.session["flash_error"] = t(request, "Tick at least one file you can change.")
        return back

    if action == "delete":
        for att, _ in chosen:
            await delete_attachment(att, db)
        await db.commit()
        request.session["flash"] = t(request, "Deleted {n} file(s). They wait in the trash for a while.", n=len(chosen))
        return back

    if action == "move":
        target = next((g for g in groups if g["key"] == form.get("target") and g["editable"]), None)
        if target is None:
            request.session["flash_error"] = t(request, "Choose where to move the files to.")
            return back
        moved = await move_files(db, chosen, target)
        await db.commit()
        request.session["flash"] = t(request, "Moved {n} file(s).", n=moved)
        return back

    raise HTTPException(status_code=400, detail="Unknown action")

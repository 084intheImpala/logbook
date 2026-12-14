"""Admin page for the shared dropdown lists (Configurations → Dropdown lists): rename a value everywhere it is
used, which merges it into another value already in the list, or take an unused one off. Rules in list_values.py."""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend import list_values
from backend.activity import log as log_activity
from backend.database import get_db
from backend.i18n import t
from backend.models import User
from backend.routers.admin import require_admin
from backend.templating import templates

router = APIRouter(prefix="/admin/lists", tags=["lists"])
BACK = "/admin/lists"


def renamed_detail(done: list_values.Renamed) -> str:
    """The activity log's detail (English, as the rest of the log's details)."""
    how = "merged into" if done.merged else "renamed to"
    return f"{done.old} {how} {done.new}: {done.entries} entries, {done.others} other uses"


@router.get("", response_class=HTMLResponse)
async def lists_page(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    return templates.TemplateResponse("admin/lists.html", {
        "request": request, "current_user": admin, "lists": await list_values.lists(db),
        "open_list": request.query_params.get("list"),
        "flash": request.session.pop("flash", None), "flash_error": request.session.pop("flash_error", None),
    })


@router.post("/rename")
async def rename_value(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    form = await request.form()
    list_name, old, new = form.get("list") or "", form.get("value") or "", form.get("new") or ""
    try:
        done = await list_values.rename(db, list_name, old, new)
    except ValueError as e:
        request.session["flash_error"] = t(request, e.args[0], **e.args[1])
    else:
        log_activity(db, admin, "list_value_renamed", f"{list_name}: {done.old}", detail=renamed_detail(done))
        await db.commit()
        message = ("{old} merged into {new}: {entries} entries changed." if done.merged
                   else "{old} renamed to {new}: {entries} entries changed.")
        request.session["flash"] = t(request, message, old=done.old, new=done.new, entries=done.entries)
    return RedirectResponse(f"{BACK}?list={list_name}#list-{list_name}", status_code=303)


@router.post("/remove")
async def remove_value(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    form = await request.form()
    list_name, value = form.get("list") or "", form.get("value") or ""
    try:
        await list_values.remove(db, list_name, value)
    except ValueError as e:
        request.session["flash_error"] = t(request, e.args[0], **e.args[1])
    else:
        log_activity(db, admin, "list_value_removed", f"{list_name}: {value}")
        await db.commit()
        request.session["flash"] = t(request, "{value} taken off the list.", value=value)
    return RedirectResponse(f"{BACK}?list={list_name}#list-{list_name}", status_code=303)

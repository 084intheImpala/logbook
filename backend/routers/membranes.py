"""The Add membranes form (backend/membranes.py): membranes from implanted bulk pieces put on a sample."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import membranes
from backend.auth import load_sample, require_login
from backend.choices import LOCATION_LIST, option_lists, remember
from backend.database import get_db
from backend.i18n import t
from backend.lineage import MEMBRANES_TYPE_NAME
from backend.models import ProcessStep, ProcessStepType
from backend.params import parse_date, parse_form
from backend.performers import apply_performer, tell_performer, users_for_form
from backend.templating import templates

router = APIRouter(prefix="/samples", tags=["membranes"])


async def _step(db: AsyncSession, sample_id: int, step_id: int) -> ProcessStep:
    step = await db.get(ProcessStep, step_id)
    name = (await db.execute(select(ProcessStepType.name).where(ProcessStepType.id == step.step_type_id))).scalar() \
        if step else None
    if step is None or step.sample_id != sample_id or name != MEMBRANES_TYPE_NAME:
        raise HTTPException(status_code=404, detail="Step not found")
    return step


async def _form(request: Request, db: AsyncSession, user, sample, step, chosen: dict[int, int], error=None,
                values=None, status_code=200):
    step_type = await membranes.step_type(db)
    return templates.TemplateResponse("samples/membranes.html", {
        "request": request, "current_user": user, "sample": sample, "entry": step,
        "schema": step_type.parameter_schema or [], "values": values if values is not None else (step.parameters or {} if step else {}),
        "options": await option_lists(db), "users": await users_for_form(db),
        "candidates": await membranes.candidates(db, user, sample, keep=chosen), "chosen": chosen,
        "location_list": LOCATION_LIST, "error": error,
    }, status_code=status_code)


@router.get("/{sample_id}/membranes/new", response_class=HTMLResponse)
async def new_form(request: Request, sample_id: int, source: int | None = None, db: AsyncSession = Depends(get_db),
                   current_user=Depends(require_login)):
    sample = await load_sample(db, sample_id, current_user, "edit")
    return await _form(request, db, current_user, sample, None, {source: 1} if source else {})


@router.get("/{sample_id}/membranes/{step_id}", response_class=HTMLResponse)
async def edit_form(request: Request, sample_id: int, step_id: int, db: AsyncSession = Depends(get_db),
                    current_user=Depends(require_login)):
    sample = await load_sample(db, sample_id, current_user, "edit")
    step = await _step(db, sample_id, step_id)
    chosen = {m.source_sample_id: m.count for m in (await membranes.sources_of(db, [step.id])).get(step.id, [])
              if m.source_sample_id}
    return await _form(request, db, current_user, sample, step, chosen)


def _counts(form) -> dict[int, int]:
    out = {}
    for key, value in form.multi_items():
        if key.startswith("count_") and key[6:].isdigit() and str(value).strip().isdigit():
            out[int(key[6:])] = int(str(value).strip())
    return out


async def save(request: Request, db: AsyncSession, user, sample, step):
    form = await request.form()
    chosen = _counts(form)
    schema = (await membranes.step_type(db)).parameter_schema or []
    params, picked = parse_form(form, schema)
    location = str(form.get("location", "")).strip()
    try:
        step = await membranes.save(db, user, sample, step, chosen, params, parse_date(str(form.get("performed_at", ""))),
                                    str(form.get("notes", "")), location)
    except membranes.MembraneError as e:   # raised before anything changed
        return await _form(request, db, user, sample, step, chosen, t(request, e.text, **e.values), params,
                           status_code=400)
    newly = await apply_performer(db, step, str(form.get("performer", "")), str(form.get("performed_by", "")))
    await remember(db, picked + [(LOCATION_LIST, location)], user.id)
    await db.commit()
    await tell_performer(request, newly, user, [sample], MEMBRANES_TYPE_NAME)
    return RedirectResponse(f"/samples/{sample.id}#step-{step.id}", status_code=303)


@router.post("/{sample_id}/membranes/new")
async def create(request: Request, sample_id: int, db: AsyncSession = Depends(get_db),
                 current_user=Depends(require_login)):
    sample = await load_sample(db, sample_id, current_user, "edit")
    return await save(request, db, current_user, sample, None)


@router.post("/{sample_id}/membranes/{step_id}")
async def update(request: Request, sample_id: int, step_id: int, db: AsyncSession = Depends(get_db),
                 current_user=Depends(require_login)):
    sample = await load_sample(db, sample_id, current_user, "edit")
    return await save(request, db, current_user, sample, await _step(db, sample_id, step_id))

"""Adding, editing and deleting analyses (the form itself is in backend/entry_forms.py)."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from backend.database import get_db
from backend.models import Analysis
from backend.timeline import renumber
from backend.auth import require_login, load_sample, can_edit_entry, can_view
from backend.entry_forms import ANALYSIS, form_page, save, get_entry, overwrite_check
from backend.utils import delete_attachments_of

router = APIRouter()


@router.get("/{sample_id}/analyses/new", response_class=HTMLResponse)
async def new_form(request: Request, sample_id: int, db: AsyncSession = Depends(get_db),
                   current_user=Depends(require_login)):
    sample = await load_sample(db, sample_id, current_user, "propose")
    return await form_page(request, db, ANALYSIS, sample, None, current_user)


@router.post("/{sample_id}/analyses/new")
async def create(request: Request, sample_id: int, db: AsyncSession = Depends(get_db),
                 current_user=Depends(require_login)):
    sample = await load_sample(db, sample_id, current_user, "propose")
    return await save(request, db, ANALYSIS, sample, None, current_user)


async def _editable(db, sample_id: int, entry_id: int, user):
    """The sample and entry, if `user` may edit the entry (its performer may, too)."""
    sample = await load_sample(db, sample_id, user, "summary")
    entry = await get_entry(db, ANALYSIS, sample_id, entry_id)
    if not can_edit_entry(user, sample, entry):
        raise HTTPException(status_code=403, detail="You don't have access to this sample.")
    return sample, entry


@router.get("/{sample_id}/analyses/{analysis_id}/edit", response_class=HTMLResponse)
async def edit_form(request: Request, sample_id: int, analysis_id: int, db: AsyncSession = Depends(get_db),
                    current_user=Depends(require_login)):
    sample, entry = await _editable(db, sample_id, analysis_id, current_user)
    return await form_page(request, db, ANALYSIS, sample, entry, current_user)


@router.post("/{sample_id}/analyses/{analysis_id}/edit")
async def update(request: Request, sample_id: int, analysis_id: int, db: AsyncSession = Depends(get_db),
                 current_user=Depends(require_login)):
    sample, entry = await _editable(db, sample_id, analysis_id, current_user)
    return await save(request, db, ANALYSIS, sample, entry, current_user)


@router.post("/{sample_id}/analyses/{analysis_id}/edit/check")
async def check_overwrite(request: Request, sample_id: int, analysis_id: int, db: AsyncSession = Depends(get_db),
                          current_user=Depends(require_login)):
    """Asked by the form before saving changes to a whole run (see overwrite_check)."""
    sample, entry = await _editable(db, sample_id, analysis_id, current_user)
    return await overwrite_check(request, db, ANALYSIS, sample, entry, current_user)


async def _copyable(db, sample_id: int, entry_id: int, user):
    """The sample and analysis to duplicate, if `user` can see it (whoever
    performed it can, too). Where the copies go is checked when saving."""
    sample = await load_sample(db, sample_id, user, "summary")
    entry = await get_entry(db, ANALYSIS, sample_id, entry_id)
    if not can_edit_entry(user, sample, entry) and (entry.status == "pending" or not can_view(user, sample)):
        raise HTTPException(status_code=403, detail="You don't have access to this sample.")
    return sample, entry


@router.get("/{sample_id}/analyses/{analysis_id}/duplicate", response_class=HTMLResponse)
async def duplicate_form(request: Request, sample_id: int, analysis_id: int, db: AsyncSession = Depends(get_db),
                         current_user=Depends(require_login)):
    """A new analysis like this one (same type, parameters, place, procedure), for the samples ticked."""
    sample, entry = await _copyable(db, sample_id, analysis_id, current_user)
    return await form_page(request, db, ANALYSIS, sample, None, current_user, copy_of=entry)


@router.post("/{sample_id}/analyses/{analysis_id}/duplicate")
async def duplicate(request: Request, sample_id: int, analysis_id: int, db: AsyncSession = Depends(get_db),
                    current_user=Depends(require_login)):
    sample, entry = await _copyable(db, sample_id, analysis_id, current_user)
    return await save(request, db, ANALYSIS, sample, None, current_user, copy_of=entry)


@router.post("/{sample_id}/analyses/{analysis_id}/delete")
async def delete_analysis(
    sample_id: int,
    analysis_id: int,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    await load_sample(db, sample_id, current_user, "edit")
    result = await db.execute(
        select(Analysis).where(Analysis.id == analysis_id, Analysis.sample_id == sample_id)
    )
    analysis = result.scalar_one_or_none()
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    await remove_analysis(db, analysis)
    await db.commit()
    return RedirectResponse(f"/samples/{sample_id}", status_code=303)


async def remove_analysis(db: AsyncSession, analysis: Analysis):
    """Delete `analysis` from its sample only (its copies on the run's other
    samples stay), its files to the trash unless shared; then close the gap in
    the timeline. Not committed."""
    sample_id = analysis.sample_id
    await delete_attachments_of(db, analysis_ids=[analysis.id])   # to the trash, unless shared
    await db.delete(analysis)
    await db.flush()
    await renumber(db, sample_id)

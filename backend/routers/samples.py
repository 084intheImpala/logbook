import logging
from datetime import date, datetime
from fastapi import APIRouter, Depends, HTTPException, Request, Form, Query, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete as sa_delete, func, select, update as sa_update
from sqlalchemy.exc import IntegrityError

from backend.images import is_photo
from backend.database import get_db
from backend.models import (DEFAULT_VISIBILITY, SAMPLE_CONDITIONS, Sample, SampleShare, ProcessStep, ProcessStepType, Analysis, Attachment,
                            Substrate, Project, StudySample, BookingSample, MembraneSource, Manifesto, ManifestoSample, Team, User, Suggestion, SAMPLE_TYPES, SAMPLE_TYPE_HELP, VISIBILITY, AccessRequest)
from backend.sample_ids import next_code, piece_codes
from backend.sample_import import team_prefix
from backend import recode
from backend.routers import search
from backend.activity import log as log_activity
from backend.utils import save_upload, chosen_files, delete_attachments_of, public_url
from backend.auth import (require_login, load_sample, can_view, can_edit, can_edit_entry, can_propose, can_decide,
                          coordinates_user, in_owner_team, is_coordinator_of, is_mine, is_owner, is_performer,
                          SAMPLE_LISTS, in_list, samples_worked_on,
                          is_proposer)
from backend import timeline as tl
from backend import bulk_sets, manifestos, membranes
from backend.lineage import CUT_TYPE_NAME, MEMBRANES_TYPE_NAME, load_sample_full, load_samples_full, load_family, pieces_of
from backend import layers as layer_stack
from backend.deposition_rate import DEPOSITION_TYPE_NAME, average, rate_points
from backend.params import parse_date, describe
from backend.choices import FILM_LIST, LOCATION_LIST, canonical, option_lists, remember
from backend.seed import PROCESS_STEP_TYPES
from backend.config import settings
from backend.email_utils import send_confirm_samples_email, send_declined_email, send_recoded_email
from backend.i18n import t
from backend.bookings import of_sample as bookings_of_sample
from backend.studies import can_view_study, owned_studies, studies_of_sample

router = APIRouter()
log = logging.getLogger("uvicorn.error")
from backend.templating import templates


def parse_tags(text: str) -> list[str] | None:
    """Split a comma-separated tag string, dropping blanks and duplicates (case-insensitive)."""
    tags, seen = [], set()
    for t in text.split(","):
        t = t.strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            tags.append(t)
    return tags or None


async def all_tags(db: AsyncSession) -> list[str]:
    rows = (await db.execute(select(Sample.tags))).scalars()
    return sorted({t for tags in rows for t in tags or []}, key=str.lower)




async def _attachments_for(db: AsyncSession, entity_type: str, entity_ids: list[int]) -> dict[int, list]:
    if not entity_ids:
        return {}
    result = await db.execute(
        select(Attachment)
        .where(Attachment.entity_type == entity_type, Attachment.entity_id.in_(entity_ids))
        .order_by(Attachment.uploaded_at)
    )
    grouped: dict[int, list] = {eid: [] for eid in entity_ids}
    for att in result.scalars():
        grouped[att.entity_id].append(att)
    return grouped


@router.get("/", response_class=HTMLResponse)
async def list_samples(
    request: Request,
    show: str = "mine",
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    """The Samples page: "My samples" (`auth.is_mine`, the default), "Shared with me" (`auth.is_shared_with`)
    or all of them; as a tree (pieces under their sample) or, once something is searched for, the search
    results (`search.py`)."""
    show = show if show in SAMPLE_LISTS else "mine"
    result = await db.execute(select(Sample).order_by(Sample.created_at.desc()))
    all_samples = result.scalars().all()
    worked_on = await samples_worked_on(db, current_user)
    lists = {name: [s for s in all_samples if in_list(current_user, s, name, worked_on)] for name in SAMPLE_LISTS}
    samples_list = lists[show]
    context = {
        "request": request,
        "show": show,
        # The buttons count samples, not the pieces cut from them (those are in the line under the title)
        **{f"n_{name}": sum(1 for s in found if not s.cut_step_id) for name, found in lists.items()},
        "n_shown": sum(1 for s in samples_list if not s.cut_step_id),
        "n_shown_pieces": sum(1 for s in samples_list if s.cut_step_id),
        "to_confirm": [s for s in all_samples if s.owner_id == current_user.id and s.requested_by_id],
        "flash": request.session.pop("flash", None),
        "can_view": can_view,
        "current_user": current_user,
        "searching": search.has_filters(request.query_params),
    }
    if context["searching"]:
        context |= await search.search_context(request, db, current_user, show)
        return templates.TemplateResponse("samples/list.html", context)

    by_id = {s.id: s for s in samples_list}
    parent_of = dict((await db.execute(
        select(Sample.id, ProcessStep.sample_id).join(ProcessStep, Sample.cut_step_id == ProcessStep.id)
    )).all())
    # Shown as a tree: original samples (newest first), each followed by its
    # pieces sorted by ID, pieces of pieces nested one level further.
    pieces: dict[int, list[Sample]] = {}
    for s in samples_list:
        if s.id in parent_of:
            pieces.setdefault(parent_of[s.id], []).append(s)
    rows = []

    def add(sample, ancestors):
        rows.append({"sample": sample, "depth": len(ancestors), "ancestors": ancestors,
                     "pieces": len(pieces.get(sample.id, []))})
        for piece in sorted(pieces.get(sample.id, []), key=lambda p: p.code or ""):
            add(piece, ancestors + [sample.id])

    for s in samples_list:
        if parent_of.get(s.id) not in by_id:
            add(s, [])
    # Ticked before switching Mine / All or clearing a search: still ticked
    selected_ids = list(dict.fromkeys(int(i) for i in request.query_params.getlist("sel") if i.isdigit()))
    context |= {"samples": samples_list, "rows": rows, "selected_ids": selected_ids, "group_by": "",
                "group_by_options": search.GROUP_BY, "sample_types": SAMPLE_TYPES,
                "filters": {k: "" for k in search.FILTERS},
                "options": await search.light_options(db, current_user, all_samples)}
    return templates.TemplateResponse("samples/list.html", context)


# ── Deleting several samples (ticked on the list) ─────────────────────────────


async def _deletion_plan(db: AsyncSession, ids: list[int], user) -> tuple[list[Sample], list[tuple[Sample, str]]]:
    """Which of the ticked samples can go, in an order that deletes pieces before the sample they were cut
    from, and which can't (with why). The rules are a single delete's: owner rights, and a sample whose
    pieces stay can't go (they inherit its history), so all of its pieces must be ticked and deletable too."""
    samples = {s.id: s for s in (await db.execute(select(Sample).where(Sample.id.in_(ids)))).scalars()}
    descendants = {sid: {p.id for p in await pieces_of(db, sid)} for sid in samples}
    reason: dict[int, str] = {sid: "not_owner" for sid, s in samples.items() if not is_owner(user, s)}
    changed = True
    while changed:   # a sample is held back by any piece that stays
        changed = False
        for sid in samples:
            if sid not in reason and not descendants[sid] <= (set(samples) - set(reason)):
                reason[sid], changed = "pieces", True
    ok = [s for sid, s in samples.items() if sid not in reason]
    ok.sort(key=lambda s: -len([a for a in samples if s.id in descendants[a]]))   # deepest pieces first
    refused = [(samples[sid], why) for sid, why in reason.items()]
    return ok, sorted(refused, key=lambda r: r[0].code or "")


@router.get("/delete-selected", response_class=HTMLResponse)
async def delete_selected_form(
    request: Request,
    ids: list[int] = Query([]),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    """Asks before deleting the samples ticked on the list (nothing is deleted here)."""
    return await _delete_selected_page(request, db, list(dict.fromkeys(ids)), current_user)


async def _delete_selected_page(request: Request, db: AsyncSession, ids: list[int], current_user,
                                error: str | None = None):
    ok, refused = await _deletion_plan(db, ids, current_user)
    return templates.TemplateResponse("samples/delete_selected.html", {
        "request": request, "current_user": current_user, "error": error,
        "deletable": sorted(ok, key=lambda s: s.code or ""), "refused": refused},
        status_code=400 if error else 200)


@router.post("/delete-selected")
async def delete_selected(
    request: Request,
    ids: list[str] = Form([]),
    confirm: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    """Deletes the ticked samples that can go, once the number of them is typed in `confirm`, as the
    page asks (worked out again now: if it changed since, nothing is deleted and the page asks again)."""
    wanted = list(dict.fromkeys(int(i) for i in ids if i.isdigit()))
    ok, _refused = await _deletion_plan(db, wanted, current_user)
    if not ok or confirm.strip() != str(len(ok)):
        return await _delete_selected_page(
            request, db, wanted, current_user,
            t(request, "Nothing was deleted: type {n} to confirm.", n=len(ok)) if ok else None)
    for sample in ok:
        await delete_one(db, sample, current_user)
    await db.commit()
    request.session["flash"] = (t(request, "Deleted 1 sample.") if len(ok) == 1 else
                                t(request, "Deleted {n} samples.", n=len(ok)))
    return RedirectResponse("/samples/", status_code=303)


async def _form_context(db: AsyncSession, request: Request, current_user, sample, editing: bool, error=None):
    return {
        "request": request,
        "sample": sample,
        "editing": editing,
        "error": error,
        "sample_types": SAMPLE_TYPES,
        "sample_type_help": SAMPLE_TYPE_HELP,
        "visibilities": VISIBILITY,
        "substrates": (await db.execute(select(Substrate).order_by(Substrate.material, Substrate.name))).scalars().all(),
        "projects": (await db.execute(select(Project).order_by(Project.name))).scalars().all(),
        "spec_files": await _attachments_for(db, "sample", [sample.id]) if editing else {},
        "known_tags": await all_tags(db),
        "film_materials": (await option_lists(db)).get(FILM_LIST, []),
        "users": (await db.execute(select(User).order_by(User.username))).scalars().all()
                 if editing and current_user.is_admin else [],
        # Who a new sample can be created for (it gets their initials), or who
        # the owner can give it to. Admins reassign with the "users" list instead.
        "researchers": await _researchers(db)
                       if not editing or ((sample.owner_id == current_user.id or in_owner_team(current_user, sample))
                                          and not current_user.is_admin)
                       else [u for u in await _researchers(db) if coordinates_user(current_user, u)]
                       if editing and not current_user.is_admin and is_coordinator_of(current_user, sample) else [],
        # Admins and the coordinator of the owner's team hand a sample over without the new owner confirming
        "direct_handover": current_user.is_admin or (editing and is_coordinator_of(current_user, sample)),
        "now_year": date.today().year,
        "current_user": current_user,
        # Owner, admin and the owner's coordinators set it, on the Sharing panel or here
        "can_set_visibility": not editing or is_owner(current_user, sample),
    }


def _apply_form(sample: Sample, form: dict):
    """Copy submitted fields onto the sample, dropping those its type doesn't use."""
    sample.sample_type = form["sample_type"] if form["sample_type"] in SAMPLE_TYPES else "thin_film"
    project = sample.sample_type == "project"
    sample.label = form["label"].strip() or None
    sample.substrate_id = (None if project
                           else int(form["substrate_id"]) if form["substrate_id"].isdigit() else None)
    sample.project_id = int(form["project_id"]) if project and form["project_id"].isdigit() else None
    sample.substrate_dimensions = form["substrate_dimensions"].strip() or None
    sample.film_material = form["film_material"].strip() or None if sample.sample_type == "thin_film" else None
    sample.external_id = form["external_id"].strip() or None if sample.sample_type != "thin_film" else None
    if not project:
        sample.supplier = None   # only samples that were commercial before 0010 have one
    sample.description = form["description"].strip() or None
    sample.tags = parse_tags(form["tags"])


def _tr(request: Request):
    """The page's language for messages from the shared functions below (the API passes plain English)."""
    return lambda text, **values: t(request, text, **values)


async def _validate(request: Request | None, db: AsyncSession, sample: Sample, new_files: list[UploadFile],
                    tr=None) -> str | None:
    tr = tr or _tr(request)
    # A bulk piece of a bulk set, or one whose set couldn't be found (tagged so), has no library substrate
    from backend.bulk_sets import UNKNOWN_SET_TAG
    no_substrate_ok = sample.sample_type == "bulk" and (sample.bulk_set_id or UNKNOWN_SET_TAG in (sample.tags or []))
    if sample.sample_type in ("thin_film", "bulk") and not no_substrate_ok:
        if not sample.substrate_id or not await db.get(Substrate, sample.substrate_id):
            return tr("Choose the substrate from the library (add it on the Substrates tab if it's missing).")
    if sample.sample_type == "project":
        if not sample.project_id or not await db.get(Project, sample.project_id):
            return tr("Choose the project the sample belongs to (add it under Catalogue → Partners if it's missing).")
        if not sample.description:
            return tr("A project sample needs a description.")
    return None


async def set_fields(db: AsyncSession, sample: Sample, fields: dict, by_id: int, tr) -> str | None:
    """Put the sample form's fields on an existing sample (film material in the list's spelling) and
    check them, as the Edit page does; the error, if any (then roll back). A new film material joins its list."""
    fields = fields | {"film_material": await canonical(db, FILM_LIST, fields["film_material"])}
    _apply_form(sample, fields)
    error = await _validate(None, db, sample, [], tr)
    if not error and sample.sample_type == "thin_film":
        await remember(db, [(FILM_LIST, fields["film_material"])], by_id)
    return error


async def add_sample(db: AsyncSession, by: User, fields: dict, visibility: str, owner: User | None, tr,
                     team: Team | None = None) -> tuple[Sample, bool, str | None]:
    """Create a sample from the form's fields, as the New Sample page does: it gets the owner's
    initials (a project sample its project's code, a team-owned one the team's prefix). Given to
    someone else by a non-admin, it waits for them to confirm. Returns (the sample, waiting, error);
    on an error nothing is added. Flushed, not committed."""
    # Plain values: the retry below rolls back, which expires loaded objects.
    by_id, by_admin = by.id, by.is_admin
    fields = fields | {"film_material": await canonical(db, FILM_LIST, fields["film_material"])}
    user_id, initials = (owner.id, owner.initials) if owner else (None, None)
    team_id, team_name = (team.id, team.name) if team else (None, None)
    if team:
        initials = team_prefix(team)
    pending = False

    def new_sample() -> Sample:
        nonlocal pending
        sample = Sample()
        _apply_form(sample, fields)
        sample.visibility = visibility if visibility in VISIBILITY else DEFAULT_VISIBILITY
        if team_id:
            sample.owner_team_id = team_id
        elif user_id:
            pending = _hand_over(sample, user_id, by_id, by_admin)
        return sample

    sample = new_sample()
    error = await _validate(None, db, sample, [], tr)
    if not error and sample.sample_type == "project":
        initials = (await db.get(Project, sample.project_id)).code
    elif not error and team_id and not initials:
        error = tr("The team name {name} can't be used for sample IDs (it needs 2 to 6 letters or digits).",
                   name=team_name)
    elif not error and not initials:
        error = tr("That researcher hasn't set their initials yet, so their samples can't get an ID.")
    if error:
        return sample, False, error

    # Two people creating samples at once could race for the same number; retry.
    for _ in range(5):
        sample.code = await next_code(db, initials)
        db.add(sample)
        try:
            await db.flush()
            break
        except IntegrityError:
            await db.rollback()
            sample = new_sample()
    if sample.sample_type == "thin_film":
        await remember(db, [(FILM_LIST, fields["film_material"])], by_id)
    return sample, pending, None


def _form_fields(sample_type, label, substrate_id, project_id, substrate_dimensions, film_material,
                 external_id, supplier, description, tags) -> dict:
    return dict(sample_type=sample_type, label=label, substrate_id=substrate_id, project_id=project_id,
                substrate_dimensions=substrate_dimensions, film_material=film_material,
                external_id=external_id, supplier=supplier, description=description, tags=tags)


def _coded_by(sample: Sample) -> tuple:
    """What the sample's ID is numbered under: its project's code or the owner's initials.
    Changing it (thin film or bulk to project and back, or to another project) leaves the ID out of step."""
    return ("project", sample.project_id) if sample.sample_type == "project" else ("owner", None)


async def _code_prompt(db: AsyncSession, request: Request, sample: Sample) -> dict | None:
    """Set after a type change that moved the ID's prefix: what the page should offer.
    None if the flag isn't set or the ID already fits."""
    if request.session.pop("code_prompt", None) != sample.id or not sample.code:
        return None
    if sample.sample_type == "project":
        project = await db.get(Project, sample.project_id) if sample.project_id else None
        prefix, source = (project.code, f"project:{project.id}") if project else (None, None)
    else:
        prefix, source = (sample.owner.initials, f"user:{sample.owner_id}") if sample.owner else (None, None)
    if not prefix or sample.code.split("-")[0] == prefix:
        return None
    year = sample.code.split("-")[1] if sample.code.count("-") >= 2 else None
    return {"prefix": prefix, "source": source,
            "new_code": await next_code(db, prefix, int(year) if year and year.isdigit() else None)}


@router.get("/new", response_class=HTMLResponse)
async def new_sample_form(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    sample = Sample(sample_type="thin_film", visibility=DEFAULT_VISIBILITY)
    return templates.TemplateResponse(
        "samples/form.html", await _form_context(db, request, current_user, sample, editing=False))


@router.post("/new")
async def create_sample(
    request: Request,
    sample_type: str = Form("thin_film"),
    label: str = Form(""),
    substrate_id: str = Form(""),
    project_id: str = Form(""),
    substrate_dimensions: str = Form(""),
    film_material: str = Form(""),
    external_id: str = Form(""),
    supplier: str = Form(""),
    description: str = Form(""),
    tags: str = Form(""),
    owner_id: str = Form(""),
    visibility: str = Form(DEFAULT_VISIBILITY),
    files: list[UploadFile | str] = File([]),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    """Create a sample, for yourself or on behalf of another researcher. It gets
    the owner's initials (a project sample gets its project's code). An
    admin's goes straight to the owner; anyone else's waits for the owner to
    confirm it, and the creator gets edit access."""
    # Plain values: add_sample may roll back, which expires loaded objects.
    username, by_name = current_user.username, current_user.display_name
    owner = current_user
    if owner_id.isdigit() and int(owner_id) != current_user.id:
        owner = await db.get(User, int(owner_id))
    owner_name, owner_email = (owner.display_name, owner.email) if owner else (None, None)
    files = chosen_files(files)
    sample, pending, error = await add_sample(
        db, current_user, _form_fields(sample_type, label, substrate_id, project_id, substrate_dimensions, film_material,
                                       external_id, supplier, description, tags), visibility, owner, _tr(request))
    if error:
        return templates.TemplateResponse(
            "samples/form.html", await _form_context(db, request, current_user, sample, False, error),
            status_code=400)
    for f in files:
        await save_upload(f, "sample", sample.id, db, uploaded_by=username)
    await db.commit()
    if pending:
        request.session["flash"] = t(
            request, "Created for {name}. They'll be asked to confirm it; meanwhile you can edit it.",
            name=owner_name)
        await _ask_to_confirm(request, by_name, owner_name, owner_email, [sample])
    return RedirectResponse(f"/samples/{sample.id}", status_code=303)


def answer_hand_over(sample: Sample, accept: bool) -> User | None:
    """The owner accepts a sample given to them, or declines it: it goes back to whoever gave it
    (its ID doesn't change), who loses the edit share kept meanwhile. Returns the giver when declined."""
    giver = None
    if not accept:
        giver = sample.requested_by
        sample.shares = [sh for sh in sample.shares if sh.user_id != giver.id]
        sample.owner_id = giver.id
    sample.requested_by_id = None
    return giver


async def tell_declined(giver: User, by_name: str, sample: Sample):
    """E-mail the giver that their sample came back. Call after committing."""
    if settings.SMTP_PASSWORD and giver.email:
        try:
            await send_declined_email(giver.email, by_name, sample)
        except Exception:
            pass  # they'll still find it in their samples


@router.post("/{sample_id}/confirm")
async def confirm_sample(
    request: Request,
    sample_id: int,
    accept: str = Form(""),
    back: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    """The owner accepts a sample assigned to them, or declines it, which
    hands it back to whoever assigned it (its ID doesn't change). From the
    Approvals page, `back` returns there."""
    sample = await load_sample(db, sample_id, current_user, "summary")
    if sample.owner_id != current_user.id or not sample.requested_by_id:
        raise HTTPException(status_code=403, detail="There's nothing for you to confirm on this sample.")
    giver = answer_hand_over(sample, bool(accept))
    if accept:
        request.session["flash"] = t(request, "Sample confirmed: it's now in your samples.")
    else:
        request.session["flash"] = t(request, "Declined: {sample} now belongs to {name}.",
                                      sample=sample.title, name=giver.display_name)
    await db.commit()
    if giver:
        await tell_declined(giver, current_user.display_name, sample)
    if back == "/approvals":
        return RedirectResponse(back, status_code=303)
    return RedirectResponse(f"/samples/{sample_id}" if accept else "/samples/", status_code=303)


@router.get("/{sample_id}", response_class=HTMLResponse)
async def sample_detail(
    request: Request,
    sample_id: int,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    return templates.TemplateResponse("samples/detail.html", await _page(request, db, sample_id, current_user) | {
        "flash": request.session.pop("flash", None),
        "flash_error": request.session.pop("flash_error", None),
        "rate_prompt": request.session.pop("rate_prompt", None),
    })


@router.get("/{sample_id}/print", response_class=HTMLResponse)
async def sample_print(
    request: Request,
    sample_id: int,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    """Everything on the sample's page, laid out for printing (or saving as a
    PDF from the browser) to go with the sample: photos as small previews,
    files listed by name."""
    page = await _page(request, db, sample_id, current_user)
    return templates.TemplateResponse("samples/print.html", page | {
        "printed_at": datetime.now().replace(microsecond=0),
        "page_url": public_url(request.app.url_path_for("sample_detail", sample_id=sample_id)),
    })


async def _page(request: Request, db: AsyncSession, sample_id: int, current_user) -> dict:
    """What the sample's page shows (also its printable version)."""
    sample = await load_sample_full(db, sample_id)
    if not sample:
        raise HTTPException(status_code=404, detail="Sample not found")
    viewable = can_view(current_user, sample)
    fam = await load_family(db, sample)
    items = fam["family"].timeline(sample, planned=True)

    # Viewing a piece includes its inherited history; inherited entries are
    # also visible to whoever can view the sample they're recorded on.
    def visible(item):
        return (viewable or is_performer(current_user, item.entry)
                or (item.source is not sample and can_view(current_user, item.source)))

    shown = [i for i in items if visible(i)]
    step_attachments = await _attachments_for(db, "step", [i.entry.id for i in shown if i.kind == "process"])
    analysis_attachments = await _attachments_for(db, "analysis", [i.entry.id for i in shown if i.kind == "analysis"])

    runs = await _run_samples(db, [i.entry for i in items if i.entry.run_id], sample.id)
    membrane_sources = await membranes.sources_of(
        db, [i.entry.id for i in items if i.kind == "process" and i.technique == MEMBRANES_TYPE_NAME])

    own_count = sum(1 for i in items if i.source is sample)
    timeline, own_index = [], 0
    for item in items:
        e, inherited = item.entry, item.source is not sample
        path = "steps" if item.kind == "process" else "analyses"
        attachments = step_attachments if item.kind == "process" else analysis_attachments
        timeline.append({
            "kind": item.kind,
            "id": e.id,
            "type_name": item.technique,
            "params": describe(e.parameters, (e.step_type if item.kind == "process" else e.analysis_type).parameter_schema),
            "location": e.location,
            "run": runs.get(e.run_id, []) if e.run_id else [],
            "notes": e.notes,
            "device": e.device.label if item.kind == "analysis" and e.device else None,
            "made_devices": [d.label for d in item.source.devices if d.made_step_id == e.id] if item.kind == "process" else [],
            "performed_by": e.performer_name,
            "editable": not inherited and can_edit_entry(current_user, sample, e),
            "performed_at": e.performed_at,
            "visible": visible(item),
            "inherited": inherited,
            "source": item.source,
            "first_own": not inherited and own_index == 0,
            "last_own": not inherited and own_index == own_count - 1,
            "pieces": fam["pieces_by_cut"].get(e.id, []) if not inherited else [],
            "photos": [a for a in attachments.get(e.id, []) if is_photo(a)],
            "files": [a for a in attachments.get(e.id, []) if not is_photo(a)],
            "planned": e.planned,
            "procedure": e.procedure,   # the procedure followed, if recorded
            "edit_url": (f"/samples/{sample_id}/membranes/{e.id}"
                         if item.kind == "process" and item.technique == MEMBRANES_TYPE_NAME
                         else f"/samples/{sample_id}/{path}/{e.id}/edit"),
            # Add membranes: the pieces they came from
            "membranes_from": membrane_sources.get(e.id, []) if item.kind == "process" else [],
            "delete_url": f"/samples/{sample_id}/{path}/{e.id}/delete",
            # Analyses can be duplicated onto other samples (from the sample they're on)
            "duplicate_url": f"/samples/{item.source.id}/analyses/{e.id}/duplicate" if item.kind == "analysis" else None,
        })
        own_index += not inherited
    points = await _add_deposition_rates(db, current_user, timeline)
    has_membranes = any(i.kind == "process" and i.technique == MEMBRANES_TYPE_NAME for i in shown)
    layers = (layer_stack.diagram(layer_stack.stack(sample, shown, points, membrane_sources))
              if sample.sample_type == "thin_film" or has_membranes else None)

    owner = is_owner(current_user, sample)
    pending = []
    for kind, path, entries in (("step", "steps", sample.process_steps), ("analysis", "analyses", sample.analyses)):
        for e in entries:
            if e.status != "pending":
                continue
            decide = can_decide(current_user, sample)
            if viewable or decide or is_proposer(current_user, e):
                type_name = (e.step_type if kind == "step" else e.analysis_type).name
                pending.append(dict(kind=kind, path=path, entry=e, type_name=type_name, mine=is_proposer(current_user, e),
                                    can_decide=decide, proposer=await db.get(User, e.proposed_by_id or 0)))
    my_requests = (await db.execute(select(AccessRequest).where(
        AccessRequest.sample_id == sample_id, AccessRequest.user_id == current_user.id,
        AccessRequest.status == "pending"))).scalars().all()
    spec_files = (await _attachments_for(db, "sample", [sample_id]))[sample_id] if viewable else []
    return {
        "spec_files": spec_files,
        "code_prompt": await _code_prompt(db, request, sample) if can_edit(current_user, sample) else None,
        "request": request,
        "sample": sample,
        "timeline": timeline,
        "layers": layers,
        "has_inherited": own_count < len(items),
        "performed_any": any(is_performer(current_user, i.entry) for i in items),
        "parent": fam["parent"],
        "root": list(fam["family"].samples.values())[-1],   # the first ancestor (itself if not a piece)
        "cut": fam["cut"],
        "siblings": fam["siblings"],
        "current_user": current_user,
        "can_view": viewable,
        "can_edit": can_edit(current_user, sample),
        "sample_conditions": SAMPLE_CONDITIONS, "today": date.today(),
        "is_owner": owner,
        "can_propose": can_propose(current_user, sample),
        "pending": pending,
        "my_requests": my_requests,
        "visibilities": VISIBILITY,
        "share_candidates": await _share_candidates(db, sample) if owner else [],
        "owner_user": (await db.get(User, sample.owner_id)) if sample.owner_id else None,
        **await _studies(db, current_user, sample, viewable),
        "manifesto": await manifestos.of_sample(db, sample.id),   # where it is kept
        "places": await manifestos.places(db) if can_edit(current_user, sample) else [],
        "bookings": await bookings_of_sample(db, sample.id) if viewable else [], "now": datetime.now(),
        # A piece of a bulk set: where its membranes went, and whether this user may put it back in the box
        "membranes_given": await membranes.given(db, sample.id) if sample.sample_type == "bulk" else [],
        "can_put_back": bool(sample.bulk_set and not sample.in_box and bulk_sets.can_use(current_user, sample.bulk_set)
                             and (owner or in_owner_team(current_user, sample))),
        "piece_used": (bulk_sets.linked(sample) or await bulk_sets.used(db, sample)) if sample.bulk_set and not sample.in_box else None,
    }


async def _studies(db: AsyncSession, user, sample: Sample, viewable: bool) -> dict:
    """The studies the sample is in that `user` can see, and the ones of
    theirs it could be added to (only if they can see the sample)."""
    studies = await studies_of_sample(db, sample.id)
    taken = {s.id for s in studies}
    return {
        "studies": [s for s in studies if can_view_study(user, s)],
        "study_choices": [s for s in await owned_studies(db, user) if s.id not in taken] if viewable else [],
    }


async def _add_deposition_rates(db: AsyncSession, user, timeline: list[dict]) -> dict:
    """For each deposition on the timeline: its thickness measurements (on
    this sample and its pieces) and their average (backend/deposition_rate.py).
    Returns the rate points (step id → RatePoint; empty without depositions)."""
    shown = [e for e in timeline if e["kind"] == "process" and e["type_name"] == DEPOSITION_TYPE_NAME and e["visible"]]
    if not shown:
        return {}
    points = rate_points(user, await load_samples_full(db))
    for e in shown:
        point = points.get(e["id"])
        if point is not None:
            e["rate"] = {"measured": list(point.found), "average": average(point.found), "typed": point.typed,
                         "n": sum(m.rate is not None for m in point.found)}
    return points


async def _run_samples(db: AsyncSession, entries, sample_id: int) -> dict[str, list[Sample]]:
    """For entries recorded on several samples at once: run id → the other samples."""
    run_ids = {e.run_id for e in entries}
    runs: dict[str, list[Sample]] = {}
    if run_ids:
        for model in (ProcessStep, Analysis):
            rows = await db.execute(select(model.run_id, Sample).join(Sample, Sample.id == model.sample_id)
                                    .where(model.run_id.in_(run_ids), Sample.id != sample_id).order_by(Sample.code))
            for run_id, s in rows.all():
                runs.setdefault(run_id, []).append(s)
    return runs


async def _share_candidates(db: AsyncSession, sample: Sample) -> list[User]:
    """Users who could be given access: not the owner, not admins, not already shared."""
    taken = {sh.user_id for sh in sample.shares} | {sample.owner_id}
    users = (await db.execute(select(User).where(User.is_admin.is_(False)).order_by(User.username))).scalars()
    return [u for u in users if u.id not in taken]


@router.get("/{sample_id}/edit", response_class=HTMLResponse)
async def edit_sample_form(
    request: Request,
    sample_id: int,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    sample = await load_sample(db, sample_id, current_user, "edit")
    return templates.TemplateResponse(
        "samples/form.html", await _form_context(db, request, current_user, sample, editing=True))


@router.post("/{sample_id}/edit")
async def update_sample(
    request: Request,
    sample_id: int,
    sample_type: str = Form("thin_film"),
    label: str = Form(""),
    substrate_id: str = Form(""),
    project_id: str = Form(""),
    substrate_dimensions: str = Form(""),
    film_material: str = Form(""),
    external_id: str = Form(""),
    supplier: str = Form(""),
    description: str = Form(""),
    tags: str = Form(""),
    owner_id: str = Form(None),
    visibility: str = Form(None),
    files: list[UploadFile | str] = File([]),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    sample = await load_sample(db, sample_id, current_user, "edit")
    # A member of the team that owns it can hand it to someone, as an owner can
    was_owner = sample.owner_id == current_user.id or in_owner_team(current_user, sample)
    coded_by = _coded_by(sample)
    files = chosen_files(files)
    error = await set_fields(db, sample, _form_fields(sample_type, label, substrate_id, project_id, substrate_dimensions,
                                                      film_material, external_id, supplier, description, tags),
                             current_user.id, _tr(request))
    if error:
        response = templates.TemplateResponse(  # renders now, before the rollback expires `sample`
            "samples/form.html", await _form_context(db, request, current_user, sample, True, error),
            status_code=400)
        await db.rollback()  # don't keep the invalid changes in this session
        return response
    # Admins reassign ownership directly; owners can give the sample to
    # someone else, who has to confirm. The sample ID keeps the original initials.
    new_owner = None
    team_admin = not current_user.is_admin and is_coordinator_of(current_user, sample)
    if owner_id and owner_id.isdigit() and int(owner_id) != sample.owner_id and (
            current_user.is_admin or was_owner or team_admin):
        candidate = await db.get(User, int(owner_id))
        # A coordinator can only hand samples to people in their own team
        if candidate and (not team_admin or was_owner or coordinates_user(current_user, candidate)):
            new_owner = candidate
    elif owner_id == "" and current_user.is_admin:
        sample.owner_id = sample.requested_by_id = None
    if visibility in VISIBILITY and visibility != sample.visibility and is_owner(current_user, sample):
        log_activity(db, current_user, "sample_visibility", sample.title, sample.owner_id,
                     f"{sample.visibility} → {visibility}")
        sample.visibility = visibility
    previous_owner = sample.researcher or "—"
    pending = new_owner is not None and _hand_over(
        sample, new_owner.id, current_user.id, current_user.is_admin or (team_admin and not was_owner))
    if new_owner is not None and (current_user.is_admin or team_admin):
        log_activity(db, current_user, "sample_owner", sample.title, new_owner,
                     f"{previous_owner} → {new_owner.display_name}")
    for f in files:
        await save_upload(f, "sample", sample.id, db, uploaded_by=current_user.username)
    await db.commit()
    if pending:
        request.session["flash"] = t(
            request, "Given to {name}. They'll be asked to confirm it; you keep edit access.",
            name=new_owner.display_name)
        await _ask_to_confirm(request, current_user.display_name, new_owner.display_name, new_owner.email, [sample])
    if _coded_by(sample) != coded_by and sample.code and not sample.cut_step_id:
        request.session["code_prompt"] = sample_id   # the sample page asks what to do with the ID
    return RedirectResponse(f"/samples/{sample_id}", status_code=303)


@router.post("/{sample_id}/recode")
async def recode_sample(
    request: Request,
    sample_id: int,
    prefix: str = Form(""),
    code: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    """Admins: give the sample a new ID, either the next free number under a
    researcher's initials / a project's code, or one typed in. Its pieces and
    uploads folders follow. The old ID becomes free."""
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Only admins can change a sample's ID.")
    sample = await load_sample(db, sample_id, current_user, "owner")
    back = RedirectResponse(f"/samples/{sample_id}/edit", status_code=303)
    old = sample.code
    new_code = code.strip().upper()
    if not new_code:
        kind, _, ident = prefix.partition(":")
        source = (await db.get(User if kind == "user" else Project, int(ident))
                  if ident.isdigit() and kind in ("user", "project") else None)
        initials = (source.initials if kind == "user" else source.code) if source else None
        year = int(old.split("-")[1]) if old and old.count("-") >= 2 and old.split("-")[1].isdigit() else None
        if not initials:
            request.session["flash_error"] = t(request, "Choose whose initials or which project's code to use, or type an ID.")
            return back
        new_code = await next_code(db, initials, year)
    try:
        change = await recode.change(db, sample, new_code)
    except recode.RecodeError as e:
        await db.rollback()
        request.session["flash_error"] = t(request, str(e))
        return back
    log_activity(db, current_user, "sample_id", new_code, sample.owner_id, f"{old} → {new_code}")
    await db.commit()
    log.info("%s changed sample ID %s to %s (%d samples renamed)", current_user.username, old, new_code, len(change.codes))
    request.session["flash"] = t(request, "ID changed from {old} to {new}.", old=old, new=new_code)
    owner = sample.owner
    if owner and owner.id != current_user.id and settings.SMTP_PASSWORD:
        if not owner.email:
            request.session["flash_error"] = t(request, "{name} has no email address, so tell them about the new ID.",
                                               name=owner.display_name)
        else:
            try:
                await send_recoded_email(owner.email, current_user.display_name, sample, old, change.codes)
            except Exception as exc:
                request.session["flash_error"] = t(request, "Couldn't email {name} ({error}); tell them about the new ID.",
                                                   name=owner.display_name, error=exc)
    return RedirectResponse(f"/samples/{sample_id}", status_code=303)


@router.post("/{sample_id}/ask-recode")
async def ask_admin_to_recode(
    request: Request,
    sample_id: int,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    """After a type change that left the ID with the wrong prefix: send the admins
    a suggestion asking them to fix it (only they can change an ID)."""
    sample = await load_sample(db, sample_id, current_user, "edit")
    db.add(Suggestion(
        user_id=current_user.id, kind="problem", page=f"/samples/{sample_id}", author_seen_at=func.now(),
        text=f"The sample {sample.title} is now a {sample.type_label.lower()} sample"
             f"{f' of project {sample.project.name} ({sample.project.code})' if sample.project else ''}, "
             f"but its ID still has the old prefix. Please change its ID."))
    await db.commit()
    request.session["flash"] = t(request, "Sent to the admins. The ID stays {code} until one of them changes it.",
                                 code=sample.title)
    return RedirectResponse(f"/samples/{sample_id}", status_code=303)


@router.post("/{sample_id}/delete")
async def delete_sample(
    request: Request,
    sample_id: int,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    sample = await load_sample(db, sample_id, current_user, "owner")
    pieces = await pieces_of(db, sample_id)
    if pieces:
        request.session["flash_error"] = (
            t(request, "Can't delete: 1 piece was cut from this sample and inherits its history. "
                       "Delete the piece first.") if len(pieces) == 1 else
            t(request, "Can't delete: {n} pieces were cut from this sample and inherit its history. "
                       "Delete the pieces first.", n=len(pieces)))
        return RedirectResponse(f"/samples/{sample_id}", status_code=303)
    await delete_one(db, sample, current_user)
    await db.commit()
    return RedirectResponse("/samples/", status_code=303)


async def delete_one(db: AsyncSession, sample: Sample, current_user, note: str | None = None):
    """Delete a sample that has no pieces (left): logged (with `note`: the API names its key), its files
    and its entries' go to the trash unless another sample's entry shares them, and it leaves its studies."""
    log_activity(db, current_user, "sample_deleted", sample.title, sample.owner_id, note)
    await delete_attachments_of(
        db, sample_ids=[sample.id],
        step_ids=(await db.execute(select(ProcessStep.id).where(ProcessStep.sample_id == sample.id))).scalars().all(),
        analysis_ids=(await db.execute(select(Analysis.id).where(Analysis.sample_id == sample.id))).scalars().all())
    # The database drops it from its studies too (ON DELETE CASCADE); done here as well for SQLite
    await db.execute(sa_delete(StudySample).where(StudySample.sample_id == sample.id))
    await db.execute(sa_delete(BookingSample).where(BookingSample.sample_id == sample.id))   # and its bookings
    # and its manifesto, whose paper then lists a sample that isn't there any more
    await db.execute(sa_update(Manifesto).where(Manifesto.id.in_(
        select(ManifestoSample.manifesto_id).where(ManifestoSample.sample_id == sample.id))).values(outdated=True))
    await db.execute(sa_delete(ManifestoSample).where(ManifestoSample.sample_id == sample.id))
    # Membranes taken from it stay on the samples they went to, no longer naming it (ON DELETE SET NULL)
    await db.execute(sa_update(MembraneSource).where(MembraneSource.source_sample_id == sample.id)
                     .values(source_sample_id=None))
    step_ids = select(ProcessStep.id).where(ProcessStep.sample_id == sample.id)
    await db.execute(sa_delete(MembraneSource).where(MembraneSource.step_id.in_(step_ids)))
    await db.delete(sample)
    await db.flush()


# ── Cutting into pieces ───────────────────────────────────────────────────────


@router.get("/{sample_id}/cut", response_class=HTMLResponse)
async def cut_form(
    request: Request,
    sample_id: int,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    sample = await load_sample(db, sample_id, current_user, "edit")
    codes, ref_code = await piece_codes(db, sample, 50, reference=True)
    return templates.TemplateResponse("samples/cut.html", {
        "request": request,
        "sample": sample,
        "next_codes": codes,
        "ref_code": ref_code,
        "researchers": await _researchers(db),
        "options": await option_lists(db),
        "location_list": LOCATION_LIST,
        "default_location": (await db.execute(select(ProcessStepType.default_location)
                                               .where(ProcessStepType.name == CUT_TYPE_NAME))).scalar(),
        "flash_error": request.session.pop("flash_error", None),
        "current_user": current_user,
    })


@router.post("/{sample_id}/cut")
async def cut_sample(
    request: Request,
    sample_id: int,
    piece_labels: list[str] = Form([]),
    piece_dimensions: list[str] = Form([]),
    piece_owners: list[str] = Form([]),
    keep_reference: str = Form(""),
    reference_owner: str = Form(""),
    reference_label: str = Form(""),
    reference_dimensions: str = Form(""),
    method: str = Form(""),
    location: str = Form(""),
    notes: str = Form(""),
    performed_at: str = Form(""),
    cut_by: str = Form(""),
    photos: list[UploadFile | str] = File([]),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    """Record a Cut step on the sample and create one sample per piece.

    Pieces get the parent's ID plus a suffix and copy its type, substrate,
    materials, tags and shares. Each goes to the researcher chosen for it,
    by default whoever cut the sample ("Cut by", recorded as the Cut step's
    performer). Giving a piece to someone other than the parent's owner goes
    through _hand_over; the parent's owner keeps edit access to it."""
    parent = await load_sample(db, sample_id, current_user, "edit")
    cutter = (await db.get(User, int(cut_by)) if cut_by.isdigit() else None) or current_user
    piece_owners += [""] * (len(piece_labels) - len(piece_owners))
    pieces = [(lbl.strip(), dims.strip(), False, own)
              for lbl, dims, own in zip(piece_labels, piece_dimensions, piece_owners)]
    if keep_reference:
        pieces.append((reference_label.strip(), reference_dimensions.strip(), True, reference_owner))
    if not pieces:
        request.session["flash_error"] = t(request, "Cut into at least one piece.")
        return RedirectResponse(f"/samples/{sample_id}/cut", status_code=303)
    cut, _, to_confirm, users = await cut_into_pieces(db, parent, current_user, cutter, pieces, method, location,
                                                      notes, parse_date(performed_at))
    # Photos of the pieces (ideally labelled) go on the Cut step
    for f in chosen_files(photos):
        await save_upload(f, "step", cut.id, db, uploaded_by=current_user.username, photo=True)
    await db.commit()
    msg = (t(request, "Cut into 1 piece.") if len(pieces) == 1 else
           t(request, "Cut into {n} pieces.", n=len(pieces)))
    if to_confirm:
        names = ", ".join(users[uid].display_name for uid in to_confirm)
        msg += " " + (t(request, "{name} will be asked to confirm theirs.", name=names) if len(to_confirm) == 1 else
                      t(request, "{names} will be asked to confirm theirs.", names=names))
    request.session["flash"] = msg
    for uid, given in to_confirm.items():
        await _ask_to_confirm(request, current_user.display_name, users[uid].display_name, users[uid].email, given)
    return RedirectResponse(f"/samples/{sample_id}", status_code=303)


async def cut_into_pieces(db: AsyncSession, parent: Sample, by: User, cutter: User,
                          pieces: list[tuple[str, str, bool, str]], method: str, location: str, notes: str,
                          performed_at: date | None) -> tuple[ProcessStep, list[Sample], dict[int, list[Sample]], dict]:
    """The Cut step on `parent` and one sample per piece, as the Cut page does. `pieces` are
    (label, dimensions, is the reference piece, owner's user id or ""): codes continue the parent's
    (-A, -B…, -REF); each piece copies its type, substrate, materials, tags, shares and visibility and
    goes to its owner (default: the cutter). Returns (the step, the pieces, those waiting for their
    new owner to confirm by user id, the chosen owners by id). Flushed, not committed."""
    codes, ref_code = await piece_codes(db, parent, sum(not ref for _, _, ref, _ in pieces),
                                        any(ref for _, _, ref, _ in pieces))
    codes = iter(codes)

    cut_type = (await db.execute(
        select(ProcessStepType).where(ProcessStepType.name == CUT_TYPE_NAME))).scalar_one_or_none()
    if cut_type is None:  # renamed or deleted by an admin: recreate it
        cut_type = ProcessStepType(**next(t for t in PROCESS_STEP_TYPES if t["name"] == CUT_TYPE_NAME))
        db.add(cut_type)
        await db.flush()

    params = {"method": method.strip(), "pieces": len(pieces)} if method.strip() else {"pieces": len(pieces)}
    cut = ProcessStep(
        sample_id=parent.id,
        step_type_id=cut_type.id,
        parameters=params,
        notes=notes or None,
        performer_id=cutter.id,
        performed_at=performed_at,
        location=location.strip() or None,
    )
    db.add(cut)
    await db.flush()
    await tl.place_new(db, cut)
    await remember(db, [("cut_method", method.strip()), (LOCATION_LIST, location.strip())], by.id)

    owner_id = parent.owner_id or by.id
    pieces = [(*rest, o if o.isdigit() else str(cutter.id)) for *rest, o in pieces]
    chosen = {int(o) for *_, o in pieces}
    users = {u.id: u for u in (await db.execute(select(User).where(User.id.in_(chosen)))).scalars()} if chosen else {}
    to_confirm: dict[int, list[Sample]] = {}
    made = []
    for label, dims, is_ref, piece_owner in pieces:
        piece = Sample(
            code=ref_code if is_ref else next(codes),
            label=label or None,
            sample_type=parent.sample_type,
            substrate_id=parent.substrate_id,
            external_id=parent.external_id,
            project_id=parent.project_id,
            supplier=parent.supplier,
            film_material=parent.film_material,
            substrate_dimensions=dims or None,
            tags=list(parent.tags) if parent.tags else None,
            owner_id=owner_id,
            cut_step_id=cut.id,
            is_reference=is_ref,
            visibility=parent.visibility,
        )
        piece.shares = [SampleShare(user_id=sh.user_id, can_edit=sh.can_edit) for sh in parent.shares]
        target = users.get(int(piece_owner))
        if target and target.id != owner_id:
            if _hand_over(piece, target.id, by.id, by.is_admin):
                to_confirm.setdefault(target.id, []).append(piece)
            if parent.owner_id:
                _set_share(piece, parent.owner_id, True)
        elif by.id != owner_id and not by.is_admin:
            _set_share(piece, by.id, True)
        db.add(piece)
        made.append(piece)
    await db.flush()
    return cut, made, to_confirm, users


# ── Assigning samples to other researchers ───────────────────────────────────

async def _researchers(db: AsyncSession) -> list[User]:
    """Users a sample can belong to (they need initials for sample IDs)."""
    return (await db.execute(select(User).where(User.initials.is_not(None)).order_by(User.username))).scalars().all()


def _hand_over(sample: Sample, owner_id: int, by_id: int, by_admin: bool) -> bool:
    """Make `owner_id` the sample's owner. Giving it to someone else waits for
    their confirmation, unless an admin does it: meanwhile the giver keeps
    edit access, and gets the sample back if they decline. Returns True if
    it's waiting for confirmation."""
    sample.owner_id, sample.owner_team_id = owner_id, None
    sample.shares = [sh for sh in sample.shares if sh.user_id != owner_id]
    if owner_id == by_id or by_admin:
        sample.requested_by_id = None
        return False
    sample.requested_by_id = by_id
    _set_share(sample, by_id, True)
    return True


async def _ask_to_confirm(request: Request, giver: str, owner_name: str, owner_email: str | None,
                          samples: list[Sample]):
    """Email the new owner asking them to confirm. Call after committing."""
    if not settings.SMTP_PASSWORD:
        return
    if not owner_email:
        request.session["flash_error"] = t(
            request, "{name} has no email address, so tell them to confirm it on the site.", name=owner_name)
        return
    try:
        await send_confirm_samples_email(owner_email, giver, samples)
    except Exception as exc:
        request.session["flash_error"] = t(
            request, "Couldn't email {name} ({error}); tell them to confirm it on the site.",
            name=owner_name, error=exc)


# ── Sharing ───────────────────────────────────────────────────────────────────

def _set_share(sample: Sample, user_id: int, can_edit_: bool):
    share = next((sh for sh in sample.shares if sh.user_id == user_id), None)
    if share:
        share.can_edit = can_edit_
    elif user_id != sample.owner_id:
        sample.shares.append(SampleShare(user_id=user_id, can_edit=can_edit_))


@router.post("/{sample_id}/shares")
async def add_share(
    sample_id: int,
    user_id: int = Form(...),
    access: str = Form("view"),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    sample = await load_sample(db, sample_id, current_user, "owner")
    if not await db.get(User, user_id):
        raise HTTPException(status_code=404, detail="User not found")
    target = await db.get(User, user_id)
    _set_share(sample, user_id, access == "edit")
    log_activity(db, current_user, "share_set", sample.title, sample.owner_id,
                 f"{target.display_name}: {'edit' if access == 'edit' else 'view'}")
    await db.commit()
    return RedirectResponse(f"/samples/{sample_id}#sharing", status_code=303)


@router.post("/{sample_id}/visibility")
async def set_visibility(
    sample_id: int,
    visibility: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    sample = await load_sample(db, sample_id, current_user, "owner")
    if visibility not in VISIBILITY:
        raise HTTPException(status_code=400, detail="Unknown visibility")
    if sample.visibility != visibility:
        log_activity(db, current_user, "sample_visibility", sample.title, sample.owner_id,
                     f"{sample.visibility} → {visibility}")
    sample.visibility = visibility
    await db.commit()
    return RedirectResponse(f"/samples/{sample_id}#sharing", status_code=303)


@router.post("/{sample_id}/condition")
async def set_condition(
    request: Request,
    sample_id: int,
    condition: str = Form(""),
    condition_on: str = Form(""),
    condition_note: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    """Mark the sample missing or destroyed (with since when and why), or as
    there again (condition empty). Anyone who can edit it may; its record stays."""
    sample = await load_sample(db, sample_id, current_user, "edit")
    condition = condition.strip() or None
    if condition is not None and condition not in SAMPLE_CONDITIONS:
        raise HTTPException(status_code=400, detail="Unknown condition")
    old = sample.condition
    sample.condition = condition
    sample.condition_on = (parse_date(condition_on) or date.today()) if condition else None
    sample.condition_note = (condition_note.strip() or None) if condition else None
    if old != condition:
        log_activity(db, current_user, "sample_condition", sample.title, sample.owner_id,
                     f"{old or 'there'} → {condition or 'there'}")
    await db.commit()
    request.session["flash"] = (
        t(request, "{sample} is marked as {condition}.", sample=sample.title,
          condition=t(request, SAMPLE_CONDITIONS[condition]).lower()) if condition
        else t(request, "{sample} is no longer marked as missing or destroyed.", sample=sample.title))
    return RedirectResponse(f"/samples/{sample_id}", status_code=303)


@router.post("/{sample_id}/shares/{share_id}/delete")
async def remove_share(
    sample_id: int,
    share_id: int,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    sample = await load_sample(db, sample_id, current_user, "owner")
    share = next((sh for sh in sample.shares if sh.id == share_id), None)
    if share:
        log_activity(db, current_user, "share_removed", sample.title, sample.owner_id, share.user.display_name)
        sample.shares.remove(share)
        await db.commit()
    return RedirectResponse(f"/samples/{sample_id}#sharing", status_code=303)


@router.post("/share")
async def share_many(
    request: Request,
    sample_ids: list[int] = Form([]),
    user_id: int = Form(...),
    access: str = Form("view"),
    back: str = Form("/samples/"),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    """Share several samples at once (ticked in the search results on the Samples page). Samples the
    current user doesn't own are skipped."""
    target = await db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    samples = (await db.execute(select(Sample).where(Sample.id.in_(sample_ids)))).scalars().all() if sample_ids else []
    shared = [s for s in samples if is_owner(current_user, s)]
    for s in shared:
        _set_share(s, user_id, access == "edit")
        log_activity(db, current_user, "share_set", s.title, s.owner_id,
                     f"{target.display_name}: {'edit' if access == 'edit' else 'view'}")
    await db.commit()
    skipped = len(samples) - len(shared)
    if access == "edit":
        msg = (t(request, "Shared 1 sample with {name} (edit).", name=target.display_name) if len(shared) == 1 else
               t(request, "Shared {n} samples with {name} (edit).", n=len(shared), name=target.display_name))
    else:
        msg = (t(request, "Shared 1 sample with {name} (view).", name=target.display_name) if len(shared) == 1 else
               t(request, "Shared {n} samples with {name} (view).", n=len(shared), name=target.display_name))
    if skipped:
        msg += " " + (t(request, "Skipped 1 you don't own.") if skipped == 1 else
                      t(request, "Skipped {n} you don't own.", n=skipped))
    request.session["flash"] = msg
    # Only redirect within the app
    return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/samples/", status_code=303)


@router.post("/{sample_id}/timeline/move")
async def move_timeline_entry(
    sample_id: int,
    kind: str = Form(...),
    entry_id: int = Form(...),
    direction: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    await load_sample(db, sample_id, current_user, "edit")
    model = ProcessStep if kind == "process" else Analysis
    entry = (await db.execute(
        select(model).where(model.id == entry_id, model.sample_id == sample_id)
    )).scalar_one_or_none()
    if not entry:
        raise HTTPException(status_code=404, detail="Entry not found")
    await tl.move(db, sample_id, entry, direction)
    await db.commit()
    return RedirectResponse(f"/samples/{sample_id}", status_code=303)


@router.post("/{sample_id}/timeline/sort-by-date")
async def sort_timeline_by_date(
    sample_id: int,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_login),
):
    await load_sample(db, sample_id, current_user, "edit")
    await tl.sort_by_date(db, sample_id)
    await db.commit()
    return RedirectResponse(f"/samples/{sample_id}", status_code=303)

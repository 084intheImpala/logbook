"""Searching samples (on the Samples page): filter, group the results, export them as CSV."""
from datetime import date
from urllib.parse import urlencode
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models import (Analysis, AnalysisType, ProcessStep, ProcessStepType, StudySample, User,
                            SAMPLE_TYPES)
from backend.auth import SAMPLE_LISTS, require_login, can_view, in_list, is_owner, is_performer, samples_worked_on
from backend.export import samples_csv
from backend.lineage import Family, load_samples_full
from backend.params import describe, flatten, format_value, scalar_fields, table_columns
from backend.i18n import t
from backend import rate_plot
from backend.studies import visible_studies
from backend.deposition_rate import DEPOSITION_TYPE_NAME, RATE_KEY, rate_points

router = APIRouter(tags=["search"])
from backend.templating import templates

# Labels are English msgids; the templates translate them with _().
GROUP_BY = {
    "": "No grouping",
    "investigator": "Researcher",
    "year": "Year",
    "sample_type": "Sample type",
    "project": "Project",
    "film_material": "Film material",
    "substrate_material": "Substrate",
    "technique": "Technique",
    "tag": "Tag",
}
NONE_LABEL = "(none)"


def _techniques(family: Family, sample) -> list[str]:
    """Techniques on the sample's timeline, including those inherited by a piece."""
    return list(dict.fromkeys(i.technique for i in family.timeline(sample)))


def _group_keys(family: Family, sample, group_by: str) -> list[str]:
    """A sample can fall in several groups (e.g. one per technique or tag)."""
    if group_by == "investigator":
        keys = [sample.researcher]
    elif group_by == "year":
        keys = [str(sample.created_at.year)]
    elif group_by == "sample_type":
        keys = [sample.type_label]
    elif group_by == "project":
        keys = [f"{sample.project.name} ({sample.project.institution})" if sample.project and sample.project.institution
                else sample.project.name if sample.project else None]
    elif group_by == "technique":
        keys = _techniques(family, sample)
    elif group_by == "tag":
        keys = sample.tags or []
    else:
        keys = [getattr(sample, group_by)]
    return [k for k in keys if k] or [NONE_LABEL]


def _matches(family: Family, sample, user, q: str, investigator: str, sample_type: str,
             material: str, technique: str, tag: str) -> bool:
    eq = lambda a, b: (a or "").strip().lower() == b.strip().lower()
    if investigator and not eq(sample.researcher, investigator):
        return False
    if sample_type and sample.sample_type != sample_type:
        return False
    if material and not (eq(sample.film_material, material) or eq(sample.substrate_material, material)):
        return False
    if technique and not any(eq(t, technique) for t in _techniques(family, sample)):
        return False
    if tag and not any(eq(t, tag) for t in sample.tags or []):
        return False
    if q:
        # Don't reveal hidden details through matches. Viewing a piece includes
        # what it inherits, so its inherited entries count as viewable too.
        viewable = can_view(user, sample)
        haystack = [sample.code, *(sample.previous_codes or []), sample.label, sample.external_id, sample.supplier, sample.film_material,
                    sample.substrate_material, sample.substrate.name if sample.substrate else None,
                    sample.researcher, sample.type_label, *(sample.tags or []),
                    *((sample.project.name, sample.project.code, sample.project.institution) if sample.project else ())]
        if viewable:
            haystack.append(sample.description)
        for item in family.timeline(sample):
            e = item.entry
            haystack.append(item.technique)
            if viewable:
                haystack += [e.notes, e.performer_name, e.location,
                             *(f"{k} {v}" for k, v in flatten(e.parameters).items())]
        text = " ".join(str(h) for h in haystack if h).lower()
        if not all(word in text for word in q.lower().split()):
            return False
    return True


def technique_entries(family: Family, samples, user, technique: str,
                      tr=lambda text: text) -> tuple[list[dict], list[dict], list[dict] | None]:
    """Every entry of `technique` on the given samples' timelines, newest
    first, with its parameters as columns: (columns [{id, label}], rows,
    the technique's schema). An entry inherited by pieces is listed once,
    under the sample it is recorded on; one shared by a run, once per sample.
    Entries the user can't see are left out. `tr` translates labels."""
    seen, rows, columns, schema = set(), [], {}, None
    wanted = technique.strip().lower()
    for sample in samples:
        for item in family.timeline(sample):
            e, source = item.entry, item.source
            if item.technique.lower() != wanted or (item.kind, e.id) in seen:
                continue
            seen.add((item.kind, e.id))
            if not (can_view(user, source) or is_performer(user, e)):
                continue
            entry_type = e.step_type if item.kind == "process" else e.analysis_type
            schema = entry_type.parameter_schema
            values = {}
            for row in describe(e.parameters, schema):
                if "rows" in row:   # a mode, e.g. XRD's rocking curve
                    prefix = f"{tr(row['group'])}: {row['label']}" if row["group"] else row["label"]
                    for sub in row["rows"]:
                        values[f"{row['key']}/{sub['key']}"] = (f"{prefix} / {tr(sub['label'])}", sub["value"])
                else:
                    values[row["key"]] = (tr(row["label"]), row["value"])
            for key, (label, _) in values.items():
                columns.setdefault(key, label)
            rows.append({"sample": source, "entry": e, "kind": item.kind,
                         "values": {key: value for key, (_, value) in values.items()}})
    rows.sort(key=lambda r: (r["entry"].performed_at is not None, r["entry"].performed_at or date.min,
                             r["entry"].id), reverse=True)
    return [{"id": key, "label": label} for key, label in columns.items()], rows, schema


# ── Filtering a technique's entries by their parameters ──────────────────────
# Query parameters: pf.<key> (a dropdown value, or text the value contains),
# min.<key> / max.<key> (a range, for numbers).

FILTERABLE = ("choice", "number", "text", "duration")


def filter_fields(schema: list[dict] | None) -> list[dict]:
    """The fields a technique's entries can be filtered by: the method
    (variant) choices and the single-value fields, long texts left out."""
    fields = [{"key": f["key"], "label": f.get("label") or f["key"], "type": "choice"}
              for f in schema or [] if f.get("type") == "variant"]
    singles = scalar_fields(schema) + table_columns(schema)   # a table's column matches if any row does
    return fields + [f for f in singles if f.get("type", "text") in FILTERABLE]


def _number(raw) -> float | None:
    try:
        return float(str(raw or "").strip().replace(",", "."))
    except ValueError:
        return None


def read_param_filters(query, fields: list[dict]) -> dict:
    """key → ("range", min, max) | ("eq", value) | ("has", text), for the filters filled in."""
    found = {}
    for f in fields:
        key = f["key"]
        if f.get("type") == "number":
            raw_low = (query.get(f"min.{key}") or "").strip()
            low, high = _number(raw_low), _number(query.get(f"max.{key}"))
            if raw_low and low is None:   # not a number, e.g. a gas flow of 20/5: that value exactly
                found[key] = ("eq", raw_low)
            elif low is not None or high is not None:
                found[key] = ("range", low, high)
        elif (value := (query.get(f"pf.{key}") or "").strip()):
            found[key] = ("eq" if f.get("type") == "choice" else "has", value)
    return found


def entry_matches(params: dict | None, filters: dict) -> bool:
    params = params or {}
    for key, (op, *args) in filters.items():
        value = params.get(key)
        text = format_value(value) if isinstance(value, list) else str(value if value is not None else "")
        if op == "range":
            low, high = args
            # several values (an implantation at 100 + 150 keV): any of them in the range
            if not any(isinstance(v, (int, float)) and not isinstance(v, bool)
                       and (low is None or v >= low) and (high is None or v <= high)
                       for v in (value if isinstance(value, list) else [value])):
                return False
        elif op == "eq":
            cells = value if isinstance(value, list) else [value]   # several rows: any of them
            if text.strip().lower() != args[0].lower() and not any(
                    str(c if c is not None else "").strip().lower() == args[0].lower() for c in cells):
                return False
        elif args[0].lower() not in text.lower():
            return False
    return True


def technique_view(request: Request, family: Family, results, user, technique: str):
    """The entries table for the technique filtered by, with its parameter
    filters applied: (the samples left, the view for the template). With
    parameter filters, only samples with a matching entry are left."""
    columns, rows, schema = technique_entries(family, results, user, technique, lambda text: t(request, text))
    fields = filter_fields(schema)
    filters = read_param_filters(request.query_params, fields)
    for r in rows:
        r["params"] = r["entry"].parameters or {}
    points = {}
    if technique.strip().lower() == DEPOSITION_TYPE_NAME.lower():
        # The rate shown and filtered by is the typed one, else the measured one (average): a
        # measurement doesn't override a typed rate, it's noted next to it. The plot shows the
        # measured one when there is one (what later depositions go by, deposition_rate.last_rate).
        points = rate_points(user, list(family.samples.values()), family)
        if not any(c["id"] == RATE_KEY for c in columns):
            columns.append({"id": RATE_KEY, "label": t(request, "Deposition rate")})
        for r in rows:
            point = points.get(r["entry"].id) if r["kind"] == "process" else None
            if point and point.recorded is not None:
                r["params"] = r["params"] | {RATE_KEY: point.recorded}
                how = t(request, "average of {n}", n=point.n) if point.n > 1 else t(request, "measured")
                if point.typed is None:
                    note = how
                elif point.measured is None or point.measured == point.typed:
                    note = t(request, "typed")
                else:
                    note = t(request, "typed; measured {rate} nm/min", rate=f"{point.measured:g}")
                    if point.n > 1:
                        note = t(request, "typed; measured {rate} nm/min, average of {n}",
                                 rate=f"{point.measured:g}", n=point.n)
                r["values"][RATE_KEY] = f"{point.recorded:g} nm/min ({note})"
    choices = {f["key"]: sorted({str(r["entry"].parameters[f["key"]]) for r in rows
                                 if (r["entry"].parameters or {}).get(f["key"]) not in (None, "")}, key=str.lower)
               for f in fields if f.get("type") == "choice"}
    # Only offer filters for parameters some entry has (and those in use), so
    # the form stays short enough to see the plot and the table below it
    used = {k for r in rows for k, v in r["params"].items() if v not in (None, "")} | set(filters)
    fields = [f for f in fields if f["key"] in used]
    if filters:
        rows = [r for r in rows if entry_matches(r["params"], filters)]
        matched = {(r["kind"], r["entry"].id) for r in rows}
        results = [s for s in results if any((i.kind, i.entry.id) in matched for i in family.timeline(s))]
    view = {
        "columns": columns,
        "rows": rows,
        "fields": [{"key": f["key"], "label": t(request, f.get("label") or f["key"]), "type": f.get("type", "text"),
                    "unit": f.get("unit", ""), "choices": choices.get(f["key"], [])} for f in fields],
        "active": len(filters),
        "plot": rate_plot.build([points[r["entry"].id] for r in rows if r["entry"].id in points and r["kind"] == "process"],
                                rate_plot.ranks(points.values())) if points else None,
        "query": request.query_params,
    }
    return results, view


def _int(raw) -> int | None:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


async def _search(db: AsyncSession, user, q, investigator, sample_type, material, technique, tag, study="",
                  show="all"):
    """The samples found, the filters' options (from all samples) and their Family. `show`: only those on
    that list of the Samples page (`auth.in_list`: mine, shared or all)."""
    samples = await load_samples_full(db)
    family = Family(samples)
    worked_on = await samples_worked_on(db, user) if show == "shared" else set()
    results = [s for s in samples if in_list(user, s, show, worked_on)
               and _matches(family, s, user, q, investigator, sample_type, material, technique, tag)]
    studies = await visible_studies(db, user)
    by_study = {st.id: st for st in studies}
    # Sample id → the studies it is in that the user can see (the Study column), by title
    studies_of: dict[int, list] = {}
    for study_id_, sample_id in (await db.execute(
            select(StudySample.study_id, StudySample.sample_id).where(StudySample.study_id.in_(by_study)))).all():
        studies_of.setdefault(sample_id, []).append(by_study[study_id_])
    for listed in studies_of.values():
        listed.sort(key=lambda st: st.title.lower())
    if study:
        # Only a study the user can see; its samples themselves (not pieces cut from them)
        study_id = _int(study)
        results = [s for s in results if any(st.id == study_id for st in studies_of.get(s.id, []))]
    options = {
        "studies_of": studies_of,
        "studies": studies,
        "investigators": sorted({s.researcher for s in samples if s.researcher}, key=str.lower),
        "materials": sorted({m for s in samples for m in (s.film_material, s.substrate_material) if m}, key=str.lower),
        "techniques": sorted({t for s in samples for t in _techniques(family, s)}, key=str.lower),
        "tags": sorted({t for s in samples for t in s.tags or []}, key=str.lower),
    }
    return results, options, family


async def light_options(db: AsyncSession, user, samples) -> dict:
    """The filters' choices for the Samples page before anything is searched: as `_search`'s, without
    loading every timeline (techniques are the types of the entries recorded)."""
    techniques = set()
    for type_, entry, fk in ((ProcessStepType, ProcessStep, ProcessStep.step_type_id),
                             (AnalysisType, Analysis, Analysis.analysis_type_id)):
        techniques |= set((await db.execute(
            select(type_.name).join(entry, fk == type_.id)
            .where(entry.status == "approved", entry.planned.is_(False)).distinct())).scalars())
    return {
        "studies": await visible_studies(db, user),
        "investigators": sorted({s.researcher for s in samples if s.researcher}, key=str.lower),
        "materials": sorted({m for s in samples for m in (s.film_material, s.substrate_material) if m}, key=str.lower),
        "techniques": sorted(techniques, key=str.lower),
        "tags": sorted({t for s in samples for t in s.tags or []}, key=str.lower),
    }


def _ancestor_ids(family, sample) -> list[int]:
    """The ids of the samples `sample` was cut from: its parent, the parent's parent…"""
    ids, seen = [], {sample.id}
    parent = family.parent_and_cut(sample)[0]
    while parent is not None and parent.id not in seen:
        ids.append(parent.id)
        seen.add(parent.id)
        parent = family.parent_and_cut(parent)[0]
    return ids

FILTERS = ("q", "investigator", "sample_type", "material", "technique", "tag", "study")


def has_filters(query) -> bool:
    """Anything searched for on the Samples page (then it lists results instead of the tree)."""
    return any((query.get(k) or "").strip() for k in FILTERS) \
        or any(k.startswith(("pf.", "min.", "max.")) and (v or "").strip() for k, v in query.multi_items())


async def search_context(request: Request, db: AsyncSession, user: User, show: str) -> dict:
    """The search part of the Samples page (`/samples/?q=…`): the samples found with the filters in the
    query, grouped, the technique's entries, the ticked ones kept (`sel`); only those on the list `show`."""
    query = request.query_params
    filters = {k: query.get(k, "") for k in FILTERS}
    group_by = query.get("group_by", "")
    results, options, family = await _search(db, user, *(filters[k] for k in FILTERS), show=show)
    entry_view = None
    if filters["technique"]:
        results, entry_view = technique_view(request, family, results, user, filters["technique"])
    if group_by not in GROUP_BY:
        group_by = ""

    groups: dict[str, list] = {}
    if group_by:
        for s in results:
            for key in _group_keys(family, s, group_by):
                groups.setdefault(key, []).append(s)
        # Alphabetical, with the "(none)" bucket last
        groups = dict(sorted(groups.items(), key=lambda kv: (kv[0] == NONE_LABEL, kv[0].lower())))
    else:
        groups = {"": results}

    # Samples ticked on earlier searches stay ticked (the search form sends them back as `sel`)
    by_id = family.samples
    selected_ids = list(dict.fromkeys(i for i in map(_int, query.getlist("sel")) if i is not None))
    return {
        "filters": filters,
        "group_by": group_by,
        "group_by_options": GROUP_BY,
        "none_label": NONE_LABEL,
        "sample_types": SAMPLE_TYPES,
        "groups": groups,
        # Samples found, and pieces found (counted apart, as on the page's buttons)
        "result_count": sum(1 for s in results if not s.cut_step_id),
        "result_pieces": sum(1 for s in results if s.cut_step_id),
        "selected_ids": selected_ids,
        # Ticked but not among these results: listed above them, still ticked
        "selected_elsewhere": [by_id[i] for i in selected_ids if i in by_id and i not in {s.id for s in results}],
        "options": options,
        "techniques_of": lambda s: _techniques(family, s),
        "studies_of": lambda s: options["studies_of"].get(s.id, []),
        "parent_of": lambda s: family.parent_and_cut(s)[0],
        "ancestor_ids": lambda s: _ancestor_ids(family, s),
        "is_owner": lambda s: is_owner(user, s),
        "any_owned": any(is_owner(user, s) for s in results),
        "share_users": (await db.execute(
            select(User).where(User.is_admin.is_(False), User.id != user.id).order_by(User.username)
        )).scalars().all(),
        # Filtering by a technique also lists its entries with their parameters
        "entry_view": entry_view,
        "current_url": str(request.url.path) + (f"?{request.url.query}" if request.url.query else ""),
        # Everything filtered by, parameter filters and the list (mine / shared / all) included
        "export_url": "/search/export.csv?" + urlencode([(k, v) for k, v in query.multi_items()
                                                         if v and k not in ("group_by", "sel", "show")]
                                                        + [("show", show)]),
    }


@router.get("/search")
async def search_page(request: Request, current_user: User = Depends(require_login)):
    """Search is on the Samples page now; old links (and bookmarks) land there, on all samples."""
    params = list(request.query_params.multi_items())
    if not any(k == "show" for k, _ in params):
        params.append(("show", "all"))
    return RedirectResponse("/samples/?" + urlencode(params), status_code=303)


@router.get("/search/export.csv")
async def search_export(
    request: Request,
    q: str = "",
    investigator: str = "",
    sample_type: str = "",
    material: str = "",
    technique: str = "",
    tag: str = "",
    study: str = "",
    show: str = "all",
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_login),
):
    return await search_csv(request, db, current_user, q, investigator, sample_type, material, technique, tag, study,
                            show)


async def search_csv(request: Request, db: AsyncSession, user: User, q="", investigator="", sample_type="",
                     material="", technique="", tag="", study="", show="all"):
    """The samples found, as CSV (also the API's /export/search.csv). Parameter filters are read
    from the request's query, as on the page."""
    results, _, family = await _search(db, user, q, investigator, sample_type, material, technique, tag, study,
                                       show=show if show in SAMPLE_LISTS else "all")
    if technique:   # parameter filters leave only samples with a matching entry
        results, _ = technique_view(request, family, results, user, technique)
    return await samples_csv(db, results, family, f"logbook_search_{date.today():%Y%m%d}.csv",
                             show_details=lambda s: can_view(user, s))

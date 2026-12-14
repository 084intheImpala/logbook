"""Renaming a value of a shared dropdown list (`ChoiceOption`, see choices.py) everywhere it is used.

A value lives in its list and, as plain text, wherever it was picked:
- entry parameters (`ProcessStep.parameters`, `Analysis.parameters`): choice fields of that list, at the top or
  inside a variant's / check's fields, and the keys of a "modes" field (each mode's own sub-fields too);
- schema defaults of the step and analysis types (`default` on a field);
- the "location" list: entries' `location`, types' `default_location`, and equipment filed under that place
  (`ChoiceOption.location`);
- the "film_material" list: `Sample.film_material`.

Renaming to a value already in the list (ignoring case) merges the two: the old one goes and every use takes the
other's spelling. A change of case only (SentiFet → SentiFET) keeps the same option.
"""
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.choices import FILM_LIST, LOCATION_LIST
from backend.models import Analysis, AnalysisType, ChoiceOption, ProcessStep, ProcessStepType, Sample
from backend.params import option_list, with_equipment

VALUE_LENGTH = ChoiceOption.__table__.c.value.type.length


def _same(a, b: str) -> bool:
    return isinstance(a, str) and a.strip().lower() == b.strip().lower()


def _side(f: dict) -> list[list[dict]]:
    """Fields stored next to `f` in the same dict: a variant's options' fields, a check's fields."""
    if f.get("type") == "variant":
        return [o.get("fields") or [] for o in f.get("options", [])]
    if f.get("type") in ("check", "table"):
        return [f.get("fields") or []]
    return []


def _lists_in(schema: list[dict] | None):
    """(list name, field label) for every choice and modes field, at any depth."""
    for f in schema or []:
        if f.get("type") in ("choice", "modes"):
            yield option_list(f), f.get("label") or f["key"]
        if f.get("type") == "modes":
            yield from _lists_in(f.get("fields"))
        for fields in _side(f):
            yield from _lists_in(fields)


def _count(params: dict | None, schema: list[dict] | None, into: Counter) -> None:
    """Add the (list, value) pairs `params` uses to `into`."""
    if not isinstance(params, dict):
        return
    for f in schema or []:
        value = params.get(f["key"])
        if f.get("type") == "choice" and isinstance(value, str):
            into[(option_list(f), value)] += 1
        elif f.get("type") == "choice" and isinstance(value, list):   # a table's column, a value per row
            for cell in value:
                if isinstance(cell, str):
                    into[(option_list(f), cell)] += 1
        elif f.get("type") == "modes" and isinstance(value, dict):
            for mode, sub in value.items():
                into[(option_list(f), mode)] += 1
                _count(sub, f.get("fields"), into)
        for fields in _side(f):
            _count(params, fields, into)


def _rewrite(params, schema: list[dict] | None, list_name: str, old: str, new: str) -> tuple[dict, bool]:
    """A copy of `params` with `old` (any case) put as `new` in the fields of `list_name`, and whether anything
    changed. A copy, so that SQLAlchemy sees the JSON column change (and the sample's backup is rewritten)."""
    if not isinstance(params, dict):
        return params, False
    out, changed = dict(params), False
    for f in schema or []:
        key = f["key"]
        value = out.get(key)
        if f.get("type") == "choice" and option_list(f) == list_name and _same(value, old) and value != new:
            out[key], changed = new, True
        elif f.get("type") == "choice" and option_list(f) == list_name and isinstance(value, list) \
                and any(_same(c, old) and c != new for c in value):
            out[key], changed = [new if _same(c, old) else c for c in value], True
        elif f.get("type") == "modes" and isinstance(value, dict):
            modes = {}
            for mode, sub in value.items():
                sub, sub_changed = _rewrite(sub, f.get("fields"), list_name, old, new)
                changed |= sub_changed
                if option_list(f) == list_name and _same(mode, old):
                    changed |= mode != new
                    mode = new
                # Two modes now the same (merging): keep both's values, the one already called `new` first
                modes[mode] = ({**sub, **modes[mode]} if isinstance(sub, dict) and isinstance(modes[mode], dict)
                               else modes[mode]) if mode in modes else sub
            out[key] = modes
        for fields in _side(f):
            out, side_changed = _rewrite(out, fields, list_name, old, new)
            changed |= side_changed
    return out, changed


def _schema_defaults(schema: list[dict] | None, list_name: str, old: str, new: str) -> tuple[list, bool]:
    """`schema` with a `default` of `old` in `list_name`'s fields set to `new` (a copy), and whether it changed."""
    out, changed = [], False
    for f in schema or []:
        f = dict(f)
        if f.get("type") == "choice" and option_list(f) == list_name and _same(f.get("default"), old) \
                and f["default"] != new:
            f["default"], changed = new, True
        if f.get("type") == "modes":
            f["fields"], sub = _schema_defaults(f.get("fields"), list_name, old, new)
            changed |= sub
        if f.get("type") == "variant":
            options = []
            for o in f.get("options", []):
                o = dict(o)
                o["fields"], sub = _schema_defaults(o.get("fields"), list_name, old, new)
                changed |= sub
                options.append(o)
            f["options"] = options
        if f.get("type") in ("check", "table"):
            f["fields"], sub = _schema_defaults(f.get("fields"), list_name, old, new)
            changed |= sub
        out.append(f)
    return out, changed


async def _types(db: AsyncSession):
    """(kind, type) for every step and analysis type."""
    return ([("step", t) for t in (await db.execute(select(ProcessStepType))).scalars()]
            + [("analysis", t) for t in (await db.execute(select(AnalysisType))).scalars()])


def _schema(entry_type) -> list[dict]:
    """The type's fields as its form shows them (with the Equipment dropdown every technique gets)."""
    return with_equipment(entry_type.parameter_schema or [], entry_type.name)


async def _entries(db: AsyncSession):
    """(entry, its type's schema) for every step and analysis."""
    schemas = {(kind, t.id): _schema(t) for kind, t in await _types(db)}
    for step in (await db.execute(select(ProcessStep))).scalars():
        yield step, schemas.get(("step", step.step_type_id))
    for analysis in (await db.execute(select(Analysis))).scalars():
        yield analysis, schemas.get(("analysis", analysis.analysis_type_id))


@dataclass
class ListInfo:
    name: str
    labels: list[tuple[str, str | None]] = field(default_factory=list)   # (field label, type name or None), English
    values: list[tuple[ChoiceOption, int]] = field(default_factory=list)   # option, times used


async def lists(db: AsyncSession) -> list[ListInfo]:
    """Every list with its values (alphabetically) and how often each is used, by list name."""
    labels: dict[str, list] = {LOCATION_LIST: [("Where", None)], FILM_LIST: [("Film material", None)]}
    for _kind, t in await _types(db):
        for name, label in _lists_in(_schema(t)):
            if (label, t.name) not in labels.setdefault(name, []):
                labels[name].append((label, t.name))
    used: Counter = Counter()
    async for entry, schema in _entries(db):
        _count(entry.parameters, schema, used)
        if entry.location:
            used[(LOCATION_LIST, entry.location)] += 1
    for (material,) in (await db.execute(select(Sample.film_material).where(Sample.film_material.is_not(None)))).all():
        used[(FILM_LIST, material)] += 1
    by_lower = Counter()
    for (name, value), n in used.items():
        by_lower[(name, value.strip().lower())] += n
    out: dict[str, ListInfo] = {}
    for opt in (await db.execute(select(ChoiceOption))).scalars():
        info = out.setdefault(opt.list, ListInfo(opt.list, labels.get(opt.list, [])))
        info.values.append((opt, by_lower[(opt.list, opt.value.strip().lower())]))
    for info in out.values():
        info.values.sort(key=lambda v: v[0].value.lower())
    return sorted(out.values(), key=lambda i: i.name)


@dataclass
class Renamed:
    old: str
    new: str
    merged: bool          # into a value already in the list
    entries: int = 0      # steps and analyses changed
    others: int = 0       # samples' film material, types' defaults, equipment's place


async def rename(db: AsyncSession, list_name: str, old: str, new: str) -> Renamed:
    """Rename `old` to `new` in `list_name` and wherever it is used (see the module's docstring). Raises
    ValueError (an English message with {placeholders}, and its values) if it can't. Doesn't commit."""
    new = (new or "").strip()[:VALUE_LENGTH]
    options = list((await db.execute(select(ChoiceOption).where(ChoiceOption.list == list_name))).scalars())
    option = next((o for o in options if o.value == old), None) or next((o for o in options if _same(o.value, old)), None)
    if option is None:
        raise ValueError("There is no {value} in the list {list}.", {"value": old, "list": list_name})
    if not new:
        raise ValueError("Type the new name.", {})
    if new == option.value:
        raise ValueError("That is already its name.", {})
    other = next((o for o in options if o is not option and _same(o.value, new)), None)
    if other is not None:
        new = other.value                       # merging: take the spelling already there
        other.location = other.location or option.location
        other.applies_to = other.applies_to or option.applies_to
    result = Renamed(old=option.value, new=new, merged=other is not None)
    old = option.value
    async for entry, schema in _entries(db):
        params, changed = _rewrite(entry.parameters, schema, list_name, old, new)
        if list_name == LOCATION_LIST and _same(entry.location, old) and entry.location != new:
            entry.location, changed = new, True
        if changed:
            entry.parameters = params
            result.entries += 1
    for _kind, t in await _types(db):
        schema, changed = _schema_defaults(t.parameter_schema, list_name, old, new)
        if changed:
            t.parameter_schema = schema
            result.others += 1
        if list_name == LOCATION_LIST and _same(t.default_location, old) and t.default_location != new:
            t.default_location = new
            result.others += 1
    if list_name == LOCATION_LIST:
        for opt in (await db.execute(select(ChoiceOption).where(ChoiceOption.location.is_not(None)))).scalars():
            if _same(opt.location, old) and opt.location != new:
                opt.location = new
                result.others += 1
    if list_name == FILM_LIST:
        for sample in (await db.execute(select(Sample).where(Sample.film_material.is_not(None)))).scalars():
            if _same(sample.film_material, old) and sample.film_material != new:
                sample.film_material = new
                result.others += 1
    if other is not None:
        await db.delete(option)
    else:
        option.value = new
    await db.flush()
    return result


async def remove(db: AsyncSession, list_name: str, value: str) -> None:
    """Take an unused value off its list. Raises ValueError (as `rename`) if it isn't there or is used."""
    for info in await lists(db):
        if info.name == list_name:
            for opt, used in info.values:
                if opt.value == value:
                    if used:
                        raise ValueError("{value} is used {count} times: rename it into another value instead.",
                                         {"value": value, "count": used})
                    await db.delete(opt)
                    await db.flush()
                    return
    raise ValueError("There is no {value} in the list {list}.", {"value": value, "list": list_name})

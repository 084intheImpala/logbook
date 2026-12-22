"""The AGENTS-API.md for an AI assistant (Claude Code, Codex or similar) using the JSON API in someone's
name: how to send the key, the rules every route follows, then every route the person could give a
key access to, by topic, with what its key needs, its docstring and its fields (which are needed, their
defaults and, for those with fixed choices, the values they take). Read off the API routers themselves,
so it never falls behind them; only the few routes that read their form by hand have their fields
written here (FORM_FIELDS). Downloaded from /profile/api-keys
(backend/routers/api_keys.py), or with a key from /api/v1/guide (api_mine.py). The import's own guide is backend/import_guide.py.
"""
import re

from fastapi.routing import APIRoute

from backend.api_keys import TOPICS, topics_for
from backend.models import (OPPORTUNITY_AUDIENCES, OPPORTUNITY_FIELDS, OPPORTUNITY_KINDS, OPPORTUNITY_STATUS, POLISHING,
                            SAMPLE_CONDITIONS, SAMPLE_TYPES, SOURCE_KINDS, STUDY_STATUS, SUGGESTION_KINDS, VISIBILITY, User)
from backend.utils import public_url

API = "/api/v1"

# The values a field takes, where they are a fixed list: (the start of the route's path, the field) → keys.
VALUES = {
    ("", "visibility"): VISIBILITY,
    ("", "polishing"): POLISHING,
    ("/samples", "sample_type"): SAMPLE_TYPES,
    ("/export/search.csv", "sample_type"): SAMPLE_TYPES,
    ("/samples/{sample_id}/condition", "condition"): SAMPLE_CONDITIONS,
    ("/studies", "status"): STUDY_STATUS,
    ("/suggestions", "kind"): SUGGESTION_KINDS,
    ("/opportunities", "status"): OPPORTUNITY_STATUS,
    ("/opportunities", "kind"): OPPORTUNITY_KINDS,
    ("/opportunities", "audience"): OPPORTUNITY_AUDIENCES,
    ("/opportunities", "fields"): OPPORTUNITY_FIELDS,
    ("/digest", "audience"): OPPORTUNITY_AUDIENCES,
    ("/digest", "fields"): OPPORTUNITY_FIELDS,
    ("/opportunity-sources", "kind"): SOURCE_KINDS,
}

# Routes that read their form by hand (request.form()), so FastAPI doesn't know its fields: field → True if it
# is needed. tests/test_api_scopes.py checks that none is missing here.
_OPPORTUNITY = ("url", "kind", "organiser", "deadline", "starts_on", "ends_on", "location", "funding", "description",
                "audience", "fields", "tags", "duplicate_ok")
_BULK_SET = ("substrate", "material", "orientation", "thickness_um", "polishing", "size", "supplier", "batch_no", "place",
             "storage_note", "missing_count", "count_known", "received_on", "notes")
FORM_FIELDS = {
    "/opportunities/read": {"ids": True, "read": False},
    "/opportunities": {"title": True} | dict.fromkeys((*_OPPORTUNITY, "publish"), False),
    "/opportunities/{opportunity_id}": dict.fromkeys(("title", *_OPPORTUNITY), False),
    "/opportunities/{opportunity_id}/read": {"read": False},
    "/opportunities/{opportunity_id}/star": {"starred": False},
    "/bulk-sets": {"code": True, "initial_count": True} | dict.fromkeys(_BULK_SET, False),
    "/bulk-sets/{set_id}": dict.fromkeys(("code", "initial_count", *_BULK_SET), False),
    "/opportunity-sources": {"name": True, "url": True, "kind": True, "keywords": False, "active": False},
    "/opportunity-sources/{source_id}/edit": dict.fromkeys(("name", "url", "kind", "keywords", "active"), False),
}


def _routers():
    from backend.routers import api, api_bulk_sets, api_catalogue, api_manifestos, api_entries, api_files, api_mine, api_people, api_samples
    return (api.router, api_entries.router, api_samples.router, api_files.router, api_catalogue.router,
            api_bulk_sets.router, api_manifestos.router, api_mine.router, api_people.router)


def _values(path: str, name: str) -> str:
    """" (one of: …)" for a field with a fixed list of values, else ""."""
    for (start, field), allowed in VALUES.items():
        if field == name and path.startswith(API + start):
            return f"{'any of' if field in ('audience', 'fields') else 'one of'}: {', '.join(allowed)}"
    return ""


def _kind(annotation) -> str:
    """What to send in a field that isn't plain text."""
    text = str(annotation)
    several = "repeat it for several" if "list[" in text else ""
    kind = ("a file" if "UploadFile" in text else "true / false" if "bool" in text
            else "a number" if re.search(r"\bint\b", text) else "")
    return ", ".join(x for x in (kind, several) if x)


def fields(route: APIRoute) -> list[str]:
    """The fields the route takes (form or query string), the needed ones first, as the guide writes them:
    "`title` (needed)", "`status` (default `ongoing`; one of: todo, ongoing, concluded)"."""
    needed, optional = [], []

    def add(name: str, required: bool, *about: str) -> None:
        about = "; ".join(x for x in ("needed" if required else "", *about, _values(route.path, name)) if x)
        (needed if required else optional).append(f"`{name}`" + (f" ({about})" if about else ""))

    by_hand = FORM_FIELDS.get(route.path.removeprefix(API), {}) if "POST" in route.methods else {}
    for name, required in by_hand.items():
        add(name, required)
    for p in (*route.dependant.query_params, *route.dependant.body_params):
        info = p.field_info
        default = None if info.is_required() else info.default
        if isinstance(default, bool):
            default = str(default).lower()
        add(p.alias, info.is_required(), f"default `{default}`" if default not in (None, "", []) else "",
            _kind(info.annotation))
    return needed + optional


def routes() -> list[tuple[str, str, tuple, str, list[str]]]:
    """(method, path, (topic, level, delete), the docstring, its fields) for every API route."""
    out = []
    for router in _routers():
        for r in router.routes:
            if not isinstance(r, APIRoute):
                continue
            found = [d.call.api_scope for d in r.dependant.dependencies if hasattr(d.call, "api_scope")]
            doc = (r.endpoint.__doc__ or "").strip()
            for method in sorted(r.methods - {"HEAD"}):
                out.append((method, r.path, found[0] if found else (None, "read", False), re.sub(r"\s+", " ", doc), fields(r)))
    return out


INTRO = """# Using the Logbook's API

This file is for an AI assistant (Claude Code, Codex or similar) working with the Logbook, a lab logbook
for thin-film samples, through its JSON API, in the name of {name}. Keep it as `AGENTS-API.md`
in the folder you work in. (Preparing files to import has a guide of its own, `AGENTS-IMPORT.md`: `GET /api/v1/import/guide`.)
Assistants open only `AGENTS.md` (Claude Code: `CLAUDE.md`) by themselves, so that file should have the line
"Read AGENTS-API.md before using the Logbook's API"; add it if it's missing. Talk to the person in their own language (often Portuguese); this
file is in English.

**It may be out of date**: the logbook changes. `GET /api/v1/guide` gives this file as it is now; get it at the start
of a piece of work, and save it over this one:
`curl -fsS -H "Authorization: Bearer $LOGBOOK_API_KEY" {base}/api/v1/guide -o AGENTS-API.md.new && mv AGENTS-API.md.new AGENTS-API.md`

## The key

- The person makes a key on their profile, **API keys** ({keys_url}), and gives it to you. Keep it in an
  environment variable, `LOGBOOK_API_KEY`; **never** write it in a file, a script, a commit or a message.
- Send it with every request: `Authorization: Bearer $LOGBOOK_API_KEY`. For example
  `curl -H "Authorization: Bearer $LOGBOOK_API_KEY" {base}/api/v1/me`
- `GET /api/v1/me` says whose key it is and what it may do: `scopes` (topic → read or write; a topic that
  isn't there: nothing) and `can_delete`. Start with it.
- A key never does more than its owner can on the pages: a sample they can't see, they can't read with it,
  and so on. And it does only what its scopes allow: write includes read; deleting needs the delete tick too.

## How the API works

- Base URL: `{base}/api/v1`. Answers are JSON (a few routes give a file or Markdown).
- Send a POST's values as a **form** (`--data-urlencode name=value`, or `-F name=value`), **never as a JSON body**:
  its fields aren't read, so you get 422 "Field required", or an answer as if you had sent nothing. A field
  described as JSON is a form field whose value is JSON text. Files go as multipart (`-F files=@path`). For example, a new study:
  `curl -H "Authorization: Bearer $LOGBOOK_API_KEY" --data-urlencode "title=Annealing of Ga2O3" -d visibility=team {base}/api/v1/studies`
- Under each route are its fields: the needed ones first, then the optional ones, with the default if there is
  one. When changing something, a field you don't send stays as it is, unless the route says otherwise.
  A GET's go in the address (`?q=…`). Dates are YYYY-MM-DD.
- Ids are numbers; people are an id or a username; samples often an id or an ID (code) such as `AS-2026-004`.
- Errors come back with a `detail` saying what's wrong: 400 a value, 401 no working key, 403 not allowed
  (this key, or the person), 404 not found, 409 a clash with what's there (a booking, a link already there,
  a sample with pieces), 422 a needed field that is missing or of the wrong kind (`detail` lists which, in `loc`).
- Everything done through a key goes in the activity log with the key's name.
- **Ask the person before anything that deletes, or changes someone else's things**, and before sending many
  changes at once. Deletes ask for a `confirm` value (the sample's ID, the study's id…) on purpose: don't
  work it out to skip the question.
- To see what many samples went through, ask once: `GET /api/v1/samples?include=analyses,studies` gives each
  sample's analyses (a piece's inherited ones too) and studies, without reading every record.
- To bring in many samples, or change many at once, use the import: check first (`POST /api/v1/import/check`,
  nothing saved), show the person the result, then import with the token. How to write the files:
  `GET /api/v1/import/guide`.

## The routes, by topic
"""


def guide(user: User) -> str:
    base = public_url("").rstrip("/")
    out = [INTRO.format(name=user.display_name, base=base, keys_url=public_url("/profile/api-keys"))]
    found = routes()
    for topic in [None, *topics_for(user)]:
        label, about = TOPICS[topic] if topic else ("Any key", "Who the key is, and files (the topic of what the file "
                                                               "hangs off decides).")
        mine = [r for r in found if r[2][0] == topic]
        if not mine:
            continue
        out += [f"### {label}" + (f" (`{topic}`)" if topic else ""), "", about, ""]
        for method, path, (_, level, delete), doc, takes in mine:
            need = "" if topic is None else f" · {level}" + (" + delete" if delete else "")
            out.append(f"- `{method} {path}`{need}" + (f": {doc}" if doc else ""))
            if takes:
                out.append(f"  - {'In the address' if method == 'GET' else 'Form'}: {', '.join(takes)}")
        out.append("")
    return "\n".join(out)

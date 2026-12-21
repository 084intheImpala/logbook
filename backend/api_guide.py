"""An AGENTS.md for an AI assistant (Claude Code, Codex or similar) using the JSON API in someone's
name: how to send the key, the rules every route follows, then every route the person could give a
key access to, by topic, with what its key needs and the first paragraph of its docstring. Read off
the API routers themselves, so it never falls behind them. Downloaded from /profile/api-keys
(backend/routers/api_keys.py). The import's own guide is backend/import_guide.py.
"""
import re

from fastapi.routing import APIRoute

from backend.api_keys import TOPICS, topics_for
from backend.models import User
from backend.utils import public_url


def _routers():
    from backend.routers import api, api_bulk_sets, api_catalogue, api_manifestos, api_entries, api_files, api_people, api_samples
    return (api.router, api_entries.router, api_samples.router, api_files.router, api_catalogue.router,
            api_bulk_sets.router, api_manifestos.router, api_people.router)


def routes() -> list[tuple[str, str, tuple, str]]:
    """(method, path, (topic, level, delete), the docstring's first paragraph) for every API route."""
    out = []
    for router in _routers():
        for r in router.routes:
            if not isinstance(r, APIRoute):
                continue
            found = [d.call.api_scope for d in r.dependant.dependencies if hasattr(d.call, "api_scope")]
            doc = (r.endpoint.__doc__ or "").strip().split("\n\n")[0]
            for method in sorted(r.methods - {"HEAD"}):
                out.append((method, r.path, found[0] if found else (None, "read", False), re.sub(r"\s+", " ", doc)))
    return out


INTRO = """# Using the Logbook's API

This file is for an AI assistant (Claude Code, Codex or similar) working with the Logbook, a lab logbook
for thin-film samples, through its JSON API, in the name of {name}. Put it in the folder you work in,
named `AGENTS.md` (for Claude Code, `CLAUDE.md`). Talk to the person in their own language (often Portuguese); this
file is in English.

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
- Send values as a form (`-F name=value`, or `--data-urlencode`); files as multipart (`-F files=@path`).
  Ids are numbers; people are an id or a username; samples often an id or an ID (code) such as `AS-2026-004`.
- Errors come back with a `detail` saying what's wrong: 400 a value, 401 no working key, 403 not allowed
  (this key, or the person), 404 not found, 409 a clash with what's there (a booking, a link already there,
  a sample with pieces).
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
        for method, path, (_, level, delete), doc in mine:
            need = "" if topic is None else f" · {level}" + (" + delete" if delete else "")
            out.append(f"- `{method} {path}`{need}" + (f": {doc}" if doc else ""))
        out.append("")
    return "\n".join(out)

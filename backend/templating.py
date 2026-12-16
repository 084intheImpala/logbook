"""The Jinja environment shared by all routers, with _() for translations."""
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context

from backend.i18n import LANGS, get_lang, t
from backend.images import PHOTO_TYPES, is_photo
from backend.markdown import render as render_markdown
from backend.params import table_rows


@pass_context
def _gettext(ctx, text: str, **values) -> str:
    return t(ctx["request"], text, **values)


templates = Jinja2Templates(directory="frontend/templates")
templates.env.globals.update(_=_gettext, get_lang=get_lang, LANGS=LANGS)
templates.env.filters["markdown"] = render_markdown
templates.env.tests["photo"] = is_photo   # {% if att is photo %}
templates.env.globals["PHOTO_TYPES"] = sorted(PHOTO_TYPES)
templates.env.globals["table_rows"] = table_rows   # a table field's rows, for the entry form (params.py)
from backend.models import ACCESS_AREAS   # noqa: E402
templates.env.globals["ACCESS_AREAS"] = ACCESS_AREAS   # the parts of the logbook an account may use (access.py)

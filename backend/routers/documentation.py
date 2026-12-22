"""The Documentation page (/documentation): the user manual and the slides (PDFs in docs/, built from their .tex)
and the guides for AI assistants. Open to everyone logged in (access.ALWAYS); the import's guide only shows to
those with Lab records, as its page. In Docker, docs/ is mounted next to backend/ (docker-compose.yml)."""
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from backend.auth import require_login
from backend.models import User
from backend.templating import templates

router = APIRouter(prefix="/documentation", tags=["documentation"])

DOCS = Path(__file__).resolve().parents[2] / "docs"
# The name in the address → its file under docs/. Nothing else there is served.
FILES = {"manual-pt.pdf": "manual/manual-pt.pdf", "slides-pt.pdf": "slides/slides-pt.pdf"}


def _file(name: str) -> dict | None:
    """The file's address, size and date; None if it isn't here (docs/ not mounted)."""
    path = DOCS / FILES[name]
    if not path.is_file():
        return None
    info = path.stat()
    return {"url": f"/documentation/{name}", "size": info.st_size, "updated": date.fromtimestamp(info.st_mtime)}


@router.get("", response_class=HTMLResponse)
async def documentation(request: Request, current_user: User = Depends(require_login)):
    return templates.TemplateResponse("documentation.html", {
        "request": request, "current_user": current_user,
        "manual": _file("manual-pt.pdf"), "slides": _file("slides-pt.pdf")})


@router.get("/{name}")
async def document(name: str, current_user: User = Depends(require_login)):
    """One of the PDFs, opened in the browser."""
    if name not in FILES or _file(name) is None:
        raise HTTPException(status_code=404, detail="No such document")
    return FileResponse(DOCS / FILES[name], media_type="application/pdf", filename=name, content_disposition_type="inline")

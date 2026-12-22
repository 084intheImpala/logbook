import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi import Depends, FastAPI, Request, Form
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from backend.config import settings
from backend.database import AsyncSessionLocal, get_db
from sqlalchemy.ext.asyncio import AsyncSession
from backend.migrate import migrate
from backend.routers import samples, steps, analyses, files, attach, admin, search, substrates, suggestions, projects, teams, approvals, team, activity, devices, studies, procedures, sample_import, sleeve, calendar, equipment, sample_files, opportunities, api, api_keys, lists, api_entries, api_samples, api_files, api_catalogue, api_people, api_bulk_sets, api_manifestos, api_mine, documentation, bulk_sets, membranes, manifestos
from backend.routers import auth as auth_router
from backend.auth import get_current_user, NoAccessException, RequiresLoginException, RequiresProfileException
from backend.seed import seed_types
from backend.trash import empty_daily
from backend.opportunities import loop as opportunities_loop
from backend.i18n import LANGS
from backend.sample_backup import write_all, write_pending


@asynccontextmanager
async def lifespan(app: FastAPI):
    await migrate()
    async with AsyncSessionLocal() as session:
        await seed_types(session)
    await write_all()
    tasks = [asyncio.create_task(empty_daily()), asyncio.create_task(opportunities_loop())]
    yield
    for task in tasks:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


# No /docs, /redoc or /openapi.json: FastAPI serves them to anyone by default, and they list
# every route. The API is described in the README ("API") instead.
app = FastAPI(title=settings.APP_TITLE, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

app.add_middleware(
    SessionMiddleware,
    secret_key=settings.SECRET_KEY,
    session_cookie="logbook_session",
    max_age=60 * 60 * 24 * 30,  # 30 days
    # The cookie is only sent over HTTPS once BASE_URL is https:// (on a server behind a proxy);
    # plain http (the lab PC) would otherwise lose the login on every page.
    https_only=settings.BASE_URL.startswith("https://"),
)

@app.middleware("http")
async def write_sample_backups(request: Request, call_next):
    response = await call_next(request)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        await write_pending()
    return response


app.mount("/static", StaticFiles(directory="frontend/static"), name="static")

app.include_router(auth_router.router, tags=["auth"])
app.include_router(api.router)   # /api/v1: API keys only, never the session (backend/api_keys.py)
for _api_part in (api_entries, api_samples, api_files, api_catalogue, api_people, api_bulk_sets, api_manifestos, api_mine):   # the rest of /api/v1, by topic
    app.include_router(_api_part.router)
app.include_router(api_keys.router)
app.include_router(api_keys.admin_router)   # before admin, like the others below
app.include_router(documentation.router)
app.include_router(lists.router)
app.include_router(search.router)
app.include_router(substrates.router)
app.include_router(bulk_sets.router)
app.include_router(manifestos.router)
app.include_router(manifestos.sample_router)
app.include_router(membranes.router)
app.include_router(projects.router)
app.include_router(studies.router)
app.include_router(procedures.router)
app.include_router(calendar.router)
app.include_router(opportunities.router)
app.include_router(suggestions.router)
app.include_router(sample_import.router)   # before samples: /samples/{sample_id} would catch /samples/import
app.include_router(sample_import.update_router)
app.include_router(sleeve.router)          # likewise /samples/sleeve
app.include_router(samples.router, prefix="/samples", tags=["samples"])
app.include_router(steps.router, prefix="/samples", tags=["steps"])
app.include_router(analyses.router, prefix="/samples", tags=["analyses"])
app.include_router(devices.router, prefix="/samples", tags=["devices"])
app.include_router(files.router)
app.include_router(sample_files.router)
app.include_router(attach.router)
app.include_router(approvals.router)
app.include_router(team.router)
app.include_router(activity.router)
app.include_router(teams.router)   # before admin: admin's /{kind}/new would catch /admin/teams/new
app.include_router(equipment.router)   # likewise /admin/equipment/new
app.include_router(opportunities.admin_router)   # likewise /admin/opportunities/sources/new
app.include_router(admin.router)


@app.exception_handler(RequiresLoginException)
async def requires_login_handler(request: Request, exc: RequiresLoginException):
    return RedirectResponse(url=f"/login?next={request.url.path}", status_code=302)


@app.exception_handler(RequiresProfileException)
async def requires_profile_handler(request: Request, exc: RequiresProfileException):
    return RedirectResponse(url="/profile", status_code=302)


@app.exception_handler(NoAccessException)
async def no_access_handler(request: Request, exc: NoAccessException):
    """A page in an area (backend/access.py) the user can't use: say so, and offer to ask for it."""
    from backend.access import home
    from backend.templating import templates
    return templates.TemplateResponse("errors/no_access.html", {
        "request": request, "current_user": exc.user, "area": exc.area, "home": home(exc.user),
    }, status_code=403)


@app.get("/")
async def root(request: Request, db: AsyncSession = Depends(get_db)):
    from backend.access import home
    user = await get_current_user(request, db)
    return RedirectResponse(home(user) if user else "/samples/")


@app.post("/lang")
async def set_language(request: Request, lang: str = Form(...), back: str = Form("/")):
    """The PT/EN switch in the sidebar."""
    if lang in LANGS:
        request.session["lang"] = lang
    return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/", status_code=303)

"""The Documentation pages (/documentation, the ? button in the sidebar): a quick start, then one short page per topic,
each with links to the pages it talks about. Everyone sees only what they can use: a topic, a step or a link that
`needs` an area or a role (coordinator, admin) isn't shown to the others, and its page answers 403.

Kept short on purpose: the full manual and slides (docs/) are on GitHub, linked at the end. The texts are English,
translated on the page (backend/translations/documentation.py). The search (?q=) looks in what the person can
see, in the page's language."""
import unicodedata
from typing import NamedTuple

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from backend.auth import require_login
from backend.i18n import t
from backend.models import ACCESS_AREAS, User
from backend.templating import templates

router = APIRouter(prefix="/documentation", tags=["documentation"])

REPO = "https://github.com/084intheImpala/logbook/blob/main/docs"
FULL_MANUAL, SLIDES = f"{REPO}/manual/manual-pt.pdf", f"{REPO}/slides/slides-pt.pdf"


class Link(NamedTuple):
    label: str
    url: str
    needs: str | None = None       # an access area, "coordinator" or "admin"; None: anyone
    download: bool = False


class Point(NamedTuple):
    title: str
    text: str
    links: tuple[Link, ...] = ()
    needs: str | None = None


class Topic(NamedTuple):
    title: str
    about: str
    points: tuple[Point, ...]
    needs: str | None = None


QUICK_START = (
    Point("Fill in your profile", "Your name and your initials: they start the IDs of your samples, so choose them with care.",
          (Link("Your profile", "/profile"),)),
    Point("Create your first sample", "Choose its type and substrate and save. The logbook gives it an ID; write it on the box.",
          (Link("New Sample", "/samples/new"),), "lab"),
    Point("Record what you do", "On the sample's page, add each step (deposition, annealing…) and analysis (XRD, RBS…), with photos and files.",
          (Link("Samples", "/samples/"),), "lab"),
    Point("Book equipment", "Pick a free time in the week. Two bookings can't overlap on the same equipment.",
          (Link("Calendar", "/calendar/"),), "calendar"),
    Point("Look for schools, fellowships and calls", "Star the ones you like, or get the new ones by e-mail once a week.",
          (Link("Opportunities", "/opportunities/"),), "opportunities"),
)

TOPICS = {
    "samples": Topic("Samples", "Create, record, cut and find samples.", (
        Point("Plan ahead", "“Plan a step” on the sample's page adds what is still to be done. Mark it as done afterwards."),
        Point("The same step on several samples", "When you add a step or an analysis, choose the other samples it was done on: it is written on all of them."),
        Point("Cut into pieces", "“Cut into pieces” on the sample's page makes a sample for each piece (-A, -B…), which keeps the history up to the cut."),
        Point("Add files to several entries", "Attach the same photos or files to many steps and analyses at once.", (Link("Add files", "/attach"),)),
        Point("Find a sample", "Search by any word, material, technique or person, and export what you find.",
              (Link("Search samples", "/samples/?show=all"),)),
        Point("Substrates and where things are kept", "The substrate library with its boxes, and the printed manifestos.",
              (Link("Substrates", "/substrates/"), Link("Manifestos", "/manifestos/"))),
    ), "lab"),
    "sharing": Topic("Sharing and permissions", "Who sees your samples, and how to work on someone else's.", (
        Point("Who sees a sample", "Personal: only you and those you share it with. Team: also your team. Public: everyone. Your team's coordinators and the admins always see it."),
        Point("Share it", "On the sample's page, choose a person and whether they may view or edit."),
        Point("Work on someone else's sample", "Ask for access on its page, or propose a step or analysis: the owner approves it."),
        Point("What waits for you", "Entries proposed on your samples, requests for access and samples given to you.",
              (Link("Approvals", "/approvals"),)),
    ), "lab"),
    "studies": Topic("Studies and procedures", "Bring samples together, and write down how you do things.", (
        Point("Studies", "Several samples with notes, references and files, on one page that can be printed.", (Link("Studies", "/studies/"),)),
        Point("Procedures", "How you do a technique, step by step. Then choose it on each step or analysis that followed it.",
              (Link("Procedures", "/procedures/"),)),
    ), "lab"),
    "calendar": Topic("Calendar", "Book time on the equipment.", (
        Point("Book", "Choose the equipment, from when to when, or the whole day.", (Link("New booking", "/calendar/new"),)),
        Point("Change or cancel", "Open the booking in the week. Whoever booked it, the equipment's responsible or an admin can.",
              (Link("Calendar", "/calendar/"),)),
    ), "calendar"),
    "opportunities": Topic("Opportunities", "Schools, fellowships, calls and access to other labs.", (
        Point("Read and star", "The list opens on the new ones. Star those you want to keep, and recommend them to others.",
              (Link("Opportunities", "/opportunities/"),)),
        Point("Add one", "Anyone can add one; it is reviewed before everybody sees it.", (Link("Add an opportunity", "/opportunities/new"),)),
        Point("Weekly e-mail", "Turn it on in your profile and choose the fields you care about.", (Link("Your profile", "/profile"),)),
    ), "opportunities"),
    "assistants": Topic("AI assistants and the API", "Let an assistant such as Claude Code or Codex work with the logbook for you.", (
        Point("Use the logbook for you", "Make a key, download AGENTS-API.md to the folder you work in and tell the assistant to read it.",
              (Link("Make an API key", "/profile/api-keys"), Link("Download AGENTS-API.md", "/profile/api-keys/AGENTS-API.md", None, True))),
        Point("Bring in old records", "Put AGENTS-IMPORT.md in the folder with your records and ask the assistant to prepare the files. You check everything before it is saved.",
              (Link("Download AGENTS-IMPORT.md", "/samples/import/AGENTS-IMPORT.md", None, True), Link("Import", "/samples/import")), "lab"),
        Point("Keep your key safe", "It is like a password: never put it in a file you share. If it leaks, revoke it.", (Link("API keys", "/profile/api-keys"),)),
    )),
    "coordinators": Topic("For coordinators", "Look after your team.", (
        Point("Your team's members", "Add people without a team, create accounts, choose what each may use and reset passwords.",
              (Link("My team", "/team", "coordinator"),)),
        Point("Their samples", "You have the owner's rights on them: view, edit, share, or give them to another member."),
        Point("Someone who has left", "Create an account without an e-mail, with their name and initials, and give them their samples on each sample's Edit page."),
        Point("What waits for your answer", "Entries proposed on your members' samples and requests for access.", (Link("Approvals", "/approvals"),)),
        Point("What was done", "Samples deleted or handed over, shares, accounts and team changes.", (Link("Activity log", "/activity"),)),
    ), "coordinator"),
    "admin": Topic("For admins", "Keep the logbook running.", (
        Point("People and teams", "Create accounts, choose what each may use, appoint coordinators and send messages.", (Link("Users & teams", "/admin/"),)),
        Point("Forms and lists", "The types of step and analysis with their fields, and the values of the dropdown lists: rename one and it changes everywhere.",
              (Link("Step & analysis types", "/admin/types"), Link("Dropdown lists", "/admin/lists"))),
        Point("Equipment", "What can be booked, by whom it is looked after, and whether at weekends.", (Link("Equipment", "/admin/equipment"),)),
        Point("API keys", "Who has keys and what they reach. Revoke them if someone leaves.", (Link("API keys", "/admin/api-keys"),)),
        Point("Suggestions", "Answer them and mark them as solved.", (Link("Inbox", "/admin/suggestions"),)),
        Point("Opportunities", "Where they are looked for, and who reviews them.",
              (Link("Sources", "/admin/opportunities/sources"), Link("Reviewers and mail", "/admin/opportunities/people"))),
        Point("The server", "Installing, updating and backups are in the README on GitHub.",
              (Link("README", "https://github.com/084intheImpala/logbook#readme"),)),
    ), "admin"),
}


def allowed(user: User, needs: str | None) -> bool:
    """Whether what `needs` this is for `user`. Admins read the coordinators' page too (coordinators may ask them)."""
    if needs is None:
        return True
    if needs == "admin":
        return user.is_admin
    if needs == "coordinator":
        return user.is_admin or user.is_coordinator
    assert needs in ACCESS_AREAS, needs
    return user.has_area(needs)


def _points(user: User, points) -> list[Point]:
    """Those for `user`, with the links they can open (My team is only a coordinator's, not every admin's)."""
    def opens(link: Link) -> bool:
        return user.is_coordinator if link.needs == "coordinator" else allowed(user, link.needs)
    return [p._replace(links=tuple(x for x in p.links if opens(x))) for p in points if allowed(user, p.needs)]


def _fold(text: str) -> str:
    """Lower case without accents: "analise" finds "Análise"."""
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c))


def search(request: Request, user: User, q: str) -> list[dict]:
    """The points `user` can see that have every word of `q` (in their title, text, links or topic's title), in the
    page's language: those with all of them in the title first. `url` leads to the point on its page."""
    words = _fold(q).split()
    pages = [("/documentation", "Quick start", QUICK_START)] + [
        (f"/documentation/{key}", x.title, x.points) for key, x in TOPICS.items() if allowed(user, x.needs)]
    found = []
    for url, page, points in pages:
        for n, p in enumerate(_points(user, points), 1):
            title = _fold(t(request, p.title))
            text = " ".join([title, *(_fold(t(request, x)) for x in (p.text, page, *(link.label for link in p.links)))])
            if words and all(w in text for w in words):
                found.append((not all(w in title for w in words), {"point": p, "page": page, "url": f"{url}#p{n}"}))
    return [r for _, r in sorted(found, key=lambda x: x[0])]


def _page(request: Request, user: User, points, topic: str | None = None, q: str = "") -> HTMLResponse:
    return templates.TemplateResponse("documentation.html", {
        "request": request, "current_user": user, "topic": TOPICS[topic] if topic else None, "key": topic,
        "q": q, "results": search(request, user, q) if q else [],
        "points": _points(user, points), "topics": {k: x for k, x in TOPICS.items() if allowed(user, x.needs)},
        "full_manual": FULL_MANUAL, "slides": SLIDES})


@router.get("", response_class=HTMLResponse)
async def quick_start(request: Request, q: str = "", current_user: User = Depends(require_login)):
    return _page(request, current_user, QUICK_START, q=q.strip()[:100])


@router.get("/{topic}", response_class=HTMLResponse)
async def topic_page(request: Request, topic: str, current_user: User = Depends(require_login)):
    if topic not in TOPICS:
        raise HTTPException(status_code=404, detail="No such page")
    if not allowed(current_user, TOPICS[topic].needs):
        raise HTTPException(status_code=403, detail="This page isn't for your account.")
    return _page(request, current_user, TOPICS[topic].points, topic)

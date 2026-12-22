"""The Documentation pages: a quick start and short topics, each account seeing only what it can use."""
import re

import pytest

from backend.i18n import PT
from backend.main import app
from backend.routers.documentation import QUICK_START, TOPICS


@pytest.fixture(scope="module")
def people(world):
    coord, admin = world.user("docs-coord"), world.user("docs-admin", admin=True)
    world.team("docsteam", coordinators=[coord])
    users = {"member": world.user("docs-member"), "coordinator": coord, "admin": admin,
             "calendar": world.user("docs-cal", access="calendar"), "opportunities": world.user("docs-opp", access="opportunities")}
    return {k: world.client(u) for k, u in users.items()}


SEES = {"member": set(TOPICS) - {"coordinators", "admin"}, "coordinator": set(TOPICS) - {"admin"}, "admin": set(TOPICS),
        "calendar": {"calendar", "assistants"}, "opportunities": {"opportunities", "assistants"}}


def _main(page) -> str:
    assert page.status_code == 200, page.text
    return page.text.split("<main", 1)[1]


@pytest.mark.parametrize("who", SEES)
def test_each_account_sees_only_its_topics_and_every_link_opens(people, who):
    c = people[who]
    start = _main(c.get("/documentation"))
    assert set(re.findall(r'href="/documentation/([\w-]+)"', start)) == SEES[who]
    links = set()
    for topic in [None, *TOPICS]:
        page = c.get("/documentation" + (f"/{topic}" if topic else ""))
        if topic and topic not in SEES[who]:
            assert page.status_code == 403   # not just hidden
            continue
        links |= {h for h in re.findall(r'href="([^"]+)"', _main(page)) if h.startswith("/")}
    assert len(links) > 4
    for link in links:
        r = c.get(link)   # not even a redirect: the page itself
        assert r.status_code == 200, (who, link, r.status_code)


def test_the_guides_are_downloaded_straight_from_the_page(people):
    page = _main(people["member"].get("/documentation/assistants"))
    for url, name in (("/profile/api-keys/AGENTS-API.md", "AGENTS-API.md"), ("/samples/import/AGENTS-IMPORT.md", "AGENTS-IMPORT.md")):
        assert f'<a href="{url}" download' in page
        assert f'filename="{name}"' in people["member"].get(url).headers["content-disposition"]
    assert "AGENTS-IMPORT.md" not in _main(people["calendar"].get("/documentation/assistants"))   # needs Lab records


def test_the_button_is_by_the_language_and_dark_mode_ones(people, world):
    items, bottom = people["member"].get("/samples/").text.split("<main", 1)[0].split("<!-- User section -->")
    assert 'href="/documentation"' in bottom and 'href="/documentation"' not in items
    for path in ("/documentation", "/documentation/admin"):
        assert world.client(None).get(path).status_code in (302, 303)
    assert people["admin"].get("/documentation/nothing").status_code == 404


def test_every_text_is_translated():
    points = [*QUICK_START, *(p for x in TOPICS.values() for p in x.points)]
    texts = {t for p in points for t in (p.title, p.text, *(link.label for link in p.links))}
    texts |= {t for x in TOPICS.values() for t in (x.title, x.about)}
    assert [t for t in texts if t not in PT] == []


def test_the_logbooks_own_admin_and_team_pages_refuse_the_others(people):
    """Every page under /admin, and My team and the activity log, asked for by those they aren't for."""
    admin_pages = sorted({r.path for r in app.routes if "GET" in (getattr(r, "methods", None) or ()) and r.path.startswith("/admin")
                          and "{" not in r.path})
    assert len(admin_pages) >= 8
    for path in admin_pages:
        assert people["admin"].get(path).status_code == 200, path
        for who in ("member", "coordinator", "calendar", "opportunities"):
            assert people[who].get(path).status_code == 403, (who, path)
    for path in ("/team", "/activity"):
        assert people["coordinator"].get(path).status_code == 200 and people["member"].get(path).status_code == 403

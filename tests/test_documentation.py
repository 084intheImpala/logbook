"""The Documentation page: the manual and slides (PDFs) and the guides for AI assistants."""
from backend.routers import documentation


def test_the_page_offers_the_manual_the_slides_and_the_guides(world):
    c = world.client(world.user("docs-user"))
    page = c.get("/documentation").text
    side, main = page.split("<main", 1)
    items, bottom = side.split("<!-- User section -->")
    assert 'href="/documentation"' in bottom and 'href="/documentation"' not in items   # a button, not a tab
    for link in ("/documentation/manual-pt.pdf", "/documentation/slides-pt.pdf", "/profile/api-keys/AGENTS-API.md",
                 "/samples/import/AGENTS-IMPORT.md"):
        assert f'href="{link}"' in main
        assert c.get(link).status_code == 200
    r = c.get("/documentation/manual-pt.pdf")
    assert r.content.startswith(b"%PDF") and r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline")


def test_accounts_without_lab_records_can_read_it_but_nobody_logged_out(world):
    c = world.client(world.user("docs-calendar", access="calendar"))
    page = c.get("/documentation")
    assert page.status_code == 200 and "AGENTS-IMPORT.md" not in page.text   # that page isn't theirs
    assert c.get("/documentation/manual-pt.pdf").status_code == 200
    for path in ("/documentation", "/documentation/manual-pt.pdf"):
        assert world.client(None).get(path).status_code in (302, 303)


def test_only_the_listed_files_are_served_and_a_missing_one_isnt_offered(world, monkeypatch, tmp_path):
    c = world.client(world.user("docs-files"))
    for name in ("manual-pt.tex", "..%2F..%2FREADME.md", "manual"):
        assert c.get(f"/documentation/{name}").status_code == 404
    monkeypatch.setattr(documentation, "DOCS", tmp_path)   # docs/ not mounted
    page = c.get("/documentation")
    assert page.status_code == 200 and "manual-pt.pdf" not in page.text and "O manual não está disponível" in page.text
    assert c.get("/documentation/manual-pt.pdf").status_code == 404

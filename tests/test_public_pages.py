"""What someone without a login can reach: no API description; the session cookie is HTTPS-only
exactly when BASE_URL is https://, so plain http (the lab PC) keeps working."""
import pytest

from backend.config import settings

# conftest's PASSWORD: importing tests.conftest would load it a second time, with a new uploads folder
PASSWORD = "pw"


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"])
def test_no_api_description(world, path):
    assert world.client(None).get(path).status_code == 404


def test_pages_need_a_login(world):
    anon = world.client(None)
    for path in ["/", "/samples", "/calendar", "/opportunities", "/studies"]:
        assert anon.get(path, follow_redirects=True).url.path == "/login", path
    assert anon.get("/login").status_code == 200


def test_cookie_https_only_follows_base_url(world):
    user = world.user("cookie")
    r = world.client(None).post("/login", data={"username": user.username, "password": PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert "logbook_session=" in cookie
    assert ("secure" in cookie) == settings.BASE_URL.startswith("https://")


def test_printout_links_to_base_url(world, monkeypatch):
    """Behind an HTTPS proxy the app is reached over http: the printed address is BASE_URL's."""
    monkeypatch.setattr(settings, "BASE_URL", "https://logbook.example.org/")
    me = world.user("printer")
    sample = world.sample(me)
    printed = world.client(me).get(f"/samples/{sample.id}/print").text
    assert f"https://logbook.example.org/samples/{sample.id}" in printed
    assert "http://testserver" not in printed

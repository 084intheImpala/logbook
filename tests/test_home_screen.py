"""The logbook can be added to a phone's home screen: the manifest and icons are reachable without a
login (browsers fetch the manifest without cookies) and every page, the login page included, links them."""
import json
from pathlib import Path

STATIC = Path("frontend/static")


def test_manifest_without_login(world):
    anon = world.client(None)
    r = anon.get("/static/manifest.webmanifest")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/manifest+json")
    manifest = json.loads(r.text)
    assert manifest["start_url"] == "/" and manifest["display"] == "standalone"
    assert any(i.get("purpose") == "maskable" for i in manifest["icons"])
    for icon in manifest["icons"]:
        assert icon["src"].startswith("/static/")
        assert anon.get(icon["src"]).status_code == 200, icon["src"]


def test_pages_link_the_manifest(world):
    pages = [world.client(None).get("/login"), world.client(world.user("homescreen")).get("/samples/", follow_redirects=True)]
    for r in pages:
        assert r.status_code == 200
        assert 'rel="manifest" href="/static/manifest.webmanifest"' in r.text
        assert 'rel="apple-touch-icon" href="/static/icons/apple-touch-icon.png"' in r.text
    assert (STATIC / "icons/apple-touch-icon.png").exists()

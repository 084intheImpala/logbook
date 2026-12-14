"""Configurations (admins): Users & teams, Step & analysis types, Equipment and API keys are tabs of one item."""
import json

import pytest
from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.models import AnalysisType
from tests.loop import run

TABS = ("/admin/", "/admin/types", "/admin/equipment", "/admin/api-keys")


@pytest.fixture(scope="module")
def admin_client(world):
    return world.client(world.user("config-admin", admin=True))


def test_each_page_has_the_tabs_with_its_own_marked(admin_client):
    for path in TABS:
        main = admin_client.get(path).text.split("<main", 1)[1]
        for tab in TABS:
            assert f'href="{tab}"' in main
        assert f'<a href="{path}" aria-current="page"' in main
        assert 'href="/admin/export.csv"' in main                  # the full export, at the end of the tabs


def test_users_and_types_are_on_separate_tabs(admin_client):
    users = admin_client.get("/admin/").text
    types = admin_client.get("/admin/types").text
    assert 'action="/admin/users/new"' in users and 'action="/admin/step-types/new"' not in users
    assert 'action="/admin/step-types/new"' in types and 'action="/admin/users/new"' not in types


def test_changing_a_type_comes_back_to_the_types_tab(admin_client):
    async def raman():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(AnalysisType).where(AnalysisType.name == "Raman"))).scalar_one()
    t = run(raman())
    r = admin_client.post(f"/admin/analysis-types/{t.id}/edit", data={
        "name": t.name, "description": t.description or "", "default_location": t.default_location or "",
        "parameter_schema_json": json.dumps(t.parameter_schema)})
    assert r.status_code == 303 and r.headers["location"] == "/admin/types"


def test_the_tabs_are_for_admins_only(world):
    client = world.client(world.user("config-plain"))
    for path in ("/admin/", "/admin/types"):
        assert client.get(path).status_code in (302, 303, 403)

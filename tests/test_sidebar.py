"""The sidebar, grouped by topic: Samples, Lab, For you, Admin; Suggestions at the bottom."""


def _nav(client) -> str:
    return client.get("/samples/").text.split("<!-- User section -->")[0]


def _order(nav, *texts):
    return [nav.index(t) for t in texts] == sorted(nav.index(t) for t in texts)


def test_a_researcher_sees_three_sections(world):
    nav = _nav(world.client(world.user("nav-plain")))
    assert _order(nav, ">Amostras<", 'href="/samples/"', 'href="/studies/"', 'href="/procedures/"',
                  'href="/substrates/"', ">Laboratório<", 'href="/calendar/"',
                  'href="/opportunities/"', ">Para si<", 'href="/approvals"', 'href="/suggestions')
    for gone in ('href="/samples/new"', 'href="/attach"', 'href="/search"', 'href="/projects/"'):
        assert gone not in nav                     # buttons on the Samples page, or a tab under Catalogue
    assert "Catálogo" in nav
    for hidden in ('href="/team"', 'href="/activity"', 'href="/admin/', ">Administração<"):
        assert hidden not in nav


def test_a_coordinator_gets_my_team_and_the_activity_log(world):
    coord = world.user("nav-coord")
    world.team("navteam", coordinators=[coord])
    nav = _nav(world.client(coord))
    assert _order(nav, ">Para si<", 'href="/approvals"', 'href="/team"', ">Administração<", 'href="/activity"')
    assert 'href="/admin/' not in nav


def test_an_admin_gets_the_admin_section(world):
    nav = _nav(world.client(world.user("nav-admin", admin=True)))
    assert _order(nav, ">Administração<", 'href="/activity"', 'href="/admin/"', 'href="/admin/suggestions"')
    assert 'href="/suggestions' not in nav and nav.count("Sugestões") == 1      # one item, landing on the Inbox


def test_the_catalogue_is_one_item_with_a_tab_per_list(world):
    client = world.client(world.user("nav-catalogue"))
    for path in ("/substrates/", "/projects/"):
        html = client.get(path).text
        nav, main = html.split("<!-- User section -->")[0], html.split("<main", 1)[1]
        assert 'href="/substrates/" class="flex items-center gap-2 px-5 py-2.5 text-sm hover:bg-gray-800 bg-gray-800' in nav
        assert 'href="/substrates/"' in main and 'href="/projects/"' in main   # the tabs
        assert f'<a href="{path}" aria-current="page"' in main


def test_admins_get_inbox_and_their_own_suggestions_as_tabs(world):
    client = world.client(world.user("nav-sugg-admin", admin=True))
    for path in ("/admin/suggestions", "/suggestions"):
        main = client.get(path).text.split("<main", 1)[1]
        assert 'href="/admin/suggestions"' in main and 'href="/suggestions"' in main
        assert f'<a href="{path}" aria-current="page"' in main
    plain = world.client(world.user("nav-sugg-plain")).get("/suggestions").text.split("<main", 1)[1]
    assert 'href="/admin/suggestions"' not in plain                  # no tabs for the others

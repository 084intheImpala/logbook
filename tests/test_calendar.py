"""Calendar (/calendar): booking time on equipment, and the calendar feeds. (Pages in Portuguese, the default.)"""
import re

from sqlalchemy import select

from backend.bookings import feed_key, week_grid
from backend.database import AsyncSessionLocal
from backend.models import Equipment
from tests.loop import run


def _equipment(name: str, responsible=None, active=True) -> int:
    async def make():
        async with AsyncSessionLocal() as db:
            e = Equipment(name=name, location="CTN", colour="#2563eb", active=active,
                          responsible_id=responsible.id if responsible else None)
            db.add(e)
            await db.commit()
            return e.id
    return run(make())


def _id_of(name: str) -> int:
    async def find():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Equipment.id).where(Equipment.name == name))).scalar_one()
    return run(find())


def _book(client, eq: int, start: str, end: str, status=303, **extra):
    r = client.post("/calendar/new", data={"equipment_id": str(eq), "start": start, "end": end} | extra)
    assert r.status_code == status, r.text
    return r


def _booking_id(client, eq: int, start: str) -> int:
    page = client.get(f"/calendar/?week={start[:10]}&eq={eq}").text
    return int(re.findall(r'href="/calendar/(\d+)"', page)[-1])


def test_booking_and_clashes(world):
    me, other = world.user("cal-me"), world.user("cal-other")
    xrd, sem = _equipment("Cal XRD"), _equipment("Cal SEM")
    mine, theirs = world.client(me), world.client(other)

    _book(mine, xrd, "2026-12-07T10:00", "2026-12-07T12:00", purpose="ZnO films")
    page = mine.get("/calendar/?week=2026-12-09").text
    assert "Cal XRD" in page and "ZnO films" in page and 'href="/calendar/"' in page   # and the sidebar tab

    # Overlapping on the same equipment: refused, naming who has it
    r = _book(theirs, xrd, "2026-12-07T11:00", "2026-12-07T13:00", status=400)
    assert "já está reservado" in r.text and "Cal-Me" in r.text
    _book(theirs, xrd, "2026-12-07T09:00", "2026-12-07T10:30", status=400)
    # Touching is fine, and so is other equipment at the same time
    _book(theirs, xrd, "2026-12-07T12:00", "2026-12-07T13:00")
    _book(theirs, sem, "2026-12-07T10:00", "2026-12-07T12:00")
    # Ends before it starts, no equipment, retired equipment
    _book(mine, xrd, "2026-12-08T12:00", "2026-12-08T11:00", status=400)
    _book(mine, 999999, "2026-12-08T10:00", "2026-12-08T11:00", status=400)
    _book(mine, _equipment("Cal old", active=False), "2026-12-08T10:00", "2026-12-08T11:00", status=400)


def test_who_may_change_or_cancel(world):
    booker, stranger, keeper, admin = (world.user("cal-booker"), world.user("cal-stranger"),
                                       world.user("cal-keeper"), world.user("cal-admin", admin=True))
    eq = _equipment("Cal furnace", responsible=keeper)
    _book(world.client(booker), eq, "2026-12-14T09:00", "2026-12-14T17:00")
    bid = _booking_id(world.client(booker), eq, "2026-12-14")

    data = {"equipment_id": str(eq), "start": "2026-12-14T10:00", "end": "2026-12-14T17:00"}
    assert world.client(stranger).post(f"/calendar/{bid}", data=data).status_code == 403
    assert world.client(stranger).post(f"/calendar/{bid}/delete").status_code == 403
    page = world.client(stranger).get(f"/calendar/{bid}").text   # seen, not changeable
    assert "disabled" in page and "Cancelar a reserva" not in page
    # Moving onto itself isn't a clash
    assert world.client(booker).post(f"/calendar/{bid}", data=data).status_code == 303
    assert world.client(keeper).post(f"/calendar/{bid}", data=data | {"purpose": "x"}).status_code == 303
    assert "Reserva alterada por outra pessoa" in world.client(admin).get("/activity").text
    assert world.client(admin).post(f"/calendar/{bid}/delete").status_code == 303
    assert world.client(booker).get(f"/calendar/{bid}").status_code == 404


def test_a_booking_names_samples_the_user_can_see(world):
    me, other = world.user("cal-sampler"), world.user("cal-hider")
    seen, hidden = world.sample(me), world.sample(other)
    eq = _equipment("Cal ellipsometer")
    client = world.client(me)
    r = _book(client, eq, "2026-12-15T10:00", "2026-12-15T11:00", status=400, samples=hidden.code)
    assert hidden.code in r.text   # as if it weren't there
    _book(client, eq, "2026-12-15T10:00", "2026-12-15T11:00", samples=f"{seen.code}, ")
    page = client.get(f"/samples/{seen.id}").text
    assert 'id="bookings"' in page and "Cal ellipsometer, 2026-12-15 10:00" in page
    assert f"/calendar/new?sample={seen.code}" in page


def test_calendar_feed(world):
    me = world.user("cal-feeder")
    eq = _equipment("Cal sputter")
    client = world.client(me)
    _book(client, eq, "2027-01-10T10:00", "2027-01-10T12:30", purpose="Ti, then Au")   # winter: UTC+0
    _book(client, eq, "2027-07-10T10:00", "2027-07-10T12:00")                         # summer: UTC+1
    anyone = world.client(None)
    assert anyone.get(f"/calendar/feed/{eq}.ics?key=wrong").status_code == 404
    assert anyone.get(f"/calendar/feed/{eq}.ics?key={feed_key('all')}").status_code == 404
    r = anyone.get(f"/calendar/feed/{eq}.ics?key={feed_key(str(eq))}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")
    body = r.text
    assert "BEGIN:VEVENT" in body and "DTSTART:20270110T100000Z" in body and "DTEND:20270110T123000Z" in body
    assert "DTSTART:20270710T090000Z" in body
    assert "SUMMARY:Cal sputter: Cal-Feeder" in body and "Ti\\, then Au" in body
    bid = _booking_id(client, eq, "2027-01-10")
    link = f"/calendar/{bid}"
    assert link in body.replace("\r\n ", "") and f"{link}/edit" not in body
    assert client.get(link).status_code == 200
    assert all(len(line.encode()) <= 75 for line in body.split("\r\n"))
    every = anyone.get(f"/calendar/feed/all.ics?key={feed_key('all')}").text
    assert "Cal sputter" in every
    assert f"/calendar/feed/{eq}.ics?key={feed_key(str(eq))}" in client.get("/calendar/").text


def test_admins_keep_the_equipment_list(world):
    admin, user = world.user("cal-boss", admin=True), world.user("cal-pleb")
    boss = world.client(admin)
    assert world.client(user).get("/admin/equipment").status_code == 403
    assert world.client(user).post("/admin/equipment/new", data={"name": "Nope"}).status_code == 403
    boss.post("/admin/equipment/new", data={"name": "Cal AFM", "location": "FCUL", "colour": "#123456"})
    page = boss.get("/admin/equipment").text
    assert "Cal AFM" in page
    eq = _id_of("Cal AFM")
    # Same name again: refused
    boss.post("/admin/equipment/new", data={"name": "cal afm"})
    assert "Já há um equipamento chamado" in boss.get("/admin/equipment").text
    # Booked, it can't be deleted, only retired; its booking stays on the calendar
    _book(world.client(user), eq, "2026-12-16T10:00", "2026-12-16T11:00")
    boss.post(f"/admin/equipment/{eq}/delete")
    assert "tem reservas" in boss.get("/admin/equipment").text
    boss.post(f"/admin/equipment/{eq}", data={"name": "Cal AFM", "active": "0"})
    _book(world.client(user), eq, "2026-12-17T10:00", "2026-12-17T11:00", status=400)
    assert "Cal AFM" in world.client(user).get("/calendar/?week=2026-12-16").text
    empty = _equipment("Cal spare")
    boss.post(f"/admin/equipment/{empty}/delete")
    assert "Cal spare eliminado." in (page := boss.get("/admin/equipment").text) and "Cal spare<" not in page


def test_week_grid_lanes():
    class B:
        def __init__(self, s, e):
            from datetime import datetime
            self.start, self.end = datetime.fromisoformat(s), datetime.fromisoformat(e)
    from datetime import date
    a, b, c, d = (B("2026-12-07T09:00", "2026-12-07T11:00"), B("2026-12-07T10:00", "2026-12-07T12:00"),
                  B("2026-12-07T11:00", "2026-12-07T12:00"), B("2026-12-07T13:00", "2026-12-07T14:00"))
    day = week_grid(date(2026, 12, 7), [a, b, c, d])[0]["bookings"]
    lanes = {id(p["booking"]): (p["lane"], p["lanes"]) for p in day}
    assert lanes[id(a)] == (0, 2) and lanes[id(b)] == (1, 2) and lanes[id(c)] == (0, 2) and lanes[id(d)] == (0, 1)


def test_all_day_books_eight_to_eight(world):
    me, other = world.user("cal-allday"), world.user("cal-evening")
    eq = _equipment("Cal RTA")
    client = world.client(me)
    _book(client, eq, "", "", all_day="1", day="2027-02-03", purpose="Whole day")
    bid = _booking_id(client, eq, "2027-02-03")
    form = client.get(f"/calendar/{bid}").text
    assert 'name="all_day" value="1" id="all-day" checked' in form and 'value="2027-02-03"' in form
    assert "O dia todo" in client.get("/calendar/?week=2027-02-03").text
    # 08:00–20:00: the evening is still free, the afternoon isn't
    r = _book(world.client(other), eq, "2027-02-03T19:00", "2027-02-03T21:00", status=400)
    assert "2027-02-03 08:00 – 20:00" in r.text
    _book(world.client(other), eq, "2027-02-03T20:00", "2027-02-03T22:00")
    _book(world.client(other), eq, "2027-02-03T06:00", "2027-02-03T08:00")
    # No day given: refused
    _book(client, eq, "", "", status=400, all_day="1", day="")
    feed = world.client(None).get(f"/calendar/feed/{eq}.ics?key={feed_key(str(eq))}").text
    assert "DTSTART:20270203T080000Z" in feed and "DTEND:20270203T200000Z" in feed


def test_admins_book_for_others(world):
    admin, someone, other = (world.user("cal-chief", admin=True), world.user("cal-student"),
                             world.user("cal-postdoc"))
    eq = _equipment("Cal profilometer")
    boss = world.client(admin)
    assert 'name="user_id"' in boss.get("/calendar/new").text
    assert 'name="user_id"' not in world.client(someone).get("/calendar/new").text

    # Booked for someone else: theirs, and logged
    _book(boss, eq, "2027-03-01T10:00", "2027-03-01T11:00", user_id=str(someone.id))
    bid = _booking_id(boss, eq, "2027-03-01")
    page = world.client(someone).get("/calendar/?week=2027-03-01").text
    assert "Cal-Student" in page and f'href="/calendar/{bid}"' in page   # among their upcoming bookings
    assert "Reserva feita para outra pessoa" in boss.get("/activity").text
    # ... and they can change it themselves
    data = {"equipment_id": str(eq), "start": "2027-03-01T10:00", "end": "2027-03-01T12:00"}
    assert world.client(someone).post(f"/calendar/{bid}", data=data).status_code == 303

    # A non-admin can't book for anyone else, or take a booking over: the field is ignored
    _book(world.client(other), eq, "2027-03-02T10:00", "2027-03-02T11:00", user_id=str(someone.id))
    assert "Reservado por Cal-Postdoc" in boss.get(f"/calendar/{_booking_id(boss, eq, '2027-03-02')}").text
    world.client(someone).post(f"/calendar/{bid}", data=data | {"user_id": str(other.id)})
    assert "Reservado por Cal-Student" in boss.get(f"/calendar/{bid}").text

    # An admin gives it to someone else; an unknown person is refused
    assert boss.post(f"/calendar/{bid}", data=data | {"user_id": str(other.id)}).status_code == 303
    assert "Reservado por Cal-Postdoc" in boss.get(f"/calendar/{bid}").text
    assert "Reserva cancelada por outra pessoa" in boss.get("/activity").text
    r = boss.post(f"/calendar/{bid}", data=data | {"user_id": "999999"})
    assert r.status_code == 400 and "Escolha para quem é" in r.text


def test_equipment_without_weekends(world):
    me, admin = world.user("cal-weekday"), world.user("cal-weekboss", admin=True)
    eq = _equipment("Cal Agilent")
    boss = world.client(admin)
    # The admin unticks "at weekends" (2027-03-06 is a Saturday)
    boss.post(f"/admin/equipment/{eq}", data={"name": "Cal Agilent", "active": "1"})
    assert "só dias úteis" in boss.get("/admin/equipment").text
    client = world.client(me)
    r = _book(client, eq, "2027-03-06T10:00", "2027-03-06T11:00", status=400)
    assert "não pode ser reservado ao fim de semana" in r.text
    _book(client, eq, "2027-03-05T18:00", "2027-03-08T09:00", status=400)   # Friday to Monday
    _book(client, eq, "", "", status=400, all_day="1", day="2027-03-07")
    _book(client, eq, "2027-03-05T18:00", "2027-03-06T00:00")               # up to Saturday 00:00 is fine
    _book(client, eq, "2027-03-08T10:00", "2027-03-08T11:00")
    # Ticked again: weekends are open
    boss.post(f"/admin/equipment/{eq}", data={"name": "Cal Agilent", "active": "1", "weekends": "1"})
    _book(client, eq, "2027-03-06T10:00", "2027-03-06T11:00")


def test_on_weekend():
    from datetime import datetime
    from backend.bookings import on_weekend
    d = datetime.fromisoformat
    assert not on_weekend(d("2027-03-05T10:00"), d("2027-03-06T00:00"))
    assert on_weekend(d("2027-03-05T10:00"), d("2027-03-06T00:01"))
    assert on_weekend(d("2027-03-07T23:00"), d("2027-03-08T01:00"))
    assert not on_weekend(d("2027-03-08T00:00"), d("2027-03-12T23:00"))


def test_migration_0028_closes_the_agilent_at_weekends():
    import importlib.util
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    spec = importlib.util.spec_from_file_location("migration_0028", "backend/migrations/versions/0028_equipment_weekends.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE equipment (id INTEGER PRIMARY KEY, name TEXT)"))
        conn.execute(sa.text("INSERT INTO equipment VALUES (1, 'Agilent B1500A'), (2, 'XRD')"))
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
        rows = dict(conn.execute(sa.text("SELECT name, weekends FROM equipment")).all())
    assert not rows["Agilent B1500A"] and rows["XRD"]

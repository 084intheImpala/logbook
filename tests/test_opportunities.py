"""Opportunities: sources read into the review queue, the mailbox (newsletters
in, everything else forwarded to the admins), publishing, the list and the
weekly e-mail. Nothing here reaches the network or a real mailbox."""
import itertools
import json
import urllib.parse
from datetime import date, datetime, timedelta
from email.message import EmailMessage

import pytest
from sqlalchemy import delete, select

from backend import inbox, opportunities, opportunities_fetch
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import ActivityLog, Opportunity, OpportunitySource, User
from tests.loop import run

TODAY = date(2026, 12, 10)


@pytest.fixture(autouse=True)
def _app(server):
    """The app is running, so its database is migrated."""

RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>RIANA</title>
<item><title>Call for access: FIB training school</title><link>https://example.org/fib</link>
  <guid>riana-1</guid><pubDate>Mon, 07 Dec 2026 10:00:00 GMT</pubDate>
  <description>&lt;p&gt;Apply for &lt;b&gt;free&lt;/b&gt; access.&lt;/p&gt;</description></item>
<item><title>Project meeting in Rome</title><link>https://example.org/meeting</link>
  <guid>riana-2</guid><pubDate>Mon, 07 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Old school</title><link>https://example.org/old</link>
  <guid>riana-3</guid><pubDate>Mon, 03 Mar 2025 10:00:00 GMT</pubDate></item>
<item><title>Bad link school</title><link>javascript:alert(1)</link><guid>riana-4</guid></item>
</channel></rss>"""

ICS = b"""BEGIN:VCALENDAR\r
VERSION:2.0\r
BEGIN:VEVENT\r
UID:ev-1@ictp\r
SUMMARY:Joint ICTP-IAEA School on Nuclear Data\\, 2027\r
DTSTART;VALUE=DATE:20270301\r
DTEND;VALUE=DATE:20270313\r
LOCATION:Trieste\r
URL:https://indico.ictp.it/event/1\r
DESCRIPTION:Line one\\nline two that is folded\r
  and continues\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:ev-2@ictp\r
SUMMARY:Past school\r
DTSTART:20260101T090000Z\r
END:VEVENT\r
END:VCALENDAR\r
"""

INDICO = b"""{"count": 2, "results": [
 {"id": "123", "title": "CERN Accelerator School", "url": "https://indico.cern.ch/event/123/",
  "startDate": {"date": "2027-05-02", "time": "09:00:00", "tz": "Europe/Zurich"},
  "endDate": {"date": "2027-05-14", "time": "18:00:00", "tz": "Europe/Zurich"},
  "location": "Geneva", "category": "Schools", "description": "<p>Intro <script>x()</script>course</p>"},
 {"id": "124", "title": "One-day thing", "url": "//indico.ictp.it/event/124/",
  "startDate": {"date": "2027-01-02"}, "endDate": {"date": "2027-01-02"},
  "deadlineDate": {"date": "2026-12-20", "tz": "None", "time": "00:00:00"}},
 {"id": "125", "title": "Registration closed", "startDate": {"date": "2027-01-02"},
  "deadlineDate": {"date": "2026-12-01"}}
]}"""


@pytest.fixture
def web(monkeypatch):
    """What each address serves, instead of the internet."""
    pages: dict[str, bytes] = {}

    def get(url, data=None, headers=None):
        if data is not None:   # the EU portal's search: answered by search text
            text = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))["text"]
            pages.setdefault("posts", []).append((url, data))
            return pages[f"eu:{text}"]
        if url not in pages:
            raise OSError("no such page")
        return pages[url]
    monkeypatch.setattr(opportunities_fetch, "_get", get)
    return pages


def _source(**kw) -> OpportunitySource:
    async def make():
        async with AsyncSessionLocal() as db:
            s = OpportunitySource(**{"name": "Test source", "active": True} | kw)
            db.add(s)
            await db.commit()
            return s
    return run(make())


def _check(source_id: int) -> int:
    async def go():
        async with AsyncSessionLocal() as db:
            return await opportunities.check_source(db, await db.get(OpportunitySource, source_id), TODAY)
    return run(go())


def _found(source_id: int) -> list[Opportunity]:
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Opportunity).where(Opportunity.source_id == source_id)
                                     .order_by(Opportunity.id))).scalars().all()
    return run(go())


def _get_source(source_id: int) -> OpportunitySource:
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(OpportunitySource, source_id)
    return run(go())


# ── Sources ───────────────────────────────────────────────────────────────────

def test_feed_entries_arrive_pending_once_and_filtered(web):
    web["https://example.org/rss"] = RSS
    s = _source(kind="feed", url="https://example.org/rss", keywords="school, access")
    assert _check(s.id) == 2   # not the meeting (no keyword), not the 2025 one (too old)
    found = _found(s.id)
    assert [o.title for o in found] == ["Call for access: FIB training school", "Bad link school"]
    assert all(o.status == "pending" for o in found)
    assert found[0].url == "https://example.org/fib" and found[0].description == "Apply for free access."
    assert found[0].organiser == "RIANA"
    assert found[1].url is None   # only http(s) links are kept
    assert _check(s.id) == 0      # nothing twice
    assert _get_source(s.id).last_error is None


def test_ical_events_that_are_not_over(web):
    web["https://example.org/cal.ics"] = ICS
    s = _source(kind="ical", url="https://example.org/cal.ics")
    assert _check(s.id) == 1
    o = _found(s.id)[0]
    assert o.title == "Joint ICTP-IAEA School on Nuclear Data, 2027"
    assert (o.starts_on, o.ends_on) == (date(2027, 3, 1), date(2027, 3, 12))   # DTEND is the day after
    assert o.location == "Trieste" and o.url == "https://indico.ictp.it/event/1"
    assert o.description == "Line one\nline two that is folded and continues"


def test_indico_category(web):
    web["https://indico.example.org/export/categ/1.json?from=today"] = INDICO
    s = _source(kind="indico", url="https://indico.example.org/export/categ/1.json?from=today")
    assert _check(s.id) == 2
    school, day = _found(s.id)
    assert school.title == "CERN Accelerator School" and school.location == "Geneva"
    assert (school.starts_on, school.ends_on) == (date(2027, 5, 2), date(2027, 5, 14))
    assert school.description == "Intro course"   # no script
    assert school.external_id == "indico:123"
    assert day.ends_on is None and day.deadline == date(2026, 12, 20)
    assert day.url == "https://indico.ictp.it/event/124/"


def _eu(*calls):
    return json.dumps({"totalResults": len(calls), "results": [
        {"url": f"https://ec.europa.eu/topic/{c[0]}", "metadata": {
            "identifier": [c[0]], "title": [c[1]], "callTitle": ["Euratom"],
            "deadlineDate": [f"{d}T00:00:00.000+0000" for d in c[2]], "startDate": ["2026-06-01T00:00:00.000+0000"],
            "url": [f"https://ec.europa.eu/topic/{c[0]}"]}} for c in calls]}).encode()


def test_eu_funding_and_tenders_calls(web):
    url = "https://api.example.eu/search?apiKey=SEDIA"
    web["eu:euratom"] = _eu(("EURATOM-1", "Fission safety", ["2027-02-01"]),
                            ("EURATOM-2", "Two-stage call", ["2026-11-01", "2027-04-01"]),
                            ("EURATOM-3", "Closed call", ["2026-11-30"]))
    web['eu:"research infrastructures"'] = _eu(("EURATOM-1", "Fission safety", ["2027-02-01"]),
                                               ("INFRA-1", "Access to research infrastructures", ["2027-03-03"]))
    s = _source(kind="eu", url=url, keywords='Euratom, "research infrastructures"')
    assert _check(s.id) == 3   # not the closed one; the one found twice once
    found = {o.external_id: o for o in _found(s.id)}
    assert set(found) == {"eu:EURATOM-1", "eu:EURATOM-2", "eu:INFRA-1"}
    assert found["eu:EURATOM-2"].deadline == date(2027, 4, 1)   # the stage still to come
    assert found["eu:EURATOM-1"].kind == "call" and found["eu:EURATOM-1"].url == "https://ec.europa.eu/topic/EURATOM-1"
    post_url, body = web["posts"][0]
    assert post_url.startswith(url + "&") and b'"status": ["31094501", "31094502"]' in body
    assert _check(s.id) == 0
    web["eu:euratom"] = b'{"type": "throwable", "message": "An internal error occurred"}'
    _check(s.id)
    assert "An internal error occurred" in _get_source(s.id).last_error


def test_eu_cascade_calls_get_their_own_page_and_name(web):
    """Type 8 calls of one project share its identifier and link: each is its own call."""
    project = "https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/opportunities/competitive-calls-cs/43549596"

    def call(call_id, name):
        return {"url": project, "metadata": {
            "identifier": ["EURATOM-2021-ADHOC-IBA"], "title": ["Euratom-Adhoc-2021-2027"], "type": ["8"],
            "callccm2Id": [call_id], "callTitle": [name], "url": [project],
            "deadlineDate": ["2027-01-31T23:59:00.000+0000"], "startDate": ["2026-02-18T00:00:00.000+0000"]}}
    url = "https://api.example.eu/search?apiKey=SEDIA"
    web["eu:fusion"] = json.dumps({"results": [
        call("13328", "FuseNet Call for the Organisation of Mini-Workshops in Fusion"),
        call("13327", "FuseNet Support of Master Students going on an internship abroad")]}).encode()
    s = _source(kind="eu", url=url, keywords="fusion")
    assert _check(s.id) == 2
    found = {o.external_id: o for o in _found(s.id)}
    workshops = found["eu:EURATOM-2021-ADHOC-IBA:13328"]
    assert workshops.title == "FuseNet Call for the Organisation of Mini-Workshops in Fusion"
    assert workshops.url.endswith("/competitive-calls-cs/13328")
    assert workshops.description == "EURATOM-2021-ADHOC-IBA — Euratom-Adhoc-2021-2027"
    assert found["eu:EURATOM-2021-ADHOC-IBA:13327"].url.endswith("/competitive-calls-cs/13327")


def _euraxess_offer(path, title, country, org, posted, deadline, field="Natural sciences", summary="An offer."):
    """One offer of a EURAXESS listing, marked up as the site does."""
    return f"""<li><div class="label-thumbnail-wrapper ecl-u-d-flex"><div><ul class="ecl-content-block__label-container">
<li class="ecl-content-block__label-item"><span class="ecl-label ecl-label--low">FUNDING</span></li>
<li class="ecl-content-block__label-item"><span class="ecl-label ecl-label--highlight">{country}</span></li>
<li class="ecl-content-block__label-item"><span class="ecl-label ecl-label--high">EXPIRES SOON</span></li></ul></div></div>
<article class="ecl-content-item"><div class="ecl-content-block"><ul class="ecl-content-block__primary-meta-container">
<li class="ecl-content-block__primary-meta-item"><a href="/partnering/organisations/profile/x" hreflang="en">{org}</a></li>
<li class="ecl-content-block__primary-meta-item">Posted on: {posted}</li></ul>
<h3 class="ecl-content-block__title"><a
  href="{path}"
  class="ecl-link ecl-link--standalone"
>{title}</a></h3><div class="ecl-content-block__description"><p>{summary}</p></div>
<ul class="ecl-content-block__secondary-meta-container"><li><span><div class="id-Deadline  ecl-u-d-flex"><div class="ecl-u-d-flex"><span>
            Deadline:
          </span></div><div class="ecl-text-standard ecl-u-d-flex ecl-u-flex-column">
          {deadline}
        </div></div><div class="id-Funding-Programme  ecl-u-d-flex"><div class="ecl-u-d-flex"><span>Funding Programme:</span></div><div class="ecl-text-standard ecl-u-d-flex"><a href="/jobs/search?x">Not funded by a EU programme</a></div></div><div class="id-Research-Field  ecl-u-d-flex"><div class="ecl-u-d-flex"><span>Research Field:</span></div><div class="ecl-text-standard ecl-u-d-flex">Research Field {field}</div></div></span></li></ul></div></article></li>"""


def _euraxess_page(*offers, last_page=1):
    pager = "".join(f'<a href="?f%5B0%5D=offer_type%3Afunding&amp;page={n}">{n + 1}</a>' for n in range(1, last_page + 1))
    return f"<html><body><h1>EURAXESS</h1><ul>{''.join(offers)}</ul><nav>{pager}</nav></body></html>".encode()


def test_euraxess_search_every_page(web, monkeypatch):
    monkeypatch.setattr(opportunities_fetch, "EURAXESS_PAUSE", 0)
    url = "https://euraxess.ec.europa.eu/jobs/search?f%5B0%5D=offer_type%3Afunding"
    web[url] = _euraxess_page(
        _euraxess_offer("/jobs/funding/phd-printed-electronics", "PhD in printed electronics &amp; inks", "Latvia",
                        "Latvian Council of Science", "1 December 2026", "27 December 2026", summary="Functional <b>inks</b>."),
        _euraxess_offer("/jobs/funding/humboldt", "Humboldt Research Fellowship", "Germany", "Humboldt Foundation",
                        "3 March 2025", "Applications accepted continuously; selection three times a year.", field="All"),
        _euraxess_offer("/jobs/funding/closed", "Closed scholarship", "Ireland", "Galway", "1 January 2026",
                        "5 pm (Irish Time) Friday, 6th February 2026"),
        last_page=1)
    web[url + "&page=1"] = _euraxess_page(
        _euraxess_offer("/jobs/funding/old-2024", "Old one", "Portugal", "Porto", "1 June 2024",
                        "From June 6 th to june 20th of 2024"),
        _euraxess_offer("/jobs/funding/us-style", "Green hydrogen scholarships", "Tunisia", "Ministry", "1 May 2024",
                        "For postdocs: any time. For master’s students: November 5, 2024."),
        last_page=1)
    s = _source(kind="euraxess", url=url)
    assert _check(s.id) == 3
    found = {o.external_id: o for o in _found(s.id)}
    assert set(found) == {"euraxess:/jobs/funding/phd-printed-electronics", "euraxess:/jobs/funding/humboldt",
                          "euraxess:/jobs/funding/us-style"}   # the past ones left out
    phd = found["euraxess:/jobs/funding/phd-printed-electronics"]
    assert phd.title == "PhD in printed electronics & inks" and phd.deadline == date(2026, 12, 27)
    assert phd.url == "https://euraxess.ec.europa.eu/jobs/funding/phd-printed-electronics"
    assert phd.location == "Latvia" and phd.organiser == "Latvian Council of Science" and phd.kind == "fellowship"
    assert "Functional inks." in phd.description and "Research field: Natural sciences" in phd.description
    assert "<b>" not in phd.description and "Not funded" not in phd.description
    rolling = found["euraxess:/jobs/funding/humboldt"]
    assert rolling.deadline is None and "Deadline: Applications accepted continuously" in rolling.description
    hydrogen = found["euraxess:/jobs/funding/us-style"]
    assert hydrogen.deadline is None   # "November 5, 2024" is past, but it is open "any time": kept, undated
    assert _check(s.id) == 0   # nothing twice
    assert _get_source(s.id).last_error is None

    web[url] = b"<html>Service unavailable</html>"
    _check(s.id)
    assert "Could not understand it" in _get_source(s.id).last_error


def test_dates_written_out():
    w = opportunities_fetch._written_date
    assert w("20 January 2027") == date(2027, 1, 20)
    assert w("5 pm (Irish Time) Friday, 6th February 2026") == date(2026, 2, 6)
    assert w("Applications by November 5, 2024 at noon") == date(2024, 11, 5)
    assert w("Rolling submissions") is None and w("31 February 2027") is None


def test_the_euraxess_source_replaces_the_page_watch():
    async def sources():
        async with AsyncSessionLocal() as db:
            return {s.url: s for s in (await db.execute(select(OpportunitySource))).scalars()}
    by_url = run(sources())
    new = by_url["https://euraxess.ec.europa.eu/jobs/search?f%5B0%5D=offer_type%3Afunding"]
    assert new.kind == "euraxess" and new.active
    assert not by_url["https://euraxess.ec.europa.eu/funding/search"].active


def test_a_watched_page_reports_a_change_once(web):
    url = "https://example.org/calls"
    web[url] = b"<html><body><h1>Calls</h1><p>None open.</p><script>t=1</script></body></html>"
    s = _source(kind="page", url=url, name="Calls page")
    assert _check(s.id) == 0   # the first look only remembers it
    web[url] = b"<html><body><h1>Calls</h1><p>None open.</p><script>t=2</script></body></html>"
    assert _check(s.id) == 0   # scripts don't count
    web[url] = b"<html><body><h1>Calls</h1><p>Call 2027 open!</p></body></html>"
    assert _check(s.id) == 1
    assert _check(s.id) == 0
    [o] = _found(s.id)
    assert o.title == "Calls page: the page changed" and o.url == url


REFUSED = """<html><head><title>Server inaccessibility</title></head><body>
<h1>Server inaccessibility</h1><p>403 - Disallowed by robots.txt</p>
<p>Status ID: 331182fc / Request ID: {id}</p>
<h2>de</h2><p>Der Server ist vorübergehend nicht verfügbar</p></body></html>"""


def test_a_watched_page_that_answers_with_an_error_page_is_not_a_change(web):
    url = "https://example.org/funding"
    web[url] = b"<html><body><h1>Funding</h1><p>Two calls open.</p></body></html>"
    s = _source(kind="page", url=url, name="Funding page")
    assert _check(s.id) == 0
    good = _get_source(s.id).page_hash
    for request_id in ("2256047975", "2248607977"):   # a new id each time: still no change
        web[url] = REFUSED.format(id=request_id).encode()
        assert _check(s.id) == 0
        source = _get_source(s.id)
        assert source.last_error == "Could not read it: 403 - Disallowed by robots.txt"
        assert source.page_hash == good   # the real page's fingerprint is kept
    web[url] = b"<html><body><h1>Funding</h1><p>Two calls open.</p></body></html>"
    assert _check(s.id) == 0   # back as it was: nothing new
    assert _get_source(s.id).last_error is None
    web[url] = b"<html><body><h1>Funding</h1><p>Three calls open.</p></body></html>"
    assert _check(s.id) == 1
    assert _found(s.id)[0].title == "Funding page: the page changed"


@pytest.mark.parametrize("text, refused", [
    ("Just a moment...\nChecking your browser", "Just a moment..."),
    ("Access Denied\nYou don't have permission to access this page", "Access Denied"),
    ("503 Service Unavailable\nNo server is available", "503 Service Unavailable"),
    ("Home\nUsers\nApplying for beamtime\nNext proposal submission deadline: 15 February 2027\n"
     "Proposals for standard beamtime access can be submitted all year.", None),
    ("Calls\nThe 2027 call is open: 403 places, see the captcha-free form below." + "x" * 400, None),
])
def test_what_counts_as_an_error_page(text, refused):
    assert opportunities_fetch.error_page(text) == refused


def test_a_source_that_fails_keeps_the_error(web):
    s = _source(kind="feed", url="https://example.org/missing")
    assert _check(s.id) == 0
    assert "Could not read it" in _get_source(s.id).last_error
    web["https://example.org/missing"] = b"<html>not a feed</html>"
    _check(s.id)
    assert "Could not understand it" in _get_source(s.id).last_error


# ── Mailbox ───────────────────────────────────────────────────────────────────

def _mail(subject, sender="news@iaea.org", html=None, text="Hello", message_id=None) -> EmailMessage:
    m = EmailMessage()
    m["From"] = f"Sender <{sender}>"
    m["Subject"] = subject
    m["Message-ID"] = message_id or f"<m{next(_ids)}@example.org>"
    m.set_content(text)
    if html:
        m.add_alternative(html, subtype="html")
    return m


_ids = itertools.count(1)


class FakeImap:
    def __init__(self, folders: dict[str, list[EmailMessage]]):
        self.folders = {name: {str(i + 1).encode(): m for i, m in enumerate(msgs)} for name, msgs in folders.items()}
        self.seen: set[tuple[str, bytes]] = set()
        self.current = None

    def select(self, folder):
        folder = folder.strip('"')
        if folder not in self.folders:
            return "NO", [b"no such folder"]
        self.current = folder
        return "OK", [b"1"]

    def uid(self, command, *args):
        box = self.folders[self.current]
        if command == "SEARCH":
            return "OK", [b" ".join(u for u in box if (self.current, u) not in self.seen)]
        if command == "FETCH":
            return "OK", [(b"1 (BODY[] {n}", box[args[0]].as_bytes()), b")"]
        if command == "STORE":
            self.seen.add((self.current, args[0]))
            return "OK", []

    def logout(self):
        pass


@pytest.fixture
def mailbox(monkeypatch, world):
    """A fake mailbox and outbox; a password so the mailbox is read; one admin with an address."""
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "x")
    sent = []

    async def send_email(to, subject, body, attach=None, reply_to=None):
        if "fail" in subject:
            raise OSError("SMTP down")
        sent.append({"to": to, "subject": subject, "body": body, "attach": attach, "reply_to": reply_to})
    monkeypatch.setattr("backend.email_utils.send_email", send_email)

    async def only_one_admin():
        async with AsyncSessionLocal() as db:
            for u in (await db.execute(select(User).where(User.is_admin.is_(True)))).scalars():
                u.email = None
            await db.commit()
    run(only_one_admin())
    admin = world.user("boss", admin=True)
    box = {"imap": None}
    monkeypatch.setattr(inbox, "connect", lambda: box["imap"])
    return box, sent, admin


def _read_mailbox() -> dict:
    async def go():
        async with AsyncSessionLocal() as db:
            return await inbox.check(db)
    return run(go())


def test_newsletters_become_pending_and_the_rest_is_forwarded(mailbox):
    box, sent, admin = mailbox
    letter = _mail("IAEA newsletter December", html='<p>New <a href="https://iaea.org/school">school</a> open</p>'
                                                    "<script>evil()</script>")
    question = _mail("Question about my sample", sender="someone@uni.pt")
    test = _mail("Test from the server", sender="someone@uni.pt")
    own = _mail("Notice", sender=settings.SMTP_USER)
    box["imap"] = imap = FakeImap({"Opportunities": [letter], "INBOX": [question, test, own]})

    done = _read_mailbox()
    assert done == {"newsletters": 1, "forwarded": 1, "tests": 2, "error": None}
    assert len(imap.seen) == 4

    async def newsletters():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Opportunity).where(Opportunity.title == "IAEA newsletter December"))).scalars().all()
    [o] = run(newsletters())
    assert o.status == "pending" and o.from_newsletter and o.organiser == "Sender"
    assert "New school <https://iaea.org/school> open" in o.raw_text and "evil" not in o.raw_text

    [fwd] = sent
    assert fwd["to"] == admin.email and fwd["subject"] == "Fwd: Question about my sample"
    assert fwd["attach"]["Subject"] == "Question about my sample"
    assert "someone@uni.pt" in fwd["reply_to"] and "Hello" in fwd["body"]

    async def logged():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ActivityLog).where(ActivityLog.action == "mail_forwarded")
                                     .order_by(ActivityLog.id.desc()))).scalars().first()
    assert run(logged()).target == "Question about my sample"

    # Read again: nothing new, nothing twice
    sent.clear()
    assert _read_mailbox() == {"newsletters": 0, "forwarded": 0, "tests": 0, "error": None}
    assert sent == []


def test_a_failed_forward_stays_unread_for_next_time(mailbox, monkeypatch):
    box, sent, _ = mailbox
    box["imap"] = imap = FakeImap({"Opportunities": [], "INBOX": [_mail("please fail"), _mail("Fine one")]})
    done = _read_mailbox()
    assert done["forwarded"] == 1 and "SMTP down" in done["error"]
    assert imap.seen == {("INBOX", b"2")}
    assert [m["subject"] for m in sent] == ["Fwd: Fine one"]


def test_forwarded_to_the_admins_chosen_under_reviewers_and_mail(mailbox, world):
    box, sent, boss = mailbox
    other = world.user("second", admin=True)
    user = world.user("plain")
    page = world.client(boss).get("/admin/opportunities/people").text
    assert "Revisores e correio" in page
    assert "Como acrescentar mais fontes" in page and settings.SMTP_USER in page
    # A non-admin can't be chosen to get the forwards; the chosen admin gets them alone
    world.client(boss).post("/admin/opportunities/people", data={"forward": [str(other.id), str(user.id)]})
    box["imap"] = FakeImap({"Opportunities": [], "INBOX": [_mail("Bounce: undeliverable")]})
    _read_mailbox()
    assert [m["to"] for m in sent] == [other.email]
    assert world.client(user).get("/admin/opportunities/people").status_code == 403
    world.client(boss).post("/admin/opportunities/people", data={})   # nobody: all admins again


def test_chosen_reviewers_review_and_are_responsible(world):
    boss, helper, other_admin, user = (world.user("adm", admin=True), world.user("helper"),
                                       world.user("adm2", admin=True), world.user("phd"))
    assert world.client(helper).get("/admin/opportunities").status_code == 403
    world.client(boss).post("/admin/opportunities/people", data={"review": [str(helper.id)]})
    me = world.client(helper)
    assert me.get("/admin/opportunities").status_code == 200
    assert "Helper" in me.get("/admin/opportunities").text   # named as responsible
    assert me.get("/admin/opportunities/sources").status_code == 403   # sources stay with admins
    assert me.get("/admin/opportunities/people").status_code == 403

    _add(world.client(user), title="Proposed by a student")

    async def find():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Opportunity).where(Opportunity.title == "Proposed by a student"))).scalar_one()
    o = run(find())
    # The badge is the reviewer's, not every admin's
    assert "Oportunidades à espera de revisão" in me.get("/opportunities/").text
    assert "Oportunidades à espera de revisão" not in world.client(other_admin).get("/opportunities/").text
    assert me.post(f"/admin/opportunities/{o.id}/publish").status_code == 303
    assert run(find()).status == "published"
    _add(me, title="Added by the reviewer")   # a reviewer's own go straight up
    assert "Added by the reviewer" in world.client(user).get("/opportunities/").text
    world.client(boss).post("/admin/opportunities/people", data={})
    assert world.client(helper).get("/admin/opportunities").status_code == 403


def test_without_the_label_the_inbox_is_still_forwarded(mailbox):
    box, sent, _ = mailbox
    box["imap"] = FakeImap({"INBOX": [_mail("Confirm your subscription")]})
    done = _read_mailbox()
    assert done["forwarded"] == 1 and "label" in done["error"]


def test_what_counts_as_a_test():
    assert inbox.is_test(_mail("test"))
    assert inbox.is_test(_mail("[TEST] smtp"))
    assert inbox.is_test(_mail("Test: hello"))
    assert not inbox.is_test(_mail("Testing beam time"))
    assert not inbox.is_test(_mail("Latest news"))
    assert inbox.is_test(_mail("Anything", sender=settings.SMTP_USER.upper()))


# ── Pages ─────────────────────────────────────────────────────────────────────

def _values(o: Opportunity) -> dict:
    return {"title": o.title, "kind": o.kind, "url": o.url or "", "deadline": o.deadline.isoformat() if o.deadline else "",
            "tags": o.tags or ""}


def _add(client, **values):
    return client.post("/opportunities/new", data={"kind": "school"} | values)


def test_people_propose_and_admins_publish(world):
    admin, user = world.user("adm", admin=True), world.user("phd")
    me, boss = world.client(user), world.client(admin)

    r = _add(me, title="Summer school on detectors", url="example.org/school", deadline="2099-03-01",
             tags="detectors, PhD, detectors")
    assert r.status_code == 303
    page = me.get("/opportunities/").text
    assert "waiting for an admin" in page.lower() or "à espera" in page
    assert "Summer school on detectors</a>" not in page   # not shown to everyone yet

    async def find():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Opportunity).where(Opportunity.title == "Summer school on detectors"))).scalar_one()
    o = run(find())
    assert o.status == "pending" and o.url == "https://example.org/school" and o.tags == "detectors, PhD"

    assert me.get("/admin/opportunities").status_code == 403
    assert me.get("/admin/opportunities/sources").status_code == 403
    assert me.post(f"/admin/opportunities/{o.id}/publish").status_code == 403
    assert "Summer school on detectors" in boss.get("/admin/opportunities").text
    assert me.get(f"/opportunities/{o.id}/edit").status_code == 200   # still the proposer's while pending
    assert "Guardar e publicar" in boss.get(f"/opportunities/{o.id}/edit").text
    r = boss.post(f"/opportunities/{o.id}/edit", data=_values(o) | {"funding": "Travel covered", "publish": "1"})
    assert r.headers["location"] == "/admin/opportunities"
    assert run(find()).status == "published" and run(find()).funding == "Travel covered"
    boss.post(f"/admin/opportunities/{o.id}/restore")   # back to pending, to publish from the queue
    assert boss.post(f"/admin/opportunities/{o.id}/publish").status_code == 303
    assert "Summer school on detectors" in me.get("/opportunities/").text
    # Published: no longer the proposer's to change
    assert me.get(f"/opportunities/{o.id}/edit").status_code == 403

    r = _add(boss, title="Admin's own", deadline="2099-01-01")
    assert r.status_code == 303 and "Admin&#39;s own" in me.get("/opportunities/").text

    assert _add(me, title="", url="x").status_code == 422
    assert _add(me, title="Bad link", url="javascript:alert(1)").status_code == 422
    assert _add(me, title="Backwards", starts_on="2027-02-02", ends_on="2027-01-01").status_code == 422


def test_list_order_closed_and_filters(world):
    admin = world.user("adm", admin=True)
    boss = world.client(admin)
    later = (date.today() + timedelta(days=60)).isoformat()
    sooner = (date.today() + timedelta(days=5)).isoformat()
    past = (date.today() - timedelta(days=5)).isoformat()
    _add(boss, title="ZZ later deadline", deadline=later, kind="call")
    _add(boss, title="ZZ no deadline", kind="access", tags="beamtime")
    _add(boss, title="ZZ sooner deadline", deadline=sooner, kind="school", funding="all covered")
    _add(boss, title="ZZ closed one", deadline=past)
    boss.get("/opportunities/")   # shows (and clears) the "published" message
    page = boss.get("/opportunities/?show=all").text   # closed ones are listed under All
    open_part, closed_part = page.split('<details class="mt-8">')
    assert open_part.index("ZZ sooner deadline") < open_part.index("ZZ later deadline") < open_part.index("ZZ no deadline")
    assert "ZZ closed one" in closed_part and "ZZ closed one" not in open_part
    assert "in 5 days" in open_part or "daqui a 5 dias" in open_part

    filtered = boss.get("/opportunities/?kind=access").text
    assert "ZZ no deadline" in filtered and "ZZ later deadline" not in filtered
    assert "ZZ no deadline" in boss.get("/opportunities/?tag=Beamtime").text
    found = boss.get("/opportunities/?q=covered").text
    assert "ZZ sooner deadline" in found and "ZZ later deadline" not in found


def test_filter_by_audience_and_field(world):
    """A medical physics student: for students, in medical physics; an opportunity may be in several fields."""
    boss = world.client(world.user("adm", admin=True))
    later = (date.today() + timedelta(days=30)).isoformat()
    _add(boss, title="AF med phys school", deadline=later, audience=["students"], fields=["medical_physics", "fission"])
    _add(boss, title="AF med phys call", deadline=later, kind="call", audience=["pis"], fields=["medical_physics"])
    _add(boss, title="AF accelerator school", deadline=later, audience=["students", "researchers"],
         fields=["accelerators"])
    _add(boss, title="AF unknown keys", deadline=later, audience=["aliens"], fields=["astrology", "computing"])

    async def find(title):
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Opportunity).where(Opportunity.title == title))).scalar_one()
    school = run(find("AF med phys school"))
    assert school.audience == "students" and school.fields == "fission,medical_physics"   # the list's order
    assert school.field_list == ["fission", "medical_physics"]
    odd = run(find("AF unknown keys"))
    assert odd.audience is None and odd.fields == "computing"

    boss.get("/opportunities/")   # clears the "published" message
    page = boss.get("/opportunities/?audience=students&field=medical_physics").text
    assert "AF med phys school" in page
    assert "AF med phys call" not in page and "AF accelerator school" not in page
    both = boss.get("/opportunities/?field=fission").text   # its second field
    assert "AF med phys school" in both and "AF med phys call" not in both
    students = boss.get("/opportunities/?audience=students").text
    assert "AF med phys school" in students and "AF accelerator school" in students and "AF med phys call" not in students
    everyone = boss.get("/opportunities/").text
    assert all(t in everyone for t in ("AF med phys school", "AF med phys call", "AF accelerator school"))
    assert "Medical physics" in everyone or "Física médica" in everyone

    form = boss.get(f"/opportunities/{school.id}/edit").text
    assert 'value="medical_physics" checked' in form and 'value="students" checked' in form
    assert 'value="pis" checked' not in form
    boss.post(f"/opportunities/{school.id}/edit", data=_values(school) | {"audience": ["students", "researchers"]})
    school = run(find("AF med phys school"))
    assert school.audience == "students,researchers" and school.fields is None   # nothing ticked: cleared


def test_newsletter_is_made_into_opportunities(world):
    admin = world.user("adm", admin=True)
    boss = world.client(admin)

    async def make():
        async with AsyncSessionLocal() as db:
            n = Opportunity(title="ENEN news", status="pending", from_newsletter=True, organiser="ENEN",
                            raw_text="Two schools <script>no</script>", external_id="mail:<n1@x>")
            db.add(n)
            await db.commit()
            return n
    n = run(make())
    assert boss.post(f"/admin/opportunities/{n.id}/publish").status_code == 303   # refused: flash error
    page = boss.get(f"/opportunities/new?from={n.id}").text
    assert "Two schools &lt;script&gt;no&lt;/script&gt;" in page   # shown as text
    r = boss.post("/opportunities/new", data={"title": "ENEN school 1", "kind": "school", "from": str(n.id)})
    assert r.headers["location"] == f"/opportunities/new?from={n.id}#newsletter"
    assert boss.post(f"/admin/opportunities/{n.id}/dismiss").status_code == 303

    async def states():
        async with AsyncSessionLocal() as db:
            return (await db.get(Opportunity, n.id)).status
    assert run(states()) == "dismissed"


def test_admin_keeps_the_sources(world, web):
    admin = world.user("adm", admin=True)
    boss = world.client(admin)
    r = boss.post("/admin/opportunities/sources/new",
                  data={"name": "My feed", "kind": "feed", "url": "https://example.org/rss", "keywords": "school,, access"})
    assert r.status_code == 303

    async def get():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(OpportunitySource).where(OpportunitySource.name == "My feed"))).scalar_one()
    s = run(get())
    assert s.keywords == "school, access" and s.active
    web["https://example.org/rss"] = RSS.replace(b"https://example.org/fib", b"https://example.org/fib-own")
    assert boss.post(f"/admin/opportunities/sources/{s.id}/check").status_code == 303
    assert "Call for access" in boss.get("/admin/opportunities").text
    assert "My feed" in boss.get("/admin/opportunities/sources").text
    boss.post(f"/admin/opportunities/sources/{s.id}", data={"name": "My feed", "kind": "feed",
                                                          "url": "https://example.org/rss", "active": "0"})
    assert not run(get()).active
    assert boss.post("/admin/opportunities/sources/new", data={"name": "x", "kind": "feed", "url": "ftp://x"}).status_code == 303
    boss.post(f"/admin/opportunities/sources/{s.id}/delete")

    async def gone():
        async with AsyncSessionLocal() as db:
            return await db.get(OpportunitySource, s.id), (await db.execute(
                select(Opportunity).where(Opportunity.external_id == "riana-1"))).scalars().all()
    source, items = run(gone())
    assert source is None and any(o.source_id is None for o in items)   # what it found stays
    assert all(o.source_id != s.id for o in items)


def test_the_starter_sources_are_there():
    async def names():
        async with AsyncSessionLocal() as db:
            return set((await db.execute(select(OpportunitySource.name))).scalars())
    assert {"CERN schools", "RIANA", "ENEN (European Nuclear Education Network)",
            "NFFA-Europe: how to apply (access calls)", "EuroNanoLab (nanofabrication schools and training)",
            "EU Funding & Tenders: semiconductors and materials", "CERIC-ERIC: call for proposals"} <= run(names())
    assert any(n.startswith("EU Funding & Tenders") for n in run(names()))


# ── Weekly e-mail ─────────────────────────────────────────────────────────────

def test_weekly_digest(world, monkeypatch):
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "x")
    sent = []

    async def send_email(to, subject, body, attach=None, reply_to=None):
        sent.append((to, subject, body))
    monkeypatch.setattr("backend.email_utils.send_email", send_email)

    async def reset():
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Opportunity))
            for u in (await db.execute(select(User))).scalars():
                u.opportunity_digest = False
            await db.commit()
    run(reset())

    reader = world.user("reader")
    me = world.client(reader)
    assert me.post("/opportunities/digest", data={"on": "1"}).status_code == 303
    admin = world.user("adm", admin=True)
    boss = world.client(admin)
    soon = (TODAY + timedelta(days=3)).isoformat()
    _add(boss, title="Old news school", deadline=soon)

    def digest():
        async def go():
            async with AsyncSessionLocal() as db:
                return await opportunities.send_digest(db, TODAY)
        return run(go())

    assert digest() == 1
    [(to, subject, body)] = sent
    assert to == reader.email and "Old news school" in body and "(1)" in subject
    sent.clear()
    assert digest() == 0 and sent == []   # nothing new: no e-mail

    _add(boss, title="Fresh fellowship")
    assert digest() == 1
    body = sent[0][2]
    new_part, soon_part = body.split("Prazos a terminar em breve:")[0], body.split("Prazos a terminar em breve:")[1]
    assert "Fresh fellowship" in new_part and "Old news school" in soon_part.split("Todas")[0]

    me.post("/opportunities/digest", data={"on": "0"})
    sent.clear()
    _add(boss, title="Third")
    assert digest() == 0 and sent == []


def test_each_reader_gets_the_fields_and_audience_they_chose(world, monkeypatch):
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "x")
    sent = {}

    async def send_email(to, subject, body, attach=None, reply_to=None):
        sent[to] = body
    monkeypatch.setattr("backend.email_utils.send_email", send_email)

    async def reset():
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Opportunity))
            for u in (await db.execute(select(User))).scalars():
                u.opportunity_digest = False
            await db.commit()
    run(reset())

    student, everyone = world.user("medstudent"), world.user("allofit")
    for u in (student, everyone):
        world.client(u).post("/opportunities/digest", data={"on": "1"})
    me = world.client(student)
    assert "Tudo: escolher áreas" in me.get("/opportunities/").text or "Everything: choose fields" in me.get("/opportunities/").text
    me.post("/opportunities/digest/choice", data={"fields": ["medical_physics", "fission", "nonsense"],
                                                  "audience": ["students"]})

    async def chosen():
        async with AsyncSessionLocal() as db:
            return await db.get(User, student.id)
    u = run(chosen())
    assert u.digest_fields == "fission,medical_physics" and u.digest_audience == "students"
    page = me.get("/opportunities/").text
    assert 'value="medical_physics" checked' in page and 'value="computing" checked' not in page

    boss = world.client(world.user("adm", admin=True))
    _add(boss, title="DG med phys school", audience=["students"], fields=["medical_physics"])
    _add(boss, title="DG fission and fusion school", audience=["students", "researchers"], fields=["fusion", "fission"])
    _add(boss, title="DG med phys call for PIs", kind="call", audience=["pis"], fields=["medical_physics"])
    _add(boss, title="DG accelerator school", audience=["students"], fields=["accelerators"])
    _add(boss, title="DG nothing said")

    async def go():
        async with AsyncSessionLocal() as db:
            return await opportunities.send_digest(db, TODAY)
    assert run(go()) == 2
    mine, all_of_it = sent[student.email], sent[everyone.email]
    for title in ("DG med phys school", "DG fission and fusion school", "DG nothing said"):
        assert title in mine
    assert "DG med phys call for PIs" not in mine and "DG accelerator school" not in mine
    assert "Só as das áreas" in mine and "Só as das áreas" not in all_of_it
    assert all(t in all_of_it for t in ("DG med phys call for PIs", "DG accelerator school", "DG nothing said"))

    # Nothing in their fields: no e-mail for them at all
    sent.clear()
    _add(boss, title="DG computing school", audience=["students"], fields=["computing"])
    assert run(go()) == 1 and student.email not in sent and "DG computing school" in sent[everyone.email]

    me.post("/opportunities/digest/choice", data={})   # nothing ticked: everything again
    assert run(chosen()).digest_fields is None and run(chosen()).digest_audience is None


def test_digest_goes_out_once_on_monday(monkeypatch):
    calls = []

    async def fake_digest(db, today=None):
        calls.append(today)
        async with AsyncSessionLocal() as other:
            o = Opportunity(title="marker", status="published", in_digest_at=datetime(2026, 12, 7, 9))
            other.add(o)
            await other.commit()
        return 0

    async def nothing(*a, **k):
        return {}
    monkeypatch.setattr(opportunities, "send_digest", fake_digest)
    monkeypatch.setattr(inbox, "check", nothing)
    monkeypatch.setattr(opportunities, "check_sources", nothing)

    async def reset():
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Opportunity))
            await db.commit()
    run(reset())
    run(opportunities.run_once(datetime(2026, 12, 6, 9)))    # Sunday
    run(opportunities.run_once(datetime(2026, 12, 7, 7)))    # Monday, too early
    run(opportunities.run_once(datetime(2026, 12, 7, 9)))    # Monday morning
    run(opportunities.run_once(datetime(2026, 12, 7, 10)))   # an hour later: already sent
    assert calls == [date(2026, 12, 7)]


# ── Duplicates ────────────────────────────────────────────────────────────────

def test_same_link_key():
    from backend.opportunities import same_link_key
    assert (same_link_key("https://www.IAEA.org/events/school-2027/?utm_source=news#apply")
            == same_link_key("http://iaea.org/events/school-2027") == "iaea.org/events/school-2027")
    assert same_link_key("https://x.org/a?id=1") != same_link_key("https://x.org/a?id=2")


def test_the_form_shows_what_is_already_here(world):
    boss, helper, student = world.user("adm", admin=True), world.user("helper"), world.user("phd")
    b = world.client(boss)
    _add(b, title="Joint ICTP-IAEA School on Nuclear Data Evaluation", organiser="IAEA",
         url="https://www.iaea.org/events/nd-school-2027", deadline="2099-01-15")
    _add(b, title="IAEA Fellowship for women in nuclear", organiser="IAEA", url="https://iaea.org/msc")

    async def pending_from_iaea():
        async with AsyncSessionLocal() as db:
            db.add(Opportunity(title="IAEA technical meeting, unreviewed", organiser="IAEA", status="pending"))
            await db.commit()
    run(pending_from_iaea())

    panel = b.get("/opportunities/similar", params={"organiser": "IAEA"}).text
    assert "O mais recente de IAEA" in panel
    assert "Nuclear Data Evaluation" in panel and "Fellowship for women" in panel
    assert "unreviewed" in panel   # reviewers see what is waiting too
    assert "unreviewed" not in world.client(student).get("/opportunities/similar", params={"organiser": "IAEA"}).text

    panel = b.get("/opportunities/similar", params={
        "title": "ICTP IAEA School on Nuclear Data Evaluation 2027", "url": "http://iaea.org/events/nd-school-2027/"}).text
    assert "A mesma ligação" in panel and "Nuclear Data Evaluation" in panel
    panel = b.get("/opportunities/similar", params={"title": "School on nuclear data evaluation (ICTP)"}).text
    assert "Títulos parecidos" in panel and "Nuclear Data Evaluation" in panel
    assert "Já no logbook" in b.get("/opportunities/new").text


def test_the_same_link_isnt_saved_twice_unless_asked(world):
    boss = world.client(world.user("adm", admin=True))
    _add(boss, title="Thin films school", url="https://www.euronanolab.eu/thin-films-2027/")
    r = _add(boss, title="Thin film school (again)", url="https://euronanolab.eu/thin-films-2027?utm_campaign=x")
    assert r.status_code == 409 and "Esta ligação já cá está: Thin films school" in r.text
    assert "guardar mesmo assim" in r.text
    r = _add(boss, title="Thin film school, second edition", url="https://euronanolab.eu/thin-films-2027", duplicate_ok="1")
    assert r.status_code == 303


def test_a_source_leaves_out_links_already_here(web, world):
    boss = world.client(world.user("adm", admin=True))
    _add(boss, title="FIB school, from the newsletter", url="https://example.org/fib")
    web["https://example.org/rss2"] = RSS
    s = _source(kind="feed", url="https://example.org/rss2", keywords="school, access")
    _check(s.id)
    assert [o.title for o in _found(s.id)] == ["Bad link school"]   # not the FIB call, already added by hand


def test_the_tabs_follow_who_you_are(world):
    """Published for everyone, Review for reviewers, Sources and Reviewers and mail for admins."""
    def main(user, path="/opportunities/"):
        return world.client(user).get(path).text.split("<main", 1)[1]
    plain = main(world.user("tabs-plain"))
    assert 'href="/admin/opportunities"' not in plain and 'aria-current="page"' not in plain   # no tabs at all
    reviewer = main(world.user("tabs-reviewer", reviews_opportunities=True))
    assert 'href="/admin/opportunities"' in reviewer and 'href="/admin/opportunities/sources"' not in reviewer
    admin = world.user("tabs-admin", admin=True)
    for path in ("/opportunities/", "/admin/opportunities", "/admin/opportunities/sources", "/admin/opportunities/people"):
        page = main(admin, path)
        assert f'<a href="{path}" aria-current="page"' in page
        assert 'href="/admin/opportunities/people"' in page

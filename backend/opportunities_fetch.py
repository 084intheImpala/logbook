"""Reading the opportunity sources (models.OpportunitySource): RSS/Atom feeds,
iCal calendars, Indico categories, the EU Funding & Tenders portal's search
(its public key, no account), a EURAXESS search (every page of its listing)
and plain web pages watched for changes.

`fetch` is synchronous (run it in a thread) and never raises: it gives what it
found and, on any failure, the error to show on the admin's sources page.
What it found is turned into pending opportunities by `opportunities.check_source`.
Everything read here is someone else's text: it is kept as plain text, and
only http(s) links are kept.
"""
import hashlib
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from html.parser import HTMLParser

log = logging.getLogger("uvicorn.error")

TIMEOUT = 20                 # seconds
MAX_BYTES = 5 * 1024 * 1024  # a page or feed bigger than this is cut off
MAX_ITEMS = 50               # newest entries taken from one source at a time
MAX_AGE_DAYS = 120           # entries dated longer ago than this are left out
USER_AGENT = "Mozilla/5.0 (compatible; lab-logbook opportunities reader)"


@dataclass
class Found:
    external_id: str
    title: str
    url: str | None = None
    description: str | None = None
    organiser: str | None = None
    location: str | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    deadline: date | None = None
    kind: str | None = None      # key of models.OPPORTUNITY_KINDS, when the source says
    dated: date | None = None    # when it was posted, to leave out old entries
    extra: dict = field(default_factory=dict)


@dataclass
class Result:
    found: list[Found]
    page_hash: str | None = None
    error: str | None = None


# ── Plain text from HTML ──────────────────────────────────────────────────────

class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "head", "svg", "template"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table", "ul", "ol"}

    def __init__(self, keep_links: bool):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0
        self.keep_links = keep_links
        self.href: str | None = None
        self.link_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag == "a" and self.keep_links:
            href = dict(attrs).get("href") or ""
            self.href = href if re.match(r"^https?://", href, re.IGNORECASE) else None
            self.link_text = []

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag == "a" and self.keep_links and self.href:
            text = " ".join("".join(self.link_text).split())
            if text and text != self.href:
                self.parts.append(f" <{self.href}>")
            self.href = None

    def handle_data(self, data):
        if self.skipping:
            return
        self.parts.append(data)
        if self.href is not None:
            self.link_text.append(data)

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self.parts).splitlines())
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_text(html: str, keep_links: bool = False) -> str:
    """The visible text of `html`; with `keep_links`, each link's address follows its text as <https://…>."""
    parser = _Text(keep_links)
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:   # malformed markup: keep what was read
        pass
    return parser.text()


def safe_url(url: str | None) -> str | None:
    url = (url or "").strip()
    return url[:1000] if re.match(r"^https?://", url, re.IGNORECASE) else None


def _short(text: str | None, n: int) -> str | None:
    text = " ".join((text or "").split())
    return (text if len(text) <= n else text[: n - 1].rstrip() + "…") or None


def _long(text: str | None, n: int = 4000) -> str | None:
    text = (text or "").strip()
    return (text if len(text) <= n else text[: n - 1].rstrip() + "…") or None


# ── Network ───────────────────────────────────────────────────────────────────

def _get(url: str, data: bytes | None = None, headers: dict | None = None) -> bytes:
    """The body at `url`; POSTed with `data` (tests replace this)."""
    request = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                     headers={"User-Agent": USER_AGENT, "Accept": "*/*"} | (headers or {}))
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return response.read(MAX_BYTES)


def _decode(data: bytes) -> str:
    for encoding in ("utf-8", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


# ── Parsers ───────────────────────────────────────────────────────────────────

def _struct_date(value) -> date | None:
    try:
        return date(*value[:3]) if value else None
    except (TypeError, ValueError):
        return None


def parse_feed(data: bytes) -> list[Found]:
    """RSS or Atom."""
    import feedparser
    parsed = feedparser.parse(data)
    if not parsed.entries and (parsed.bozo or not parsed.get("version")):
        raise ValueError(f"not a feed ({parsed.get('bozo_exception') or 'no RSS or Atom in it'})")
    found = []
    for entry in parsed.entries:
        title = _short(html_to_text(entry.get("title") or ""), 300)
        link = safe_url(entry.get("link"))
        uid = entry.get("id") or link or title
        if not title or not uid:
            continue
        summary = entry.get("summary") or ""
        if entry.get("content"):
            summary = entry["content"][0].get("value") or summary
        found.append(Found(
            external_id=str(uid)[:500], title=title, url=link,
            description=_long(html_to_text(summary)),
            organiser=_short(parsed.feed.get("title"), 200),
            dated=_struct_date(entry.get("published_parsed") or entry.get("updated_parsed"))))
    return found


def _ical_lines(text: str) -> list[str]:
    """Unfold the folded lines of an iCalendar file (RFC 5545 §3.1)."""
    lines: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def _ical_value(value: str) -> str:
    return (value.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",")
            .replace("\\;", ";").replace("\\\\", "\\"))


def _ical_date(value: str) -> date | None:
    m = re.match(r"(\d{4})(\d{2})(\d{2})", value.strip())
    try:
        return date(int(m[1]), int(m[2]), int(m[3])) if m else None
    except ValueError:
        return None


def parse_ical(data: bytes) -> list[Found]:
    """The VEVENTs of an iCalendar file."""
    text = _decode(data)
    if "BEGIN:VCALENDAR" not in text:
        raise ValueError("not an iCalendar file")
    found, event = [], None
    for line in _ical_lines(text):
        if line == "BEGIN:VEVENT":
            event = {}
        elif line == "END:VEVENT" and event is not None:
            title = _short(event.get("SUMMARY"), 300)
            uid = event.get("UID") or f"{title}|{event.get('DTSTART', '')}"
            if title:
                start, end = _ical_date(event.get("DTSTART", "")), _ical_date(event.get("DTEND", ""))
                # An all-day event's DTEND is the day after it ends
                if end and start and end > start and len(event.get("DTEND", "")) == 8:
                    end -= timedelta(days=1)
                found.append(Found(
                    external_id=uid[:500], title=title, url=safe_url(event.get("URL")),
                    description=_long(event.get("DESCRIPTION")), location=_short(event.get("LOCATION"), 200),
                    starts_on=start, ends_on=end if end != start else None, dated=start))
            event = None
        elif event is not None and ":" in line:
            name, value = line.split(":", 1)
            name = name.split(";", 1)[0].upper()
            if name not in event:
                event[name] = _ical_value(value)
    return found


def _indico_date(value) -> date | None:
    try:
        return date.fromisoformat(value["date"]) if isinstance(value, dict) else None
    except (KeyError, TypeError, ValueError):
        return None


def parse_indico(data: bytes) -> list[Found]:
    """An Indico category export (…/export/categ/<id>.json)."""
    payload = json.loads(_decode(data))
    found = []
    for event in payload.get("results") or []:
        title = _short(event.get("title"), 300)
        if not title or event.get("id") is None:
            continue
        start, end = _indico_date(event.get("startDate")), _indico_date(event.get("endDate"))
        url = event.get("url") or ""
        if url.startswith("//"):   # older Indico (ICTP) leaves the scheme out
            url = f"https:{url}"
        found.append(Found(
            external_id=f"indico:{event['id']}", title=title, url=safe_url(url),
            deadline=_indico_date(event.get("deadlineDate")),   # registration deadline, where Indico has one
            description=_long(html_to_text(event.get("description") or "")),
            location=_short(event.get("location"), 200),
            organiser=_short(event.get("category"), 200),
            starts_on=start, ends_on=end if end != start else None, dated=None))
    return found


# The EU Funding & Tenders portal: its search service, with the portal's own public
# key (in the source's address). Calls for proposals (types 1, 2, 8) that are
# forthcoming or open (statuses 31094501, 31094502), newest first.
EU_QUERY = {"query": {"bool": {"must": [{"terms": {"type": ["1", "2", "8"]}},
                                         {"terms": {"status": ["31094501", "31094502"]}}]}},
            "languages": ["en"], "sort": {"order": "DESC", "field": "startDate"}}
EU_PAGE = 50   # calls asked for per search text
EU_CASCADE_CALL = "https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/opportunities/competitive-calls-cs/"


def _eu_search(url: str, text: str) -> bytes:
    boundary = uuid.uuid4().hex
    body = b"".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="blob"\r\n'
        f"Content-Type: application/json\r\n\r\n{json.dumps(value)}\r\n".encode() for name, value in EU_QUERY.items()
    ) + f"--{boundary}--\r\n".encode()
    separator = "&" if "?" in url else "?"
    query = urllib.parse.urlencode({"text": text, "pageSize": EU_PAGE, "pageNumber": 1})
    return _get(f"{url}{separator}{query}", data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})


def _eu_date(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def parse_eu(data: bytes, today: date) -> list[Found]:
    """One answer of the portal's search."""
    payload = json.loads(_decode(data))
    if "results" not in payload:
        raise ValueError(payload.get("message") or "no results in the answer")
    found = []
    for result in payload["results"]:
        meta = result.get("metadata") or {}

        def first(key):
            value = meta.get(key)
            return (value[0] if value else None) if isinstance(value, list) else value
        identifier, title = first("identifier"), _short(first("title"), 300)
        if not identifier or not title:
            continue
        # Two-stage calls have two deadlines: the next one still to come
        deadlines = sorted(d for d in map(_eu_date, meta.get("deadlineDate") or []) if d)
        deadline = next((d for d in deadlines if d >= today), deadlines[-1] if deadlines else None)
        programme = first("callTitle")
        external_id, url = f"eu:{identifier}", first("url") or result.get("url")
        # A cascade-funding call (type 8, run by a project with EU money, e.g. FuseNet): the
        # portal gives every call of the project the project's link and identifier, and
        # its title is the programme's. The call's own page and name are its callccm2Id
        # and callTitle.
        if str(first("type")) == "8" and (call_id := first("callccm2Id")):
            external_id, url = f"{external_id}:{call_id}", f"{EU_CASCADE_CALL}{call_id}"
            title, programme = _short(programme, 300) or title, title
        found.append(Found(
            external_id=external_id[:500], title=title, url=safe_url(url),
            description=_long(f"{identifier}" + (f" — {programme}" if programme else "")),
            organiser="EU Funding & Tenders", deadline=deadline, kind="call",
            dated=_eu_date(first("startDate"))))
    return found


# A refusal or error page in place of the real one (blocked by robots.txt, a
# firewall or a captcha, the server down): it isn't a change, and its request
# ids would make every check look like one. Looked for only at the top.
ERROR_STATUS = re.compile(r"^\s*(?:error\s*)?(?:40[0-9]|429|5[0-9][0-9])\b\s*[-–—:]?\s*\S.*$",
                          re.IGNORECASE | re.MULTILINE)
ERROR_WORDS = re.compile(
    r"disallowed by robots|access denied|request (?:was )?(?:blocked|rejected)"
    r"|just a moment\.\.\.|attention required|are you a robot|verify (?:that )?you are (?:a )?human"
    r"|server (?:is )?(?:temporarily )?(?:unavailable|inaccessib)|service (?:temporarily )?unavailable",
    re.IGNORECASE)
ERROR_PAGE_TOP = 400


def error_page(text: str) -> str | None:
    """The line saying so (its status code when it gives one), when `text`, a
    page's visible text, is an error page instead of the page."""
    top = text[:ERROR_PAGE_TOP]
    if status := ERROR_STATUS.search(top):
        return status.group(0).strip()[:200]
    lines = [line.strip() for line in top.splitlines() if ERROR_WORDS.search(line)]
    return lines[0][:200] if lines else None


# EURAXESS (euraxess.ec.europa.eu): a search of its jobs and funding offers, e.g.
# /jobs/search?f[0]=offer_type:funding, read page by page (?page=1, 2…; ten offers each).
# No feed: each offer is a block of the listing's HTML (title link, funder, country
# label, "Posted on", summary, and Deadline / Research Field / Funding Programme).
EURAXESS = "https://euraxess.ec.europa.eu"
EURAXESS_MAX_PAGES = 30    # 300 offers; a search bigger than that is cut off
EURAXESS_PAUSE = 1.0       # seconds between pages, to be gentle
_MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                       "september", "october", "november", "december"), 1)}
_MONTH = "(" + "|".join(_MONTHS) + ")"


def _written_date(text: str) -> date | None:
    """The first date written out in `text`: "20 January 2027", "6th February 2026", "November 5, 2024"."""
    text = (text or "").lower()
    for pattern, order in ((rf"\b(\d{{1,2}})\s*(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH},?\s+(\d{{4}})", "dmy"),
                           (rf"\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})", "mdy")):
        m = re.search(pattern, text)
        if m:
            day, month, year = (m[1], m[2], m[3]) if order == "dmy" else (m[2], m[1], m[3])
            try:
                return date(int(year), _MONTHS[month], int(day))
            except ValueError:
                continue
    return None


def _euraxess_page(url: str, page: int) -> str:
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k != "page"]
    if page:
        query.append(("page", str(page)))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def euraxess_last_page(html: str) -> int:
    """The highest ?page= the listing's pager links to (0: one page only)."""
    return max((int(n) for n in re.findall(r"[?&](?:amp;)?page=(\d+)", html)), default=0)


def _euraxess_meta(block: str, name: str) -> str:
    m = re.search(rf'class="id-{name}\b.*?ecl-text-standard[^>]*>(.*?)</div></div>', block, re.S)
    return " ".join(html_to_text(m[1]).split()) if m else ""


def parse_euraxess(html: str, today: date) -> list[Found]:
    """The offers on one page of a EURAXESS search."""
    if "ecl-content-block__title" not in html and "euraxess" not in html.lower():
        raise ValueError("not a EURAXESS search page")
    found = []
    for block in html.split('<div class="label-thumbnail-wrapper')[1:]:
        m = re.search(r'<h3 class="ecl-content-block__title"><a\s+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        path, title = m[1], _short(html_to_text(m[2]), 300)
        if not title:
            continue
        labels = [" ".join(html_to_text(x).split()) for x in re.findall(r'class="ecl-label[^"]*"\s*>(.*?)</span>', block, re.S)]
        country = ", ".join(x for x in labels if x and x.upper() not in ("FUNDING", "JOB OFFER", "EXPIRES SOON", "HOSTING"))
        org = re.search(r'primary-meta-item"><a [^>]*>(.*?)</a>', block, re.S)
        posted = re.search(r"Posted on:\s*([^<]+)", block)
        summary = re.search(r'ecl-content-block__description">(.*?)</div>', block, re.S)
        deadline_text = _euraxess_meta(block, "Deadline")
        # Open all the time ("rolling", "any time"): no deadline, whatever dates the text also names
        always = re.search(r"any ?time|rolling|continuous|year[- ]round|all year|ongoing", deadline_text, re.I)
        deadline = None if always else _written_date(deadline_text)
        if not deadline and not always:
            # "Two calls per year"…: kept, unless all it names are past years ("June 2024")
            years = [int(y) for y in re.findall(r"\b(20\d\d)\b", deadline_text)]
            if years and max(years) < today.year:
                continue
        lines = [html_to_text(summary[1]) if summary else ""]
        if not deadline and deadline_text:
            lines.append(f"Deadline: {deadline_text}")
        for name, label in (("Research-Field", "Research field"), ("Funding-Programme", "Funding programme")):
            value = _euraxess_meta(block, name)
            value = re.sub(rf"^{label}\s*", "", value, flags=re.IGNORECASE)
            if value and not value.lower().startswith("not funded by"):
                lines.append(f"{label}: {value}")
        lines.append("From EURAXESS.")
        found.append(Found(
            external_id=f"euraxess:{path}"[:500], title=title,
            url=safe_url(urllib.parse.urljoin(EURAXESS, path)),
            description=_long("\n\n".join(x for x in lines if x)),
            organiser=_short(html_to_text(org[1]), 200) if org else None,
            location=_short(country, 200), deadline=deadline, kind="fellowship",
            dated=_written_date(posted[1]) if posted else None))
    return found


def _euraxess(url: str, today: date) -> list[Found]:
    """Every page of the search at `url`."""
    first = _decode(_get(_euraxess_page(url, 0)))
    items = parse_euraxess(first, today)
    for page in range(1, min(euraxess_last_page(first), EURAXESS_MAX_PAGES - 1) + 1):
        time.sleep(EURAXESS_PAUSE)
        items += parse_euraxess(_decode(_get(_euraxess_page(url, page))), today)
    return items


def page_hash(data: bytes) -> str:
    """A fingerprint of a page's visible text: changes in scripts and markup don't count."""
    return hashlib.sha256(html_to_text(_decode(data)).encode("utf-8")).hexdigest()


# ── One source ────────────────────────────────────────────────────────────────

def matches(item: Found, keywords: list[str]) -> bool:
    if not keywords:
        return True
    text = f"{item.title}\n{item.description or ''}".lower()
    return any(k in text for k in keywords)


def fetch(kind: str, url: str, keywords: list[str], old_hash: str | None = None,
          today: date | None = None) -> Result:
    """What the source has now: entries for feeds, calendars, Indico and the EU
    portal (newest MAX_ITEMS; still open for applications when there is a
    deadline, else events that aren't over and posts from the last
    MAX_AGE_DAYS; matching a keyword when there are any, which for the EU
    portal are what it searches for); for a page, its fingerprint, and one
    entry when it changed since `old_hash` (none the first time it is read)."""
    today = today or date.today()
    try:
        if kind == "eu":
            # The keywords are what to search for, one search each (none: every open call)
            items, seen = [], set()
            for text in keywords or ["***"]:
                for item in parse_eu(_eu_search(url, text), today):
                    if item.external_id not in seen:
                        seen.add(item.external_id)
                        items.append(item)
            keywords = []   # already searched for
            return _select(items, keywords, today)
        if kind == "euraxess":
            # The whole search, not only the newest MAX_ITEMS: the filters are in its address
            return _select(_euraxess(url, today), keywords, today, limit=EURAXESS_MAX_PAGES * 10)
        data = _get(url)
        if kind == "page":
            if refused := error_page(html_to_text(_decode(data))):
                # Keep the old fingerprint: the next good read is compared with it
                return Result([], error=f"Could not read it: {refused}")
            new_hash = page_hash(data)
            found = []
            if old_hash and new_hash != old_hash:
                found = [Found(external_id=f"page:{new_hash}", title="", url=safe_url(url))]
            return Result(found, page_hash=new_hash)
        parser = {"feed": parse_feed, "ical": parse_ical, "indico": parse_indico}[kind]
        items = parser(data)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return Result([], error=f"Could not read it: {getattr(exc, 'reason', None) or exc}")
    except Exception as exc:   # bad content: shown to the admin, never fatal
        log.info("Opportunity source %s: %s", url, exc)
        return Result([], error=f"Could not understand it: {exc}")
    return _select(items, keywords, today)


def _select(items: list[Found], keywords: list[str], today: date, limit: int = MAX_ITEMS) -> Result:
    oldest = today - timedelta(days=MAX_AGE_DAYS)

    def current(i: Found) -> bool:
        if i.deadline:   # still time to apply?
            return i.deadline >= today
        if i.external_id.startswith("euraxess:"):   # rolling: listed as long as EURAXESS lists it
            return True
        if i.ends_on or i.starts_on:   # an event: not one that is over
            return (i.ends_on or i.starts_on) >= today
        return not (i.dated and i.dated < oldest)
    items = [i for i in items if matches(i, keywords) and current(i)]
    items.sort(key=lambda i: i.dated or i.starts_on or date.min, reverse=True)
    return Result(items[:limit])

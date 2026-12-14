"""Every page's tags are balanced, so nothing spills out of <main> (dark mode only styles what's inside it)."""
from html.parser import HTMLParser

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
OPTIONAL_END = {"option", "li", "p", "tr", "td", "th", "dt", "dd"}   # HTML lets these go unclosed


class _Balance(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack, self.errors = [], []

    def handle_starttag(self, tag, attrs):
        if tag in OPTIONAL_END and self.stack and self.stack[-1] == tag:
            self.stack.pop()            # e.g. <option>a<option>b
        if tag not in VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        while self.stack and self.stack[-1] != tag and self.stack[-1] in OPTIONAL_END:
            self.stack.pop()
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"</{tag}> closes <{self.stack[-1] if self.stack else 'nothing'}> "
                               f"(open: {' > '.join(self.stack[-6:])})")
            if tag in self.stack:   # recover like a browser would
                while self.stack.pop() != tag:
                    pass
        else:
            self.stack.pop()


def _check(html):
    parser = _Balance()
    parser.feed(html)
    return parser.errors


def test_pages_with_reworked_layouts_are_balanced(world):
    admin = world.user("structure-admin", admin=True)
    world.sample(admin, label="structure-sample")
    client = world.client(admin)
    for path in ("/samples/", "/samples/?show=all", "/samples/?q=structure", "/samples/?technique=Deposition",
                 "/substrates/", "/projects/", "/admin/", "/admin/types", "/admin/equipment", "/admin/api-keys",
                 "/opportunities/", "/admin/opportunities", "/admin/opportunities/sources",
                 "/admin/opportunities/people", "/admin/suggestions", "/suggestions", "/approvals",
                 "/studies/", "/procedures/", "/calendar/", "/activity", "/attach", "/samples/import"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert _check(r.text) == [], path

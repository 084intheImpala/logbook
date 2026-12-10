"""Dark mode is the logbook's own (base.html): the browser's automatic dark mode must not darken
a light page, nor the printable ones, by halves."""
import re


def test_light_pages_opt_out_of_the_browsers_dark_mode(world):
    owner = world.user("dark-mode")
    sample = world.sample(owner)
    client = world.client(owner)
    page = client.get(f"/samples/{sample.id}").text
    assert "style.colorScheme = theme === 'dark' ? 'dark' : 'only light'" in page
    assert "root.style.colorScheme = dark ? 'dark' : 'only light'" in page   # the ☾ / ☀ toggle
    printout = client.get(f"/samples/{sample.id}/print").text
    assert re.search(r'<meta name="color-scheme" content="only light">', printout)


def test_the_sample_pages_colours_are_remapped_in_dark_mode(world):
    page = world.client(world.user("dark-mode-css")).get("/samples/").text
    for cls in ("text-emerald-800", "text-red-800", "border-emerald-200", "border-amber-100", r"hover\:bg-amber-50"):
        assert f"html.dark main .{cls}" in page, cls

"""The look's palette (tailwind.config and the dark-mode colours in base.html) stays legible: WCAG AA,
4.5:1 for normal text. Read straight from the template, so changing a shade there is checked here."""
import re
from pathlib import Path

import pytest

from backend.bookings import COLOURS

BASE = (Path(__file__).parent.parent / "frontend/templates/base.html").read_text()
WHITE, DARK_CARD, DARK_PAGE = "#ffffff", "#1a212c", "#0f141c"


def _luminance(colour: str) -> float:
    channels = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    hi, lo = sorted([_luminance(a), _luminance(b)], reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _scale(text: str) -> dict[int, str]:
    return {int(k): v for k, v in re.findall(r"(\d+): '(#[0-9a-f]{6})'", text)}


def _scales() -> dict[str, dict[int, str]]:
    """Every hue of the palette: the named constants (CYAN, MAGENTA…) and the scales written inline (blue, violet…)."""
    scales = {name.lower(): _scale(body) for name, body in re.findall(r"const (\w+) = \{([^}]*)\}", BASE)}
    colors = BASE[BASE.index("colors: {"):BASE.index("} } };")]
    scales |= {name: _scale(body) for name, body in re.findall(r"(\w+): \{\s*(50:[^}]*)\}", colors)}
    return scales


SCALES = _scales()


def test_the_palette_has_its_hues():
    assert {"blue", "gray", "violet", "cyan", "magenta", "green", "amber", "rose"} <= set(SCALES)


@pytest.mark.parametrize("hue", sorted(set(SCALES) - {"gray"}))
def test_white_text_reads_on_500_and_darker_and_the_shades_read_on_white(hue):
    for shade in (500, 600, 700, 800):
        assert contrast(WHITE, SCALES[hue][shade]) >= 4.5, f"{hue}-{shade}"


@pytest.mark.parametrize("hue", sorted(set(SCALES) - {"gray"}))
def test_badges_and_notices_read_on_their_tints(hue):
    for text, tint in ((700, 50), (700, 100), (800, 50)):
        assert contrast(SCALES[hue][text], SCALES[hue][tint]) >= 4.5, f"{hue}-{text} on {hue}-{tint}"


def test_dark_mode_text_colours_read_on_cards_and_page():
    """The colours the dark mode gives text classes (`html.dark main .text-… { color: … }`)."""
    colours = set(re.findall(r"html\.dark main [^{]*\.text-[^{]*\{ color: (#[0-9a-f]{6}); \}", BASE))
    assert len(colours) >= 8
    for colour in colours:
        if colour == "#5f6978":   # text-gray-300: the faint hint colour, on purpose
            continue
        assert contrast(colour, DARK_CARD) >= 4.5 and contrast(colour, DARK_PAGE) >= 4.5, colour


def test_the_slate_greys_used_for_text_read_on_white():
    for shade in (500, 600, 700, 800, 900):
        assert contrast(SCALES["gray"][shade], WHITE) >= 4.5, f"gray-{shade}"


def test_new_equipment_colours_carry_white_text():
    for colour in COLOURS:
        assert contrast(WHITE, colour) >= 4.5, colour

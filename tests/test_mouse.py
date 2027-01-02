"""Taps and the wheel: real mouse reports, as a terminal sends them, to the real program."""
import curses
import re

import pytest

import tw_tui
from conftest import REPO  # noqa: F401  (puts the modules on the path)
from test_tweak import includes, themes  # noqa: F401


def press(x, y, button=0):
    return b"\x1b[<%d;%d;%dM" % (button, x + 1, y + 1)


def release(x, y):
    return b"\x1b[<0;%d;%dm" % (x + 1, y + 1)


def tap(x, y):
    return press(x, y) + release(x, y)


def spot(text, name, size=(24, 120)):
    """Where name is in the last status row drawn in full."""
    return text.index(name), size[0] - 1


def urgency(box):
    return (box / ".task/config/urgency.rc").read_text()


# the Urgency tab: tabs on row 0, panels from row 3; Factors is the first subset
VALUES = 40
KEYS = "  ←→ ±1  ⇧←→ ±0.1  = type  x default  u undo  [ ] task  w write  Tab subsets  q quit"


def test_tap_a_value_then_the_keys_in_the_bar(tui, box):
    code, _ = tui([tap(VALUES, 3), tap(*spot(KEYS, "→ ±1")), tap(*spot(KEYS, "write")),
                   tap(5, 23), tap(*spot(KEYS, "quit"))])            # the first puts the message away
    assert code == 0
    assert len(re.findall("coefficient=", urgency(box))) == 1


def test_a_tap_goes_to_its_row_and_the_wheel_moves(tui, box):
    rows = []
    for moves in ([tap(VALUES, 6)], [tap(VALUES, 3), press(VALUES, 3, 65)]):
        tui([*moves, tap(*spot(KEYS, "→ ±1")), b"w", b"q"])
        rows.append(urgency(box))
        (box / ".task/config/urgency.rc").write_text("")
    assert rows[0] == rows[1] != ""             # three rows down, either way


@pytest.mark.parametrize("taps", [[tap(VALUES, 3)] * 2, [tap(VALUES, 3) * 2]])      # the second: both waiting
def test_double_tap_is_enter(tui, box, taps):
    code, _ = tui([*taps, b"\x15" + b"3.25\r", b"w", b"q"])
    assert code == 0 and "coefficient=3.25" in urgency(box)


def test_two_rows_quickly_are_no_double_tap(tui, box):
    code, _ = tui([tap(VALUES, 3) + tap(VALUES, 5), b"q"])       # a prompt would take the q
    assert code == 0


def test_tap_a_tab(tui, themes):  # noqa: F811
    x = len(" tw-tweak 1.11.4 " + " 0 Summary  " + " 1 Urgency  ") + 2
    code, out = tui([tap(x, 0), b"q"])
    assert code == 0 and "Preview" in out


def test_on_a_phone_tabs_wrap_and_the_rest_of_the_keys_are_a_tap_away(tui, box):
    size = (34, 50)
    code, out = tui([tap(45, 33), b"q"], size=size)     # the list of keys; q works in it
    assert code == 0 and "more" in out and "docs" in out and " Keys " in out and "its values" in out


def test_taps_that_waited_all_count_in_order(tui, box):
    code, _ = tui([tap(VALUES, 3) + tap(*spot(KEYS, "→ ±1")) * 2 + tap(VALUES, 5), b"q", b"w"])
    assert code == 0 and len(re.findall("coefficient=", urgency(box))) == 1


def test_a_slow_finger_in_termux_may_be_a_row_off(tui, box, monkeypatch):
    monkeypatch.setenv("TERMUX_VERSION", "0.118")
    code, _ = tui([tap(VALUES, 3), tap(VALUES, 4), b"\x15" + b"3.25\r", b"w", b"q"])
    assert code == 0 and "coefficient=3.25" in urgency(box)


def test_a_tap_elsewhere_answers_no(tui, box):
    code, _ = tui([b"\t", b"\x1bOC", b"q", tap(60, 10), b"q", tap(*spot("  1 unsaved   w write · d discard", "discard"))])
    assert code == 0 and urgency(box) == ""


def test_a_question_too_long_for_the_screen_gets_a_box(tui, box):
    code, out = tui([b"\t", b"\x1bOC", b"q", b"d"], size=(24, 50))
    assert code == 0 and "Choose" in out and urgency(box) == ""


# ── names of keys ──

def keys(text):
    return [(text[h.start:h.end].strip(), h.key) for h in tw_tui.hints(text) if h.name]


def test_hints():
    assert keys("  Enter change  q quit") == [("Enter", 10), ("change", 10), ("q", ord("q")), ("quit", ord("q"))]
    assert keys("b/B bind/unbind next") == [("b/", ord("b")), ("bind/", ord("b")), ("B", ord("B")), ("unbind next", ord("B"))]
    assert [k for _, k in keys("⇧←→ ±0.1")][::2] == [curses.KEY_SLEFT, curses.KEY_SRIGHT]
    assert keys("  switch 5 hooks off?   y yes · any other key no") == [("y", ord("y")), ("yes", ord("y"))]
    assert keys("  2 unsaved") == keys("● counts") == keys("type a name") == []


def test_color_at():
    import tweak_themes
    line = " \x1b[48;5;123m 1\x1b[0m \x1b[41m  \x1b[0m"
    assert [tweak_themes.color_at(line, x) for x in range(7)] == [None, 123, 123, None, 1, 1, None]

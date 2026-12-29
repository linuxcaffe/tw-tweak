"""The Hooks tab's overrides page: which file has the last word, and whether it should."""
import subprocess
from types import SimpleNamespace

import pytest

import tweak_hooks as th
import tweak_overrides as ov


def rc(name):
    return subprocess.run(["task", "rc.hooks=off", "_get", f"rc.{name}"], capture_output=True, text=True).stdout.strip()


@pytest.fixture
def home(box):
    config = box / ".task" / "config"
    (box / ".task" / "hooks").mkdir()
    (config / ".tw_manifest").write_text("need|1.0|~/.task/config/need.rc||\nshare|1.0|~/.task/config/share.rc||\n"
                                         "tw-tweak|1.0|~/.task/config/urgency.rc||\n")
    (config / "need.rc").write_text("span=3\nurgency.due.coefficient=16   # high\n")
    (config / "share.rc").write_text("report.mine.columns=id\nreport.mine.labels=ID\n")
    (config / "urgency.rc").write_text("urgency.due.coefficient=13\n")
    (config / "reports.rc").write_text("report.mine.columns=id,tags\nreport.mine.labels=ID\n")
    return box


def order(home, *lines):
    text = (home / ".taskrc").read_text().split("\ninclude")[0] + "\n"
    (home / ".taskrc").write_text(text + "span=2\n" + "".join(
        f"include ~/.task/config/{l}.rc\n" if not l.startswith("#") else l + "\n" for l in lines))


def screen(home):
    return th.HooksScreen(SimpleNamespace(getmaxyx=lambda: (24, 120)), home / ".task/hooks", home / ".task/scripts", home / ".taskrc",
                          home / ".task/config/included.rc")


def found(home):
    return {o.name: o for o in screen(home).overrides}


def test_an_app_after_yours_is_wrong(home):
    order(home, "reports", "urgency", "need", "share")
    o = found(home)
    assert set(o) == {"span", "urgency.due.coefficient", "report.mine.columns"}, "the same value twice is no override"
    assert all(x.wrong for x in o.values())
    for x in o.values():
        assert x.wins.value == rc(x.name), "what it says counts is what task uses"
    assert (o["span"].wins.whose, o["span"].loses[0].whose) == ("need", "")
    assert o["span"].loses[0].where.startswith("~/.taskrc:")


def test_yours_after_an_app_is_as_it_should_be(home):
    order(home, "need", "share", "reports", "urgency")
    o = found(home)
    assert [n for n, x in o.items() if x.wrong] == ["span"], ".taskrc's own line comes before the includes"
    assert o["urgency.due.coefficient"].wins.value == "13" == rc("urgency.due.coefficient")


def test_the_wrong_ones_come_first(home):
    order(home, "share", "reports", "need")
    assert [o.wrong for o in screen(home).overrides] == [True, False]


def test_below_the_yours_line_an_apps_file_counts_as_yours(home):
    order(home, "urgency", "# Yours: read last", "need")
    assert not any(o.wrong for o in screen(home).overrides)
    order(home, "urgency", "# these are not yours", "need")
    assert any(o.wrong for o in screen(home).overrides)


def test_a_theme_over_your_color(home):
    (home / ".task/config/x.theme").write_text("color.due=red\n")
    (home / ".taskrc").write_text((home / ".taskrc").read_text() + "color.due=blue\ninclude ~/.task/config/x.theme\n")
    assert found(home)["color.due"].wrong


def test_one_file_saying_it_twice_is_not_listed(home):
    order(home)
    (home / ".taskrc").write_text((home / ".taskrc").read_text() + "a=1\na=2\n")
    assert "a" not in found(home)


def test_an_include_switched_off_overrides_nothing(home):
    order(home, "urgency", "need")
    s = screen(home)
    row = next(i for i in s.includes.items if i.target.name == "need.rc")
    assert "! over 2 of yours" in s.name(row)
    s.toggle(row)
    row = next(i for i in s.includes.items if i.target.name == "need.rc")
    assert not s.beats and "over" not in s.name(row)


def test_page_starts_at_the_selected_include_and_edits_with_undo(home, monkeypatch):
    order(home, "share", "reports", "urgency", "need")
    s = screen(home)
    page = ov.OverridesPage(s, home / ".task/config/reports.rc")
    assert page.item.name == "report.mine.columns"
    s.listing, page.cursor = page, 0
    assert page.item.name == "span"
    seen = []

    def editor(scr, path, line=None):
        seen.append((path.name, line))
        path.write_text(path.read_text().replace("span=2\n", ""))
        return "vi", ""
    monkeypatch.setattr(ov, "run_editor", editor)
    before = (home / ".taskrc").read_text()
    s.handle(ord("e"))
    assert seen == [(".taskrc", before.splitlines().index("span=2") + 1)]
    assert "saved" in s.message and "span" not in [o.name for o in s.overrides]
    s.handle(ord("u"))
    assert (home / ".taskrc").read_text() == before and page.item.name == "span"


def test_an_edit_that_breaks_the_config_says_so(home, monkeypatch):
    order(home, "need")
    s = screen(home)
    s.listing = ov.OverridesPage(s)
    monkeypatch.setattr(ov, "run_editor", lambda scr, path, line=None: (
        path.write_text(path.read_text() + "include /nowhere.rc\n"), ("vi", ""))[1])
    s.handle(ord("e"))
    assert "can't read its config" in s.message


@pytest.mark.parametrize("size", [(24, 160), (24, 60), (5, 24), (2, 10)])
def test_tui(tui, home, size):
    order(home, "share", "reports", "urgency", "need")
    code, out = tui([b"o", b"j", b"G", b"g", b"r", b"\x1b", b"o", b"o", b"\t", b"o", b"q"], ["hooks"], size)
    assert code == 0
    if size == (24, 160):
        assert "! over 2 of yours" in out and "An app's file wins over yours: 2" in out


def test_nothing_overridden(tui, home):
    order(home)
    (home / ".taskrc").write_text((home / ".taskrc").read_text() + "x=1\n")
    code, out = tui([b"o", b"j", b"e", b"E", b"\x1b", b"q"], ["hooks"])
    assert code == 0 and "no file overrides another" in out


def test_long_values_start_where_they_differ():
    a, b = ov.Line("a", 0, "id,start.age,project,due", "x"), ov.Line("b", 0, "id,start.age,project,tags,due", "")
    o = ov.Override("columns", [b, a])
    assert ov.from_difference(o, 40) == {a: a.value, b: b.value}
    assert ov.from_difference(o, 20) == {a: "…project,due", b: "…project,tags,due"}
    c, d = ov.Line("a", 0, "x" * 30, ""), ov.Line("b", 0, "y" * 30, "")
    assert ov.from_difference(ov.Override("n", [c, d]), 20) == {c: c.value, d: d.value}

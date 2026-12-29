"""Symbols for columns: what is written is what Taskwarrior's report then shows."""
import ast
import curses
import subprocess
import unicodedata
from pathlib import Path

import pytest

import tweak_symbols as ts
import tw_tui
from test_reports import home, press, run, screen  # noqa: F401 (home is a fixture)

ENTER, ESC = 10, 27


@pytest.fixture
def user(home):  # noqa: F811
    """A report with the user column's symbol, and a task of someone else's."""
    rc = home / ".taskrc"
    rc.write_text(rc.read_text().replace("columns=id,project,description", "columns=id,user.indicator,description"))
    subprocess.run(["task", "add", "user:sam", "--", "dig"], check=True, capture_output=True)
    return home


def opened(monkeypatch, *typed, column=1):
    """The page for a column, with the picker's keys waiting."""
    s = screen()
    keys = [k for t in typed for k in (list(t.encode()) if isinstance(t, str) else [t])]
    s.scr.getch = lambda: keys.pop(0)
    s.scr.timeout = lambda ms: None
    monkeypatch.setattr(s, "draw", lambda: None)
    s.focus, s.at["columns"] = "columns", column
    press(s, "i")
    return s


def row(s, value):
    s.page.at = s.page.rows.index(value)


def test_a_symbol_for_one_value(user, monkeypatch):
    s = opened(monkeypatch, "ro", "bot", ENTER)
    assert s.page.rows == ["", "djp", "sam"]
    row(s, "sam")
    s.handle(ENTER)
    assert s.symbols.changes == {"uda.user.sam.indicator": "🤖"} == {**s.symbols.changes} and s.pending
    assert "rc.uda.user.sam.indicator=🤖" in s.overrides()
    s.idle()
    assert any("🤖" in l and "dig" in l for l in s.lines)
    press(s, "w")
    assert s.message == "symbols written" and not s.pending
    assert (user / ".task/config/indicators.rc").read_text().endswith("\nuda.user.sam.indicator=🤖\n")
    assert "include ~/.task/config/indicators.rc" in (user / ".taskrc").read_text()
    assert any("🤖" in l and "dig" in l for l in run("mylist"))
    assert any("🦫" in l and "wash" in l for l in run("mylist"))


def test_changed_and_removed_where_it_is_set(user, monkeypatch):
    app = user / ".task/config/app.rc"
    app.write_text("# app\nuda.user.indicator = U  # any\nuda.user.sam.indicator=S\nelse=1\n")
    with (user / ".taskrc").open("a") as f:
        f.write(f"include {app}\n")
    before = (user / ".taskrc").read_text()
    s = opened(monkeypatch, "beaver", ENTER)
    row(s, "")
    s.handle(ENTER)
    row(s, "sam")
    press(s, "x", "w")
    assert app.read_text() == "# app\nuda.user.indicator =🦫  # any\nelse=1\n"
    assert (user / ".taskrc").read_text() == before
    assert not (user / ".task/config/indicators.rc").exists()


def test_undo_and_esc_leave_nothing(user, monkeypatch):
    s = opened(monkeypatch, "robot", -1, ESC, "robot", ENTER)
    s.handle(ENTER)
    assert not s.pending and not s.symbols.trial
    s.handle(ENTER)
    assert s.pending
    press(s, "u")
    assert not s.pending
    s.handle(ESC)
    assert s.page is None


def test_taskwarriors_own_columns(user, monkeypatch):
    subprocess.run(["task", "1", "modify", "+x"], capture_output=True)
    s = opened(monkeypatch, "★", ENTER)
    s.handle(ESC)
    press(s, "a", text="tags.indicator", monkeypatch=monkeypatch)
    press(s, "i")
    assert s.page.rows == ["", "x"] and s.symbols.get("tag.indicator") == "+"
    s.handle(ENTER)
    press(s, "w")
    assert any("★" in l for l in run("mylist"))
    press(s, "x", "w")
    assert s.message == "symbols written" and s.symbols.get("tag.indicator") == "+"
    assert not any("★" in l for l in run("mylist"))


def test_a_symbol_for_a_tag(user, monkeypatch):
    for words in (["1", "modify", "+car", "+zoo"], ["add", "+old", "--", "gone"], ["+old", "done"], ["add", "+Bug", "wait:someday", "--", "later"]):
        subprocess.run(["task", "rc.confirmation=no", *words], check=True, capture_output=True)
    s = opened(monkeypatch, "car", ENTER, "lady", ENTER)
    s.handle(ESC)
    press(s, "a", text="tags.indicator", monkeypatch=monkeypatch)
    press(s, "i")
    assert s.page.rows == ["", "Bug", "car", "zoo"], "the tags of open tasks, waiting ones too"
    row(s, "car")
    s.handle(ENTER)
    assert s.symbols.changes == {"tag.car.indicator": "🚗"} and "rc.tag.car.indicator=🚗" in s.overrides()
    monkeypatch.setattr(ts, "line_edit", lambda *a: " +moth ")
    press(s, "a")
    assert s.page.rows[s.page.at] == "moth"
    s.handle(ENTER)
    monkeypatch.setattr(ts, "line_edit", lambda *a: "two tags")
    press(s, "a")
    assert s.message == "one tag at a time" and "two tags" not in s.page.rows
    press(s, "w")
    text = (user / ".task/config/indicators.rc").read_text()
    assert not s.pending and "not in effect" not in s.message and "\ntag.car.indicator=🚗\n" in text and "\ntag.moth.indicator=🐞\n" in text
    if not s.page.old_task:
        assert any("🚗+" in l for l in run("mylist"))
    s.page.reload()
    assert s.page.rows == ["", "car", "moth", "Bug", "zoo"], "those with a symbol first"
    row(s, "car")
    press(s, "x", "w")
    assert "tag.car" not in (user / ".task/config/indicators.rc").read_text()


def test_a_column_without_symbols(user, monkeypatch):
    s = opened(monkeypatch, column=2)
    assert s.page is None and "has no symbol" in s.message


def test_a_name_with_a_dash_stays_out_of_the_preview(user, monkeypatch):
    subprocess.run(["task", "add", "user:mary-ann", "--", "sing"], check=True, capture_output=True)
    s = opened(monkeypatch, "robot", ENTER)
    row(s, "mary-ann")
    s.handle(ENTER)
    assert "once it's written" in s.message
    s.idle()
    assert any("sing" in l for l in s.lines)
    press(s, "w")
    assert any("🤖" in l and "sing" in l for l in run("mylist"))


def test_another_value(user, monkeypatch):
    s = opened(monkeypatch, "robot", ENTER)
    monkeypatch.setattr(ts, "line_edit", lambda *a: "zoe")
    press(s, "a")
    assert s.page.rows[s.page.at] == "zoe"
    s.handle(ENTER)
    press(s, "w")
    assert s.symbols.saved["uda.user.zoe.indicator"] == "🤖"


def test_not_in_effect_is_said(user, monkeypatch):
    s = opened(monkeypatch, "robot", ENTER)
    rc = user / ".taskrc"
    rc.write_text(rc.read_text() + "#include ~/.task/config/indicators.rc\n")
    row(s, "sam")
    s.handle(ENTER)
    press(s, "w")
    assert "not in effect" in s.message


def test_symbols_and_a_report_written_together(user, monkeypatch):
    s = opened(monkeypatch, "robot", ENTER)
    row(s, "sam")
    s.handle(ENTER)
    s.handle(ESC)
    press(s, "x", "w")
    assert not s.pending and s.message.startswith("written to")
    text = (user / ".taskrc").read_text()
    assert "indicators.rc" in text and "reports.rc" in text
    assert "user" not in subprocess.run(["task", "_get", "rc.report.mylist.columns"], capture_output=True, text=True).stdout


def test_search():
    assert ts.search("person")[0][0] == "👤" and ts.search("money bag")[0][0] == "💰"
    assert ts.search("R")[-1] == ("R", "as typed") and ts.search("🎉") == [("🎉", "as typed")]
    assert ts.search("no such thing") == [] and ts.search("#") == [] and ts.search("\\") == []
    assert ts.search("", ["Q", "🔥"])[0][0] == "Q"
    found = [c for c, _ in ts.all_symbols()]
    assert len(found) == len(set(found)) and all(tw_tui.cells(c) in (1, 2) for c in found)
    assert all(name for _, name in ts.all_symbols())


def test_search_loosely():
    assert ts.search("grn hart")[0] == ("💚", "green heart")
    assert ts.search("car")[0][0] == "🚗" and all("car" in name for _, name in ts.search("car")[:-1])
    assert ts.search("zq") == [("zq", "as typed")], "two letters aren't enough to guess"


def test_the_same_words_as_moji():
    """moji (tw-wikitags) has a copy of HANDY's emoji: each app can be installed alone"""
    moji = Path(__file__).resolve().parents[2] / "tw-wikitags-hook/moji"
    if not moji.exists():
        pytest.skip("no tw-wikitags-hook beside this folder")
    text = moji.read_text(encoding="utf-8")
    theirs = ast.literal_eval(text.split("\nHANDY = ", 1)[1].split("\n}", 1)[0] + "}")
    assert theirs == {c: w for c, w in ts.HANDY.items() if w and unicodedata.east_asian_width(c) == "W"}


def test_where_a_report_is_set(user):
    s = screen()
    text = lambda: "".join(t for t, _ in s.header()[-1])
    assert "~/.taskrc:" in text() and "theme none" in text()
    line = (user / ".taskrc").read_text().splitlines()[s.files["mylist"][0][1]]
    assert line.startswith("report.mylist.columns")
    s.focus = "columns"
    press(s, "x", "w")
    assert "~/.task/config/reports.rc:" in text() and " over ~/.taskrc:" in text()
    s.select("ls")
    assert "built into Taskwarrior" in text()
    press(s, "e")
    assert "no file to open" in s.message
    (user / ".task/themes").mkdir()
    (user / ".task/themes/dark-a.theme").write_text("")
    (user / ".task/config/themes.rc").write_text("include ~/.task/themes/dark-a.theme\n")
    assert "theme dark-a" in text() and "its own" not in text()


@pytest.fixture(autouse=True)
def pairs(monkeypatch):
    monkeypatch.setattr(curses, "color_pair", lambda n: 0)


@pytest.mark.parametrize("size", [(24, 160), (24, 60), (6, 24)])
def test_tui(tui, user, size):
    code, out = tui([b"\t", b"j", b"i", b"\r", b"rob", b"\x1b[B", b"\x1b[C", b"\x7f", b"\r", b"j", b"x", b"u", b"\x1b", b"q", b"d"],
                    ["reports", "mylist"], size)
    assert code == 0

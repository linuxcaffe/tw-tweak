"""clog's rules in the Themes tab: which ones a report gets, and changes that keep the rest of the file."""
import pytest

import tweak_clog as tc
import tweak_themes as tt

RULES = ("# clog.rules\n#   SECTION rule /REGEX/  --> COLOR match\n\n"
         "default rule /[Uu]rgent|ASAP/              --> bold red match   # mine\n"
         "default rule /[Pp]ay/              --> rgb400 match\n"
         "#default rule /https?:[^ ]+/                --> underline match\n"
         "next    rule \"waiting for\"                 --> on color236 line\n"
         "list    rule /x/ --> suppress\n")


@pytest.fixture
def base(box, monkeypatch):
    task = box / ".task"
    (task / "config/clog.rules").write_text(RULES)
    (task / "config/clog.rc").write_text("clog=on\n#report.next.clog=off\n")
    (task / "scripts").mkdir()
    script = task / "scripts/tw-clog"
    script.write_text('#!/bin/sh\ncat\necho "RULES IN ${TW_TASK_DIR:-home}"\n'
                      'grep -v "^#" "${TW_TASK_DIR:-$HOME/.task}/config/clog.rules"\n')
    script.chmod(0o755)
    (task / "themes").mkdir()
    theme = task / "themes/aa-dark.theme"
    theme.write_text("rule.precedence.color=overdue,tagged\ncolor.overdue=red\ncolor.tagged=blue\n")
    (task / "config/themes.rc").write_text(f"include {theme}\n")
    with (box / ".taskrc").open("a") as f:
        f.write(f"include {task}/config/themes.rc\n")
    monkeypatch.setattr(tt, "TASK_DIR", task)
    monkeypatch.setattr(tt.curses, "color_pair", lambda n: 0)
    monkeypatch.setattr(tt, "TW_CLOG", script)
    monkeypatch.setattr(tt, "THEMES_RC", task / "config/themes.rc")
    monkeypatch.setattr(tt, "USER_THEMES", task / "themes")
    monkeypatch.setattr(tt, "THEME_SEARCH_PATHS", [task / "themes"])
    return task


def app(report="next"):
    a = tt.start([report])(type("Scr", (), {"getmaxyx": lambda self: (40, 170), "clear": lambda self: None})())
    a.focus = "colors"
    return a


def on(a, pattern):
    a._goto(lambda r: r[0] == "clog" and r[2].pattern == pattern)
    assert a.clog_rule().pattern == pattern
    return a


def press(a, *keys):
    for key in keys:
        a.handle(ord(key) if isinstance(key, str) else key)


def patterns(a):
    return [r[2].pattern for r in a.rows() if r[0] == "clog"]


def saved(base):
    return (base / "config/clog.rules").read_text()


def test_the_rules_of_the_report_come_last(base):
    rows = app().rows()
    at = next(i for i, r in enumerate(rows) if r[2] == "clog, on top of any theme")
    assert [r[0] for r in rows[at + 1:]] == ["clog"] * 3 + ["section", "clog"]
    assert patterns(app("list")) == ["/[Uu]rgent|ASAP/", "/[Pp]ay/", "/https?:[^ ]+/", "/x/"]
    assert [r[2].on for r in rows if r[0] == "clog"] == [True, True, False, True]


@pytest.mark.parametrize("rc,local,want", [
    ("clog=on", "", ["default", "next"]), ("clog=off", "", None), ("", "", ["default", "next"]),
    ("clog=off\nreport.next.clog=on", "", ["default", "next"]), ("report.next.clog=off # no", "", None),
    ("report.next.clog=a,b", "", ["default", "a", "b"]), ("clog=on", "clog=off", None),
    ("report.list.clog=off", "", ["default", "next"])])
def test_the_switches_are_read_as_tw_clog_does(base, rc, local, want):
    (base / "config/clog.rc").write_text(rc + "\n")
    (base / "local.rc").write_text(local + "\n")
    assert tc.report_sections(base, "next")[0] == want


def test_switched_off_reports_say_so(base):
    (base / "config/clog.rc").write_text("report.next.clog=off\n")
    a = app()
    assert not patterns(a) and a.rows()[-1][2] == "clog: off for next (clog.rc)"
    press(a, "a")
    assert "clog is off for next" in a.message and not a.pending


def test_one_change_leaves_the_rest_of_the_file(base, monkeypatch):
    monkeypatch.setattr(tt, "color_picker_popup", lambda *args: "bold blue")
    a = on(app(), "/[Uu]rgent|ASAP/")
    press(a, 10)
    assert saved(base) == RULES and a.pending == ["clog.rules"]
    press(a, "w")
    assert saved(base) == RULES.replace("bold red match   # mine", "bold blue match   # mine") and not a.pending


def test_off_on_section_action_order_remove_undo(base):
    a = on(app(), "/[Pp]ay/")
    press(a, " ")
    assert "\n#default rule /[Pp]ay/ " in a.clogs.text
    press(a, " ", "m")
    assert "/[Pp]ay/              --> rgb400 line\n" in a.clogs.text
    press(a, "u", "s")
    assert "\nnext rule /[Pp]ay/ " in a.clogs.text and a.clog_rule().pattern == "/[Pp]ay/"
    press(a, "u", "K")
    assert patterns(a)[:2] == ["/[Pp]ay/", "/[Uu]rgent|ASAP/"]
    press(a, "K")
    assert "already first" in a.message
    press(a, "x")
    assert "/[Pp]ay/" not in patterns(a)
    for _ in range(5):
        press(a, "u")
    assert a.clogs.text == RULES and not a.pending and saved(base) == RULES


def test_adding_a_rule(base, monkeypatch):
    monkeypatch.setattr(tt, "line_edit", lambda *args, **k: "call Bob")
    a = app()
    a.crow = 1
    press(a, "a", "w")
    assert a.clog_rule().pattern == '"call Bob"'
    lines = saved(base).splitlines()
    assert lines[lines.index('default rule "call Bob" --> bold red match') - 1].startswith("#default rule /https")


def test_the_first_rule_of_all(base, monkeypatch):
    (base / "config/clog.rules").unlink()
    monkeypatch.setattr(tt, "line_edit", lambda *args, **k: "/a+/")
    a = app()
    assert a.rows()[-1][0] == "noclog"
    press(a, "a", "w")
    assert saved(base) == tc.HEADER + "default rule /a+/ --> bold red match\n"


@pytest.mark.parametrize("typed", ["a # b", "/a/b/", "", None, pytest.param(
    "/a(/", marks=pytest.mark.skipif(not tc.find_clog(), reason="needs clog"))])
def test_patterns_clog_cannot_read_are_refused(base, monkeypatch, typed):
    monkeypatch.setattr(tt, "line_edit", lambda *args, **k: typed)
    a = on(app(), "/[Pp]ay/")
    press(a, "=")
    assert not a.pending and "not changed" in a.message
    press(a, "a")
    assert not a.pending and not a.clogs.undo


def test_text_with_quotes_becomes_a_regex(base):
    assert tc.quoted('say "hi"? a/b') == r'/say "hi"\? a\/b/'
    assert not tc.problem(tc.new_line("x", tc.quoted('say "hi"? a/b'), "red", "match"))
    assert (tc.quoted("a.b"), tc.quoted("/a.b/"), tc.quoted('"x"')) == ('"a.b"', "/a.b/", '"x"')


def test_the_preview_uses_unsaved_rules_and_writes_nothing(base):
    a = on(app(), "/[Pp]ay/")
    L = a.layout(40, 170, 4)
    assert "RULES IN home" in a.preview_lines(L)
    press(a, "x")
    text = "\n".join(a.preview_lines(L))
    assert "RULES IN /" in text and "[Uu]rgent" in text and "[Pp]ay" not in text
    assert saved(base) == RULES


def test_a_file_changed_meanwhile_is_not_written_over(base):
    a = on(app(), "/[Pp]ay/")
    press(a, " ")
    (base / "config/clog.rules").write_text("default rule /new/ --> red match\n")
    press(a, "w")
    assert "has changed since" in a.message and saved(base) == "default rule /new/ --> red match\n"


def test_precedence_and_rules_are_written_together(base):
    a = on(app(), "/[Pp]ay/")
    press(a, " ")
    a.crow = 1
    press(a, "J")
    assert len(a.pending) == 2
    press(a, "w")
    assert not a.pending and "clog.rules written" in a.message
    assert (base / "themes/aa-dark.theme").read_text().startswith("rule.precedence.color=tagged,overdue")


def test_quitting_asks_about_the_rules(tui, base):
    keys = [b"\t", b"G", b"x", b"q"]                # the last rule: next's own
    code, out = tui([*keys, b"n", b"q", b"d"], ["themes"], size=(40, 170))
    assert code == 0 and "unsaved: clog.rules" in out and saved(base) == RULES
    code, _ = tui([*keys, b"w"], ["themes"], size=(40, 170))
    assert code == 0 and "waiting for" not in saved(base)

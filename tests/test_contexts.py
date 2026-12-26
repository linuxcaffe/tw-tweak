"""The Contexts tab: each change goes to the file that defines the context, and task then uses it."""
import subprocess

import pytest

import tweak_contexts as tc

KEPT = ("# Settings\nneed.span=3\n\n# Context definition (auto-maintained by hooks)\n"
        "# How it is made\ncontext.need.read=priority:H or +urgent\nneed.more=1\n")


@pytest.fixture
def home(box, monkeypatch):
    monkeypatch.setattr(tc, "TASK_DIR", box / ".task")
    monkeypatch.setattr(tc, "THEMES_RC", box / ".task/config/themes.rc")
    monkeypatch.setattr(tc, "find_tw", lambda base: box / "no-tw")
    config = box / ".task/config"
    (config / "need.rc").write_text(KEPT)
    (config / "work.rc").write_text("context.work.read=project:work or +office\n")
    (box / ".task/local.rc").write_text("")
    with (box / ".taskrc").open("a") as f:
        f.write("# Contexts ====\n\ncontext.home.read=project:home\n"
                f"include {config}/need.rc\ninclude {config}/work.rc\ninclude {box}/.task/local.rc\n")
    for args in (["project:home", "--", "wash up"], ["project:work", "--", "write it"], ["+office", "--", "tidy"]):
        subprocess.run(["task", "add", *args], check=True, capture_output=True)
    subprocess.run(["task", "count"], capture_output=True)       # makes completed.data
    return box


def screen(name=None):
    return tc.start([name] if name else [])(type("Scr", (), {"getmaxyx": lambda self: (40, 160)})())


def press(s, *keys, text=(), monkeypatch=None):
    answers = iter([text] if isinstance(text, str) else text)
    if text != ():
        monkeypatch.setattr(tc, "line_edit", lambda *a, **k: next(answers))
    for key in keys:
        s.handle(ord(key) if isinstance(key, str) else key)


def tree(home):
    return {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}


def test_counts_and_sources(home):
    s = screen("work")
    assert s.names == ["home", "need", "work"]
    while s.idle_due():
        s.idle()
    assert [s.counts[s.fields(n)["read"]] for n in s.names] == [1, 0, 2]
    assert [s.file(n) for n in s.names] == [".taskrc", "need.rc", "work.rc"]
    assert s.source_lines("work") == ["~/.task/config/work.rc, line 1"]
    assert [s.kept(n) for n in s.names] == [False, True, False]


def test_looking_changes_nothing(home):
    before = tree(home)
    s = screen("home")
    while s.idle_due():
        s.idle()
    assert any("wash up" in l for l in s.lines) and not any("tidy" in l for l in s.lines)
    now = tree(home)
    assert not {str(p.relative_to(home)): (before.get(p), now.get(p)) for p in {*now, *before} if now.get(p) != before.get(p)}


def test_a_filter_is_written_where_it_is_defined(home, monkeypatch):
    rc, s = (home / ".taskrc").read_text(), screen("work")
    press(s, "\t", "=", text=r"description.has:'\bwrite\b'", monkeypatch=monkeypatch)
    assert (home / ".task/config/work.rc").read_text() == "context.work.read=project:work or +office\n"
    press(s, "w")
    assert (home / ".task/config/work.rc").read_text() == "context.work.read=description.has:'\\\\bwrite\\\\b'\n"
    assert (home / ".taskrc").read_text() == rc and s.message == "written to ~/.task/config/work.rc"
    out = subprocess.run(["task", "rc.context=work", "status:pending", "count"], capture_output=True, text=True)
    assert out.stdout.strip() == "1"


def test_a_new_context_goes_with_the_others_in_taskrc(home, monkeypatch):
    s = screen()
    press(s, "n", text=("office", "+office"), monkeypatch=monkeypatch)
    assert s.name == "office" and "office" not in tc.read_settings()[0]
    press(s, "w")
    assert "context.home.read=project:home\ncontext.office.read=+office\ninclude" in (home / ".taskrc").read_text()


def test_the_first_context_goes_before_local_rc(home):
    lines = ["a=b\n", f"include {home}/.task/local.rc\n"]
    assert tc.new_line_at(lines, "x", home / ".taskrc") == 1


@pytest.mark.parametrize("name", ["none", "cmx", "a.b", "home", "a b"])
def test_names_that_cannot_be(home, monkeypatch, name):
    s = screen()
    press(s, "n", text=name, monkeypatch=monkeypatch)
    assert not s.pending and s.message


@pytest.mark.parametrize("bad", ["project:home or", "( +a", "+a # b", ""])
def test_a_filter_task_cannot_use_is_refused(home, monkeypatch, bad):
    s = screen("home")
    press(s, "\t", "=", text=bad, monkeypatch=monkeypatch)
    assert not s.pending and "not changed" in s.message


def test_defaults_are_suggested_and_work(home, monkeypatch):
    s = screen("home")
    assert tc.suggest_defaults("project:home and +x", s.columns) == "project:home +x"
    assert not any(tc.suggest_defaults(f, s.columns) for f in
                   ("project:a or project:b", "( project:a )", "-x", "project.not:a", "+ACTIVE", "status:pending"))
    press(s, "\t", "j", "=", text="project:home", monkeypatch=monkeypatch)
    press(s, "w")
    assert "context.home.read=project:home\ncontext.home.write=project:home\n" in (home / ".taskrc").read_text()
    subprocess.run(["task", "rc.context=home", "add", "sweep"], check=True, capture_output=True)
    assert subprocess.run(["task", "project:home", "count"], capture_output=True, text=True).stdout.strip() == "2"
    press(s, "=", text="", monkeypatch=monkeypatch)
    press(s, "w")
    assert "context.home.write" not in (home / ".taskrc").read_text()


@pytest.mark.parametrize("bad", ["urgent stuff", "nope:x", "+a or +b", "status:done", "'open"])
def test_defaults_that_would_go_wrong_are_refused(home, monkeypatch, bad):
    s = screen("home")
    press(s, "\t", "j", "=", text=bad, monkeypatch=monkeypatch)
    assert not s.pending and "not changed" in s.message


def test_what_a_hook_keeps_is_not_edited(home, monkeypatch):
    s = screen("need")
    press(s, "\t", "=", text="+x", monkeypatch=monkeypatch)
    assert not s.pending and "a hook keeps need" in s.message
    press(s, "x")
    assert not s.pending and "a hook keeps need" in s.message
    press(s, "j", "=", text="priority:H", monkeypatch=monkeypatch)       # its defaults are ours
    press(s, "w")
    assert (home / ".task/config/need.rc").read_text() == KEPT
    assert "context.need.write=priority:H\n" in (home / ".taskrc").read_text()


def test_removing_and_undoing(home):
    s = screen("work")
    press(s, "x")
    assert s.going("work")
    press(s, "u")
    assert not s.pending
    press(s, "x", "w")
    assert s.names == ["home", "need"] and (home / ".task/config/work.rc").read_text() == ""


def test_a_link_stays_a_link(home, monkeypatch):
    rc, real = home / ".taskrc", home / ".task/.taskrc"
    rc.rename(real)
    rc.symlink_to(".task/.taskrc")
    s = screen("home")
    press(s, "\t", "=", text="project:home +x", monkeypatch=monkeypatch)
    press(s, "w")
    assert rc.is_symlink() and "context.home.read=project:home +x\n" in real.read_text()
    assert s.message == "written to ~/.taskrc"


def test_of_two_definitions_the_last_counts(home, monkeypatch):
    (home / ".task/local.rc").write_text("context.home.read=project:garden\n")
    s = screen("home")
    assert s.file("home") == "local.rc" and s.source_lines("home")[-1].startswith("overrides ~/.taskrc:")
    press(s, "\t", "=", text="project:shed", monkeypatch=monkeypatch)
    press(s, "w")
    assert (home / ".task/local.rc").read_text() == "context.home.read=project:shed\n"
    assert "context.home.read=project:home\n" in (home / ".taskrc").read_text()


def test_space_without_tw_and_an_active_context_stays(home):
    s = screen("home")
    press(s, " ")
    assert s.on == ["home"] and tc.read_settings()[1] == "home", s.message
    press(s, "x")
    assert not s.pending and "active" in s.message
    press(s, "j", "j", " ")
    assert s.on == ["work"]
    press(s, " ")
    assert s.on == []


def test_a_set_is_tws_and_is_rebuilt(home, monkeypatch):
    log, tw = home / "log", home / "tw"
    tw.write_text(f'#!/bin/sh\necho "$@" >> {log}\nrm -f {home}/.task/config/.cmx_stale\n')
    tw.chmod(0o755)
    monkeypatch.setattr(tc, "find_tw", lambda base: tw)
    with (home / ".taskrc").open("a") as f:
        f.write("cmx.contexts=home,work\ncontext.cmx.read=x\ncontext.cmx:home,work.read=project:home\n"
                "context=cmx:home,work\n")
    s = screen()
    assert s.on == ["home", "work"] and s.names == ["home", "need", "work"]
    press(s, " ")
    assert log.read_text() == "@- home\n"
    press(s, "\t", "=", text="+x", monkeypatch=monkeypatch)
    press(s, "w")
    assert log.read_text() == "@- home\n@\n" and s.message.endswith("the set is rebuilt")


def test_in_the_app(tui, home):
    code, out = tui([b"x", b"q", b"n", b"4", b"5", b"q", b"d"], ["contexts", "work"])
    assert code == 0 and "work.rc" in out
    assert "context.work" in (home / ".task/config/work.rc").read_text()
    typed = [c.encode() for c in "shed\rproject:shed\r"]
    code, _ = tui([b"n", *typed, b"w", b"q"], ["contexts"])
    assert code == 0 and "context.shed.read=project:shed\n" in (home / ".taskrc").read_text()
    code, out = tui([], ["contexts", "nope"])
    assert code == 1 and "no context 'nope'" in out

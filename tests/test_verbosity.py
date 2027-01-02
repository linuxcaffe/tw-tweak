"""The Hooks tab's Verbosity list: its rules are the real task's, and what it writes is what task then does."""
import os
import subprocess
from types import SimpleNamespace

import pytest

import tweak_hooks as th
import tweak_verbosity as tv


def task(*args):
    r = subprocess.run(["task", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return r.stdout + r.stderr


@pytest.fixture
def home(box):
    (box / ".task" / "hooks").mkdir()
    return box


def rc(home, *lines):
    (home / ".taskrc").write_text("\n".join((f"data.location={home}/.task", "hooks=off", "confirmation=no", *lines)) + "\n")


def screen(home, width=160):
    s = th.HooksScreen(SimpleNamespace(getmaxyx=lambda: (24, width)), home / ".task/hooks", home / ".task/scripts",
                       home / ".taskrc", home / ".task/config/included.rc")
    s.top, s.focus = 3, s.verbosity
    return s


def press(s, name):
    s.verbosity.cursor = tv.ORDER.index(name)
    s.handle(ord(" "))


def said(value):
    """Which words print something with this setting, by what the real task answers."""
    out = task(f"rc.verbose={value}", "add", "one", "+next", "project:home")
    listed = task(f"rc.verbose={value}", "rc.context.w.read=project:home", "rc.context=w", "rc.color=off", "next")
    bare = task(f"rc.verbose={value}", "rc.default.command=", "1")
    marks = {"label": "Description" in listed, "affected": "1 task\n" in listed or "1 task," in listed,
             "new-id": "Created task 1." in out, "new-uuid": "Created task " in out and "Created task 1." not in out,
             "project": "0% complete" in out, "special": "special tag will boost" in out,
             "context": "Context 'w' set" in listed, "filter": "Filter: (" in listed,
             "default": "assuming 'information'" in bare, "override": "Configuration override" in listed}
    task("rc.verbose=nothing", "rc.bulk=0", "1", "delete")
    task("rc.verbose=nothing", "rc.gc=on", "list")
    return {name for name, there in marks.items() if there}


MEASURED = {"label", "affected", "new-id", "new-uuid", "project", "special", "context", "filter", "default", "override"}


@pytest.mark.parametrize("value", [
    *sorted(MEASURED), "filter,footnote", "context,project", "on", "YES", "off", "0", "nothing", "zebra,project",
    "affected, project", "project,zebra", "",
    "affected,blank,context,edit,header,footnote,label,new-id,project,special,sync,override,recur"])
def test_the_rules_are_tasks(home, value):
    rc(home)
    rows = tv.Verbosity([(home, 0, [f"verbose={value}"])]).rows
    want = {row.name for row in rows if row.on and not row.shut} & MEASURED
    if "new-uuid" in want:
        want.discard("new-id")              # the one shows instead of the other
    assert said(value) == want


def test_every_word_of_task_is_listed(home):
    rc(home)
    assert tv.STANDARD == tv.read_words(task("_get", "rc.verbose").splitlines()[0])
    assert len(set(tv.ORDER)) == 16 and tv.read_words("on") == set(tv.ORDER)


def test_switching_one_off_keeps_the_rest_and_the_comment(home):
    rc(home, "verbose=label,affected,override   # mine")
    s = screen(home)
    press(s, "override")
    assert "\nverbose=label,affected   # mine\n" in (home / ".taskrc").read_text()
    assert "override" not in task("rc.color=off", "_get", "rc.verbose")
    s.handle(ord("u"))
    assert "\nverbose=label,affected,override   # mine\n" in (home / ".taskrc").read_text()


def test_without_a_line_it_is_written_before_local_rc(home):
    (home / ".task/local.rc").write_text("")
    rc(home, "include ~/.task/local.rc")
    s = screen(home)
    assert s.verbose.where == "Taskwarrior's default" and s.verbose.words == tv.STANDARD
    press(s, "override")
    lines = (home / ".taskrc").read_text().splitlines()
    assert lines[-2].startswith("verbose=") and lines[-1] == "include ~/.task/local.rc"
    assert tv.read_words(task("_get", "rc.verbose").split()[0]) == tv.STANDARD - {"override"}


def test_the_line_that_counts_is_the_one_changed(home):
    (home / ".task/local.rc").write_text("verbose=label\n")
    rc(home, "verbose=nothing", "include ~/.task/local.rc")
    press(screen(home), "blank")
    assert (home / ".task/local.rc").read_text() == "verbose=label,blank\n"
    assert "verbose=nothing\n" in (home / ".taskrc").read_text()


def test_an_apps_line_is_left_alone(home):
    (home / ".task/config/.tw_manifest").write_text("share|1.0|~/.task/config/share.rc||\n")
    (home / ".task/config/share.rc").write_text("verbose=label\n")
    rc(home, "include ~/.task/config/share.rc")
    s = screen(home)
    assert s.verbose.whose == "share"
    press(s, "blank")
    assert (home / ".task/config/share.rc").read_text() == "verbose=label\n"
    assert task("_get", "rc.verbose").split()[0] == "label,blank"


def test_the_gates(home):
    rc(home, "verbose=affected,footnote,filter")
    s = screen(home)
    press(s, "footnote")
    assert "stays on for affected" in s.message and "footnote" in s.verbose.words
    press(s, "affected")
    press(s, "footnote")
    assert s.verbose.words == {"filter"} and next(r for r in s.verbosity.rows if r.name == "filter").shut == "footnote"
    press(s, "context")
    assert "prints nothing while footnote is off" in s.message


def test_the_presets(home):
    rc(home, "verbose=label")
    s = screen(home)
    for key, value in (("e", "on"), ("d", "nothing")):
        s.handle(ord(key))
        assert f"\nverbose={value}\n" in (home / ".taskrc").read_text()
    s.handle(ord("s"))
    assert s.verbose.words == tv.STANDARD
    s.handle(ord("s"))
    assert "already" in s.message


def test_a_file_changed_meanwhile_is_not_overwritten(home):
    rc(home, "verbose=label")
    s = screen(home)
    rc(home, "verbose=label,blank")
    press(s, "edit")
    assert "has changed" in s.message and "verbose=label,blank\n" in (home / ".taskrc").read_text()


def test_a_symlinked_taskrc_stays_a_link(home):
    rc(home, "verbose=label")
    (home / ".taskrc").rename(home / ".task/.taskrc")
    (home / ".taskrc").symlink_to(".task/.taskrc")
    press(screen(home), "blank")
    assert os.readlink(home / ".taskrc") == ".task/.taskrc" and "verbose=label,blank\n" in (home / ".task/.taskrc").read_text()


@pytest.mark.parametrize("width", [60, 97, 98, 129, 130, 200])
def test_the_focused_list_always_shows_and_fits(home, width):
    rc(home)
    s = screen(home, width)
    for s.focus in s.panels:
        shown = s.layout(width)
        assert s.focus in [p for p, _, _ in shown] and max(x + w for _, x, w in shown) <= width - 1
        assert min(w for _, _, w in shown) >= 25
    shown = {p: w for p, _, w in s.layout(width)}
    if s.verbosity in shown and s.hooks in shown:
        assert all(len(s.name(i)) + 3 < shown[s.includes] for i in s.includes.items), "all four: no include is cut"


@pytest.mark.parametrize("size", [(24, 60), (24, 110), (30, 170)])
def test_on_screen(tui, home, size):
    rc(home, "verbose=label,override")
    code, out = tui([b"v", b"G", b"k", b"k", b" ", b"q"], ["hooks"], size)
    assert code == 0 and "Verbosity" in out and "Configuration override" in out
    assert "verbose=label\n" in (home / ".taskrc").read_text()

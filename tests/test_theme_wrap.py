"""theme-wrap: a report's own theme, through a copy of the taskrc that only that command reads."""
import json
import os
import subprocess
import sys

import pytest

from conftest import REPO

ERR = [""]          # what the last wrap() said


@pytest.fixture
def home(box, monkeypatch):
    themes, config = box / ".task/themes", box / ".task/config"
    themes.mkdir()
    (themes / "one.theme").write_text("color.overdue=red\ncolor.due=blue\n")
    (themes / "two.theme").write_text("color.overdue=green\n")
    (config / "themes.rc").write_text(
        "report.list.theme=two\nreport.next.theme=one\nreport.calendar.theme=two\nreport.bad.theme=gone\n"
        "include ~/.task/themes/one.theme\n#include ~/.task/themes/two.theme\n")
    (config / "included.rc").write_text("include themes.rc\ninclude late.rc\n")     # relative to its folder
    (config / "late.rc").write_text("color.tagged=yellow\nverbose=label,header,override\n")
    (box / ".taskrc").write_text(f"data.location={box}/.task\nhooks=off\nconfirmation=no\n"
                                 "include ~/.task/config/included.rc\ncolor.active=cyan\n")
    (box / "run").mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(box / "run"))
    return box


def wrap(home, *args, phase="pre", report="", **env):
    """Run it as tw does; return the TASKRC it asks for, or None."""
    out = home / "out"
    out.write_text("")
    env = dict(os.environ, TW_PRE_EXEC_PHASE=phase, TW_PRE_EXEC_OUT=str(out), TW_REPORT=report,
               TW_TASK_ARGS=json.dumps(args), **env)
    r = subprocess.run([sys.executable, str(REPO / "theme-wrap.py")], env=env, capture_output=True, text=True)
    assert r.returncode == 0 and not r.stdout
    ERR[:] = [r.stderr]
    return out.read_text().strip().partition("TASKRC=")[2] or None


def get(rc, name):
    return subprocess.run(["task", "_get", f"rc.{name}"], env=dict(os.environ, TASKRC=str(rc)),
                          capture_output=True, text=True).stdout.strip()


def tree(home):
    return {p: p.read_bytes() for p in home.rglob("*") if p.is_file() and "run" not in p.parts and p.name != "out"}


@pytest.mark.parametrize("args,report", [(["list"], "list"), (["calendar"], ""), (["ls"], "list")])
def test_the_theme_and_all_the_rest(home, args, report):
    before = tree(home)
    rc = wrap(home, *args, report=report)
    default = get(home / ".taskrc", "color.due.today")
    assert get(rc, "color.overdue") == "green" and get(rc, "color.due") != "blue"      # nothing left of one.theme
    assert get(rc, "color.tagged") == "yellow" and get(rc, "color.active") == "cyan"
    assert get(rc, "color.due.today") == default and get(rc, "data.location") == f"{home}/.task"
    assert get(home / ".taskrc", "color.overdue") == "red" and tree(home) == before


def test_settings_after_the_theme_keep_the_last_word(home):
    with (home / ".task/config/late.rc").open("a") as f:
        f.write("color.overdue=white\n")
    assert get(wrap(home, "list"), "color.overdue") == "white"


def test_task_does_not_mention_the_copy(home):
    rc = wrap(home, "list")
    subprocess.run(["task", "add", "x"], check=True, capture_output=True)
    run = lambda rc: subprocess.run(["task", "list"], env=dict(os.environ, TASKRC=str(rc)), capture_output=True, text=True)
    assert "TASKRC override" in run(home / ".taskrc").stderr
    r = run(rc)
    assert "TASKRC" not in r.stderr + r.stdout and "Description" in r.stdout


@pytest.mark.parametrize("args,report", [(["next"], "next"), (["bad"], "bad"), (["all"], "all"), (["add", "x"], "")])
def test_nothing_to_do(home, args, report):
    assert wrap(home, *args, report=report) is None and not ERR[0] and not list((home / "run").iterdir())


def test_only_before_task_and_only_when_asked(home):
    assert wrap(home, "list", phase="post") is None
    env = {k: v for k, v in os.environ.items() if k != "TW_PRE_EXEC_OUT"}
    r = subprocess.run([sys.executable, str(REPO / "theme-wrap.py")], capture_output=True, text=True,
                       env=dict(env, TW_PRE_EXEC_PHASE="pre", TW_REPORT="list"))
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


def test_a_taskrc_without_themes_rc(home):
    (home / ".taskrc").write_text(f"data.location={home}/.task\n")
    assert wrap(home, "list") is None


def test_a_loop_of_includes_ends(home):
    with (home / ".task/config/late.rc").open("a") as f:
        f.write("include included.rc\n")
    assert wrap(home, "list") or not ERR[0]


def test_the_copies_are_private_and_few(home):
    first = wrap(home, "list")
    old = os.path.join(os.path.dirname(first), "0ld.rc")
    open(old, "w").close()
    os.utime(old, (0, 0))
    assert wrap(home, "calendar") == first and os.listdir(os.path.dirname(first)) == [os.path.basename(first)]
    assert os.stat(first).st_mode & 0o77 == 0 and os.stat(os.path.dirname(first)).st_mode & 0o77 == 0


def test_not_in_a_folder_others_can_write(home):
    folder = home / f"run/tw-theme-{os.getuid()}"
    folder.mkdir()
    folder.chmod(0o777)
    assert wrap(home, "list") is None and "private" in ERR[0]


@pytest.mark.parametrize("theme,overdue,due", [("two", "green", None), ("one", "red", "blue")])
def test_a_preview_shows_only_its_own_theme(home, monkeypatch, theme, overdue, due):
    """themes.rc is often included from included.rc: the default theme (one) must not show through another."""
    import tweak_themes
    monkeypatch.setattr(tweak_themes, "THEMES_RC", home / ".task/config/themes.rc")
    default = get(os.devnull, "color.due")
    rc = tweak_themes._make_preview_rc(home / ".taskrc", home / f".task/themes/{theme}.theme")
    try:
        assert (get(rc, "color.overdue"), get(rc, "color.due")) == (overdue, due or default)
        assert get(rc, "color.tagged") == "yellow" and get(rc, "color.active") == "cyan"        # and all the rest
    finally:
        os.unlink(rc)


def test_a_preview_without_themes_rc(home, monkeypatch):
    """A .taskrc that includes a theme itself, from before themes.rc."""
    import tweak_themes
    monkeypatch.setattr(tweak_themes, "THEMES_RC", home / "none.rc")
    (home / ".taskrc").write_text(f"data.location={home}/.task\ninclude {home}/.task/themes/one.theme\ncolor.active=cyan\n")
    rc = tweak_themes._make_preview_rc(home / ".taskrc", home / ".task/themes/two.theme")
    try:
        assert get(rc, "color.overdue") == "green" and get(rc, "color.due") != "blue" and get(rc, "color.active") == "cyan"
    finally:
        os.unlink(rc)

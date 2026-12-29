"""The Hooks tab: what it switches really changes what Taskwarrior does, and undo restores it."""
import os
import subprocess

import pytest

import tweak_hooks as th

HOOK = "#!/bin/sh\nread line\necho \"$line\" | sed 's/\"description\":\"/&hooked /'\n"


@pytest.fixture
def home(box):
    task = box / ".task"
    (task / "hooks").mkdir()
    (task / "scripts").mkdir()
    with (box / ".taskrc").open("a") as f:
        f.write("hooks=on\n")
    return box


def hook(home, name, text=HOOK, mode=0o755, folder=".task/hooks"):
    path = home / folder / name
    path.write_text(text)
    path.chmod(mode)
    return path


def screen(home):
    s = th.start([])(type("Scr", (), {"getmaxyx": lambda self: (24, 160), "clear": lambda self: None})())
    s.top = 3
    return s


def select(s, panel, name):
    s.focus = panel
    panel.cursor = next(i for i, r in enumerate(panel.rows)
                        if not isinstance(r, str) and name in (getattr(r, "name", None) or r.target.name))
    return panel.item


def described(text):
    subprocess.run(["task", "add", "--", text], check=True, capture_output=True)
    return subprocess.run(["task", "rc.hooks=off", "_get", "1.description"], capture_output=True,
                          text=True).stdout.strip()


def test_switching_a_hook_off_stops_it(home):
    hook(home, "on-add_x.sh")
    s = screen(home)
    select(s, s.hooks, "on-add_x.sh")
    s.toggle()
    assert described("a") == "a"
    s.undo_last()
    subprocess.run(["task", "rc.hooks=off", "1", "delete"], check=True, capture_output=True)
    subprocess.run(["task", "rc.hooks=off", "1", "purge"], capture_output=True)
    subprocess.run(["task", "rc.hooks=off", "list"], capture_output=True)
    assert described("b") == "hooked b"


def test_order_and_what_is_not_a_hook(home):
    for name in ("on-exit_a", "on-add_b", "on-launch_c", "lib.py", "on-modify_d"):
        hook(home, name)
    (home / ".task/hooks/notes.md").write_text("")
    (home / ".task/hooks/sub").mkdir()
    s = screen(home)
    assert [getattr(r, "name", r) for r in s.hooks.rows] == [
        "on-launch", "on-launch_c", "on-add", "on-add_b", "on-modify", "on-modify_d",
        "on-exit", "on-exit_a", th.OTHER, "lib.py"]
    assert s.title(s.hooks) == "Hooks 4/4"


def test_uses_hooks_location(home):
    (home / "mine").mkdir()
    hook(home, "on-add_mine", folder="mine")
    with (home / ".taskrc").open("a") as f:
        f.write(f"hooks.location={home}/mine\n")
    assert [p.name for p in screen(home).hooks.items] == ["on-add_mine"]


def test_linked_hooks_are_one_file(home):
    hook(home, "on-add_r.py", mode=0o750)
    (home / ".task/hooks/on-modify_r.py").symlink_to("on-add_r.py")
    s = screen(home)
    select(s, s.hooks, "on-modify_r.py")
    s.toggle()
    assert "on-add_r.py" in s.message and not any(p.on for p in s.hooks.items)
    s.undo_last()
    assert os.stat(home / ".task/hooks/on-add_r.py").st_mode & 0o777 == 0o750


def test_link_to_nothing(home):
    (home / ".task/hooks/on-add_gone").symlink_to("nowhere")
    s = screen(home)
    s.toggle()
    assert "link to nothing" in s.message and not s.undo


def test_all_off_and_undo_keeps_who_was_off(home, monkeypatch):
    hook(home, "on-add_a")
    hook(home, "on-exit_b", mode=0o644)
    hook(home, "lib.py")
    s = screen(home)
    monkeypatch.setattr(th, "ask_key", lambda scr, text: ord("n"))
    s.switch_all(False)
    assert not s.undo
    monkeypatch.setattr(th, "ask_key", lambda scr, text: ord("y"))
    s.switch_all(False)
    assert {p.name: p.on for p in s.hooks.items} == {"on-add_a": False, "on-exit_b": False, "lib.py": True}
    s.undo_last()
    assert {p.name: p.on for p in s.hooks.items} == {"on-add_a": True, "on-exit_b": False, "lib.py": True}


def test_a_script_tw_needs_asks_first(home, monkeypatch):
    (home / ".task/config/.tw_wrappers").write_text(
        "theme|theme.py|Themes|command\nswitch|wrap.py|Switching|pre-exec\n")
    for name in ("theme.py", "wrap.py"):
        hook(home, name, folder=".task/scripts")
    s = screen(home)
    asked = []
    monkeypatch.setattr(th, "ask_key", lambda scr, text: asked.append(text) or ord("n"))
    select(s, s.scripts, "wrap.py")
    s.toggle()
    assert asked and s.scripts.item.on
    monkeypatch.setattr(th, "ask_key", lambda scr, text: ord("y"))
    s.toggle()
    assert not s.scripts.item.on
    monkeypatch.setattr(th, "ask_key", None)        # on again, or a command: no question
    s.toggle()
    select(s, s.scripts, "theme.py")
    s.toggle()
    assert [p.on for p in s.scripts.items] == [False, True]


def rc(name):
    return subprocess.run(["task", "rc.hooks=off", "_get", f"rc.{name}"], capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def files(home):
    config = home / ".task" / "config"
    (config / "a.rc").write_text("test.a=1\ntest.who=a\n")
    (config / "b.rc").write_text("test.b=1\ntest.who=b\n")
    (home / ".task" / "local.rc").write_text("test.who=local\n")
    with (home / ".taskrc").open("a") as f:
        f.write("  include ~/.task/config/a.rc   # why\ninclude .task/config/b.rc\n"
                "#include ~/.task/config/gone.rc\ninclude ~/.task/local.rc\n")
    return home


def test_switching_an_include(files):
    before = (files / ".taskrc").read_text()
    s = screen(files)
    select(s, s.includes, "a.rc")
    s.toggle()
    assert rc("test.a") == "" and rc("test.b") == "1"
    s.toggle()
    assert (files / ".taskrc").read_text() == before
    assert select(s, s.includes, "gone.rc").missing
    s.toggle()
    assert "doesn't exist" in s.message and (files / ".taskrc").read_text() == before
    s.undo_last(), s.undo_last()
    assert (files / ".taskrc").read_text() == before


def test_a_file_changed_meanwhile_is_left_alone(files):
    s = screen(files)
    select(s, s.includes, "a.rc")
    text = "# new first line\n" + (files / ".taskrc").read_text()
    (files / ".taskrc").write_text(text)
    s.toggle()
    assert "has changed" in s.message and (files / ".taskrc").read_text() == text
    select(s, s.includes, "a.rc")
    s.toggle()
    (files / ".taskrc").write_text("other=1\n")
    s.undo_last()
    assert (files / ".taskrc").read_text() == "other=1\n"


def test_moving_includes_keeps_every_setting(files, monkeypatch):
    before = (files / ".taskrc").read_text()
    s = screen(files)
    monkeypatch.setattr(th, "popup", lambda *a: ord("y"))
    s.move_includes()
    included = files / ".task/config/included.rc"
    assert included.read_text() == "".join(f"include ~/.task/config/{n}.rc\n" for n in ("urgency", "a", "b"))
    assert (rc("test.a"), rc("test.b"), rc("test.who")) == ("1", "1", "local")
    s.move_includes()
    assert "no includes to move" in s.message
    s.undo_last()
    assert (files / ".taskrc").read_text() == before and not included.exists()


def test_tws_apps_rc_stays_first(files, monkeypatch):
    """apps.rc is tw's: m leaves it in .taskrc, and a line in it switches off and on in place."""
    (files / ".task/config/apps.rc").write_text("# Written by tw\ninclude ~/.task/config/b.rc\n")
    text = (files / ".taskrc").read_text().replace("include .task/config/b.rc\n", "")
    (files / ".taskrc").write_text("include ~/.task/config/apps.rc\n" + text)
    s = screen(files)
    monkeypatch.setattr(th, "popup", lambda *a: ord("y"))
    s.move_includes()
    assert (files / ".taskrc").read_text().startswith("include ~/.task/config/apps.rc\n")
    assert rc("test.who") == "local" and rc("test.a") == "1" and rc("test.b") == "1"
    select(s, s.includes, "b.rc")
    s.toggle()
    assert rc("test.b") == "" and "#include ~/.task/config/b.rc" in (files / ".task/config/apps.rc").read_text()


@pytest.mark.parametrize("size", [(24, 160), (24, 60), (5, 24), (2, 10)])
def test_tui(tui, files, size):
    path = hook(files, "on-add_x.sh")
    code, _ = tui([b" ", b"d", b"n", b"\t", b"\t", b" ", b"m", b"n", b"q"], ["hooks"], size)
    assert code == 0
    assert not os.access(path, os.X_OK)
    lines = (files / ".taskrc").read_text().splitlines()
    assert f"#include {files}/.task/config/urgency.rc" in lines         # the first one, by Space
    assert "  include ~/.task/config/a.rc   # why" in lines             # m, then no


def test_tui_tab_switch(tui, files):
    hook(files, "on-add_x.sh")
    code, out = tui([b"3", b"1", b"3", b"q"])
    assert code == 0 and "Hooks 1/1" in out


def test_notes_are_not_switches(files):
    with (files / ".task/config/a.rc").open("a") as f:
        f.write("# include this in your .taskrc:\n#   include ~/.task/config/a.rc\n#include b.rc\n")
    s = screen(files)
    a = s.includes.rows.index("~/.task/config/a.rc")
    assert [r if isinstance(r, str) else r.target.name for r in s.includes.rows[a:]] == ["~/.task/config/a.rc", "b.rc"]


def test_says_when_hooks_are_off(home):
    ran = home / "ran"
    hook(home, "on-launch_x", f"#!/bin/sh\ntouch {ran}\n")
    assert not screen(home).hooks_off
    with (home / ".taskrc").open("a") as f:
        f.write("hooks=off\n")
    assert screen(home).hooks_off
    assert not ran.exists()


def test_no_hooks_folder(tui, box):
    code, out = tui([], ["hooks"])
    assert code == 1 and "no hooks folder" in out

"""The app page: Enter on a hook, script or include."""
import curses
import time

import pytest

import tw_app
import tweak_hooks as th
from test_hooks import hook, screen, select

TW = """#!/bin/sh
cat <<END
[tw] Application: $2
[tw]   Name: $2
[tw]   Version: 1.1
[tw]   Description: Does things
[tw]   Files (4):
[tw]     on-add_foo.sh (hook)
[tw]     foo (script)
[tw]     foo.rc (config)
[tw]     extra.rc (config)
[tw]   Status: Installed (v1.0)
END
"""


@pytest.fixture
def home(box, monkeypatch):
    base = box / ".task"
    for name in ("hooks", "scripts", "docs"):
        (base / name).mkdir()
    for name in ("on-add_foo.sh", "on-exit_foo.sh"):
        hook(box, name)
    hook(box, "foo", folder=".task/scripts")
    hook(box, "tw", TW, folder=".task/scripts")
    config = base / "config"
    (config / "foo.rc").write_text("# about foo\nfoo.x=1\n")
    (config / "extra.rc").write_text("extra=1\n")
    (config / "seen.rc").write_text("nag=x\n")
    (config / "foo.creds").write_text("hunter2\n")
    (base / "docs/foo_README.md").write_text("# Foo\n\nUse `foo`.\n")
    (config / ".tw_manifest").write_text("".join(f"foo|1.0|~/.task/{f}||2026\n" for f in (
        "hooks/on-add_foo.sh", "hooks/on-exit_foo.sh", "scripts/foo", "config/seen.rc", "config/foo.creds",
        "docs/foo_README.md")))
    with (box / ".taskrc").open("a") as f:
        f.write("include ~/.task/config/foo.rc\n")
    return box


def open_page(home, panel="hooks", name="on-exit_foo.sh"):
    s = screen(home)
    select(s, getattr(s, panel), name)
    s.handle(10)
    s.page.body_h = 20
    return s, s.page


def settle(s):
    end = time.time() + 10
    while s.idle_due() and time.time() < end:
        s.idle()
        time.sleep(0.01)
    assert not s.idle_due()


def names(page):
    return [r if isinstance(r, str) else r.name for r in page.files.rows]


@pytest.mark.parametrize("panel,name", [("hooks", "on-exit_foo.sh"), ("scripts", "foo"), ("includes", "foo.rc")])
def test_one_page_per_app(home, panel, name):
    s, page = open_page(home, panel, name)
    assert page.app == "foo" and page.files.item.name == name
    settle(s)
    assert page.files.item.name == name
    # extra.rc only from tw -i; never the credentials
    assert names(page) == ["Info", "Readme", "hooks", "on-add_foo.sh", "on-exit_foo.sh", "scripts", "foo",
                           "config", "seen.rc", "foo.rc", "extra.rc"]
    text = "\n".join("".join(t for t, _ in l) for l in page.info_lines(60))
    assert "Does things" in text and "The registry has 1.1" in text and "extra.rc: no include line" in text


def test_app_off_and_undo(home, monkeypatch):
    s, page = open_page(home)
    first = home / ".task/hooks/on-add_foo.sh"
    first.chmod(0o644)
    s.reload()
    rc = (home / ".taskrc").read_text()
    monkeypatch.setattr(th, "ask_key", lambda *a: ord("n"))
    s.handle(ord("a"))
    assert not s.undo
    monkeypatch.setattr(th, "ask_key", lambda *a: ord("y"))
    s.handle(ord("a"))
    assert not page.any_on() and "1 hook, 1 include" in s.message
    assert "#include ~/.task/config/foo.rc" in (home / ".taskrc").read_text()
    assert (home / ".task/scripts/foo").stat().st_mode & 0o100
    s.handle(ord("u"))
    assert (home / ".taskrc").read_text() == rc
    assert [h.on for h in page.hooks] == [False, True]
    s.handle(ord("a"))
    s.handle(ord("a"))
    assert all(i.on for i in page.hooks + page.includes)


def test_app_switch_is_all_or_nothing(home):
    s, page = open_page(home)
    rc = home / ".taskrc"
    rc.write_text("# new line\n" + rc.read_text())
    with pytest.raises(th.Changed):
        th.switch_app(page.hooks, page.includes, False)
    assert all(th.Program(h.path).on for h in page.hooks)


def editor(home, monkeypatch, text):
    script = hook(home, "ed", f"#!/bin/sh\nprintf '{text}' >> \"$1\"\n", folder="")
    monkeypatch.setenv("VISUAL", str(script))
    monkeypatch.setattr(curses, "endwin", lambda: None)


def test_edit_and_undo(home, monkeypatch):
    s, page = open_page(home, "includes", "foo.rc")
    s.scr.refresh = lambda: None
    rc = home / ".task/config/foo.rc"
    before = rc.read_text()
    editor(home, monkeypatch, "foo.y=2\\n")
    s.handle(ord("e"))
    assert rc.read_text() == before + "foo.y=2\n" and "reads its config fine" in s.message
    s.handle(ord("u"))
    assert rc.read_text() == before
    editor(home, monkeypatch, "not a setting\\n")
    s.handle(ord("e"))
    assert "can't read its config" in s.message and "not a setting" in s.message
    rc.write_text("else=1\n")
    s.handle(ord("u"))
    assert rc.read_text() == "else=1\n" and "not undone" in s.message
    monkeypatch.setenv("VISUAL", "/no/such/editor")
    s.handle(ord("e"))
    assert "can't run editor" in s.message


def test_what_is_view_only(home, monkeypatch):
    s, page = open_page(home)
    settle(s)
    monkeypatch.setattr(th, "run_editor", lambda *a: pytest.fail("opened"))
    for name in ("Info", "Readme", "on-add_foo.sh", "foo", "seen.rc"):
        page.files.cursor = names(page).index(name)
        s.handle(ord("e"))
        assert s.message


def test_file_without_app(home):
    hook(home, "lonely", folder=".task/scripts")
    s, page = open_page(home, "scripts", "lonely")
    assert page.app is None and names(page) == ["Info", "scripts", "lonely"] and not s.idle_due()
    s.handle(ord("a"))
    assert "no hooks" in s.message
    s.handle(27)
    assert s.page is None


def test_tw_failing(home):
    hook(home, "tw", "#!/bin/sh\necho '[tw] [X] Application not found: foo'\n", folder=".task/scripts")
    s, page = open_page(home)
    settle(s)
    assert "not found" in page.info.error and "on-add_foo.sh" in names(page)


def test_markdown():
    text = "# A `b`\n\nsome **bold** text\nthat goes on\n\n- item one is long\n\n```sh\n# x  y\n```\n| a | b |\n|---|---|\n"
    lines = ["".join(t for t, _ in l) for l in tw_app.markdown(text, 12)]
    assert lines == ["A b", "", "some bold ", "text that ", "goes on", "", "• item one ", "  is long", "",
                     "  # x  y", "| a | b |"]


@pytest.mark.parametrize("width", [1, 9, 40])
def test_wrap_fits_and_keeps_the_words(width):
    text = "a 日本語日本語 " + "x" * 50 + "   end\x1b[31m\0 of\tit 🪙🪙🪙🪙🪙🪙"
    lines = tw_app.source(text, width)
    assert all(sum(tw_app.cells(t) for t, _ in l) <= max(width, 8) for l in lines)
    assert "".join(t for l in lines for t, _ in l).replace(" ", "") == tw_app.clean(text).replace(" ", "")


@pytest.mark.parametrize("size", [(24, 160), (24, 60), (5, 24), (2, 10)])
def test_tui(tui, home, size):
    code, out = tui([b"\r", b"j", b" ", b"\t", b"j", b"G", b"\t", b"\x1b[5~", b"1", b"3", b"\x1b", b"\r", b"q"],
                    ["hooks"], size)
    assert code == 0


def test_relatives(home):
    hook(home, "lonely", folder=".task/scripts")
    s = screen(home)
    marked = lambda: [s.path(r).name for p in s.panels for r in p.rows if s.related(r)]
    select(s, s.hooks, "on-add_foo.sh")
    assert marked() == ["on-exit_foo.sh", "foo", "foo.rc"]      # foo.rc by its name alone
    select(s, s.includes, "foo.rc")
    assert marked() == ["on-add_foo.sh", "on-exit_foo.sh", "foo"]
    assert (s.unseen(s.hooks, 2), s.unseen(s.hooks, 20)) == (" ↓1", "")
    s.hooks.scroll = 2
    assert s.unseen(s.hooks, 2) == " ↑1"
    select(s, s.scripts, "lonely")
    assert marked() == []

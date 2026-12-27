"""The .rc.new an update leaves beside a config: compared, taken change by change, removed."""
import pytest

import tw_app
import tweak_hooks as th
from test_app_page import editor, home, names, open_page  # noqa: F401 (home is a fixture)
from test_hooks import screen

YOURS = "# foo\nfoo.on=yes  # really\nfoo.a=1\nfoo.b=2\nfoo.c=3\nfoo.mine=1\n"
NEW = "# foo\nfoo.on=no  # really\nfoo.a=1\nfoo.b=2\n# about d\nfoo.d=4\nfoo.c=3\n"


@pytest.fixture
def waiting(home):  # noqa: F811
    config = home / ".task/config"
    (config / "foo.rc").write_text(YOURS)
    (config / "foo.rc.new").write_text(NEW)
    s = screen(home)
    s.handle(ord("n"))
    s.page.body_h = 40
    lay_out(s)
    return s, s.page, config / "foo.rc", config / "foo.rc.new"


def lay_out(s):
    """What draw does, without a screen."""
    return ["".join(t for t, _ in l) for l in s.page.text_lines(100)]


def answer(monkeypatch, key):
    asked = []
    monkeypatch.setattr(th, "popup", lambda scr, title, lines: asked.append("\n".join([title, *lines])) or ord(key))
    return asked


def test_shown_under_its_config(waiting):
    s, page, rc, new = waiting
    assert page.app == "foo" and page.files.item.kind == "new"
    at = names(page).index("foo.rc")
    assert names(page)[at + 1] == "foo.rc.new" and page.state(page.files.item)[0] == "+"
    text = lay_out(s)
    assert any("▶ 1/3  line 2  foo.on: yes → no" in l for l in text)
    assert any("  2/3  line 5  new: foo.d" in l for l in text)
    assert any("  3/3  line 6  only in yours: foo.mine" in l for l in text)
    assert "  - foo.on=yes  # really" in text and "  + foo.on=no  # really" in text
    assert "foo.rc  + new default" in s.name(s.includes.items[-1])
    assert "foo.rc.new" not in [e.path.name for e in page.files.items if e.kind == "config"]


def test_take_what_is_new(waiting, monkeypatch):
    s, page, rc, new = waiting
    asked = answer(monkeypatch, "n")
    s.handle(ord("n"))
    lay_out(s)
    s.handle(ord("t"))
    assert rc.read_text() == YOURS.replace("foo.c", "# about d\nfoo.d=4\nfoo.c") and not asked
    assert "reads its config fine" in s.message and new.read_text() == NEW
    s.handle(ord("u"))
    assert rc.read_text() == YOURS


def test_asks_before_replacing_your_settings(waiting, monkeypatch):
    s, page, rc, new = waiting
    asked = answer(monkeypatch, "n")
    s.handle(ord("t"))
    assert "changed  foo.on: yes → no" in asked[0] and "removed" not in asked[0]
    assert rc.read_text() == YOURS and not s.undo and "not taken" in s.message
    answer(monkeypatch, "y")
    for _ in range(3):
        lay_out(s)
        s.handle(ord("t"))
    assert rc.read_text() == NEW and "has all of it" in s.message and s.new == []
    for _ in range(3):
        s.handle(ord("u"))
    assert rc.read_text() == YOURS


def test_names_a_setting_that_would_be_removed(waiting, monkeypatch):
    s, page, rc, new = waiting
    asked = answer(monkeypatch, "n")
    for _ in range(2):
        s.handle(ord("n"))
        lay_out(s)
    s.handle(ord("t"))
    assert "removes settings from your foo.rc" in asked[0] and "removed  foo.mine = 1" in asked[0]
    assert rc.read_text() == YOURS


@pytest.mark.parametrize("size", [(40, 160), (12, 40), (5, 24)])
def test_the_keys_fit_under_a_long_list(waiting, monkeypatch, size):
    s, page, rc, new = waiting
    rc.write_text("".join(f"foo.x{i}=a long value of mine, number {i}\n" for i in range(50)))
    s.reload()
    page.change = 0
    lay_out(s)
    asked = answer(monkeypatch, "n")
    monkeypatch.setattr(s.scr, "getmaxyx", lambda: size)
    assert not page.may_lose("foo.rc", page.files.item.item.changes[0])
    lines = asked[0].split("\n")[1:]
    assert lines[-1].startswith("y take it") and len(lines) <= max(1, size[0] - 4)


def test_t_first_shows_a_change_out_of_view(waiting, monkeypatch):
    s, page, rc, new = waiting
    answer(monkeypatch, "y")
    page.body_h, page.scroll = 3, 12
    s.handle(ord("t"))
    assert rc.read_text() == YOURS and "t again" in s.message
    lay_out(s)
    s.handle(ord("t"))
    assert "foo.on=no" in rc.read_text()


def test_not_over_a_file_that_changed(waiting, monkeypatch):
    s, page, rc, new = waiting
    answer(monkeypatch, "y")
    rc.write_text("else=1\n")
    s.handle(ord("t"))
    assert rc.read_text() == "else=1\n" and "has changed" in s.message


def test_remove_and_undo(waiting):
    s, page, rc, new = waiting
    s.handle(ord("x"))
    assert not new.exists() and rc.read_text() == YOURS
    assert page.files.item.path == rc and s.new == []
    s.handle(ord("u"))
    assert new.read_text() == NEW and len(s.new) == 1


def test_edit_opens_yours(waiting, monkeypatch):
    s, page, rc, new = waiting
    s.scr.refresh = lambda: None
    editor(page.base.parent, monkeypatch, "foo.y=2\\n")
    s.handle(ord("e"))
    assert rc.read_text() == YOURS + "foo.y=2\n" and new.read_text() == NEW


def test_a_config_the_app_writes_is_left_alone(waiting, monkeypatch):
    s, page, rc, new = waiting
    monkeypatch.setattr(page, "is_state", lambda entry: True)
    s.handle(ord("t"))
    assert rc.read_text() == YOURS and "view only" in s.message


def test_a_filter_written_by_a_hook_is_no_difference(tmp_path):
    rc = tmp_path / "need.rc"
    text = "a=1\n# auto-maintained by hooks\ncontext.need.read={}\n# generated numbers\nb={}\n"
    rc.write_text(text.format("+x", 1))
    tw_app.new_path(rc).write_text(text.format("", 1))
    assert tw_app.NewDefault(rc).changes == []
    tw_app.new_path(rc).write_text(text.format("", 2))
    new = tw_app.NewDefault(rc)
    assert [c.replaced for c in new.changes] == [[("b", "1", "2")]]
    assert new.with_change(new.changes[0]).decode() == text.format("+x", 2)


@pytest.mark.parametrize("yours,new", [("", "a=1\n"), ("a=1", "a=1\nb=2\n"), ("a=\u00e9\n", "b=\U0001fa99\n"), ("a=1\n\n", "")])
def test_taking_everything_gives_the_new_file(tmp_path, yours, new):
    rc = tmp_path / "x.rc"
    rc.write_text(yours)
    tw_app.new_path(rc).write_text(new)
    while (found := tw_app.NewDefault(rc)).changes:
        rc.write_bytes(found.with_change(found.changes[0]))
    assert rc.read_text() == new


def test_which_are_waiting(waiting):
    s, page, rc, new = waiting
    config = rc.parent
    (config / "extra.rc.new").write_text("extra=2\n")
    (config / "seen.rc.new").write_text((config / "seen.rc").read_text())
    (config / "gone.rc.new").write_text("a=1\n")
    (config / "foo.creds.new").write_text("secret\n")
    s.handle(27)
    s.reload()
    assert [n.target.name for n in s.new] == ["extra.rc", "foo.rc"]
    opened = []
    for _ in range(2):
        s.handle(ord("n"))
        opened.append(s.page.files.item.name)
        s.handle(27)
    assert opened == ["extra.rc.new", "foo.rc.new"]


@pytest.mark.parametrize("size", [(24, 160), (24, 60), (5, 24), (2, 10)])
def test_tui(tui, waiting, size):
    code, out = tui([b"n", b"n", b"p", b"t", b"t", b"n", b"x", b"u", b"q"], ["hooks"], size)
    assert code == 0

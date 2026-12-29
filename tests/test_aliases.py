"""The Aliases tab: what an alias comes to, previews that can't write, and changes at the right line."""
import subprocess

import pytest

import tweak_aliases as ta

MINE = ("# mine\nalias.hot=+work list   # often\nalias.quoted=\"+work modify +x\"\nalias.zap=+work delete\n"
        "alias.l8=+LATEST\nalias.via=hot project:a\nalias.gone=exec nosuch.sh\nalias.sh1=execute echo hi\n"
        "alias.quiet=rc.verbose:nothing list\nalias.minimal=list\n")


@pytest.fixture
def home(box, monkeypatch):
    monkeypatch.setattr(ta, "TASK_DIR", box / ".task")
    monkeypatch.setattr(ta, "THEMES_RC", box / ".task/config/themes.rc")
    config = box / ".task/config"
    (config / "mine.rc").write_text(MINE)
    (config / "candy.rc").write_text("alias...=+LATEST\n")
    with (box / ".taskrc").open("a") as f:
        f.write(f"alias.zap=+old delete\ninclude {config}/mine.rc\n")
    for args in (["+work", "project:a", "one"], ["+work", "two"], ["three"]):
        subprocess.run(["task", "add", *args], check=True, capture_output=True)
    return box


def screen(name=None):
    scr = type("Scr", (), {"getmaxyx": lambda self: (40, 120)})()
    return ta.start([name] if name else [])(scr)


def typed(monkeypatch, *answers):
    left = iter(answers)
    monkeypatch.setattr(ta, "line_edit", lambda *a, **k: next(left))


def mine(home):
    return (home / ".task/config/mine.rc").read_text()


def test_kinds_and_places(home):
    s = screen()
    assert ".." not in [a.name for a in s.aliases] and s.off == 1
    s.handle(ord("o"))
    found = {a.name: a for a in s.aliases}
    kinds = {n: a.kind for n, a in found.items()}
    assert kinds["hot"] == kinds["via"] == kinds["burndown"] == "query"
    assert (kinds["zap"], kinds["l8"], kinds["sh1"], kinds["rm"]) == ("change", "filter", "shell", "change")
    assert found["hot"].where == "mine.rc:2" and found["rm"].where == "task"
    assert found[".."].off and found[".."].where == "candy.rc:1"


def test_what_is_flagged(home):
    found = {a.name: " ".join(a.problems) for a in screen().aliases}
    assert "one word" in found["quoted"] and "nosuch.sh" in found["gone"] and "ignores rc." in found["quiet"]
    assert "hides" in found["minimal"] and "+old delete" in found["zap"]
    assert not any(found[n] for n in ("hot", "via", "sh1", "l8", "rm", "history"))


@pytest.mark.parametrize("name,shows,hides", [("hot", "two", "three"), ("via", "one", "two"), ("l8", "three", "one")])
def test_preview(home, name, shows, hides):
    s = screen(name)
    s.idle()
    text = "\n".join(s.lines)
    assert shows in text and hides not in text


@pytest.mark.parametrize("text", ["+work delete", "+work modify +x", "exec touch oops", "zap", "+work del", "undo",
                                  "list +work delete", "(+work)delete", "+work 'delete'", "1 done list"])
def test_a_preview_changes_nothing(home, text):
    data = home / ".task/pending.data"
    before = data.read_bytes()
    screen().preview(text)
    assert data.read_bytes() == before and not (home / "oops").exists()


def test_a_circle_is_seen(home, monkeypatch):
    s = screen()
    typed(monkeypatch, "hot2", "hot2 +x")
    s.new()
    assert "itself" in s.message and "hot2" not in mine(home)
    assert s.words.expand("a", "b") == ("a", False)


def test_new_change_move_remove_undo(home, monkeypatch):
    s = screen("hot")
    typed(monkeypatch, "wk", r"/a\b/ list", "~/.task/config/mine.rc")
    s.new()
    assert s.alias.name == "wk" and mine(home).endswith("alias.wk=/a\\\\b/ list\n")
    assert s.alias.value == r"/a\b/ list"
    s = screen("hot")
    typed(monkeypatch, "+work next")
    s.edit()
    assert "alias.hot=+work next  # often\n" in mine(home)
    typed(monkeypatch, "~/.taskrc")
    s.move()
    assert "alias.hot" not in mine(home) and s.alias.where.startswith(".taskrc")
    monkeypatch.setattr(ta, "ask_key", lambda *a: ord("y"))
    s.remove()
    assert "hot" not in s.words.aliases
    for _ in range(3):
        s.undo_last()
    assert "alias.hot=+work list   # often\n" in mine(home)


def test_a_default_of_tasks_goes_to_taskrc(home, monkeypatch):
    s = screen("history")
    typed(monkeypatch, "history.weekly")
    s.edit()
    assert "alias.history=history.weekly\n" in (home / ".taskrc").read_text()


def test_a_file_changed_meanwhile_is_left_alone(home, monkeypatch):
    s = screen("hot")
    (home / ".task/config/mine.rc").write_text("# new\n" + MINE)
    typed(monkeypatch, "+work next")
    s.handle(10)
    assert "has changed" in s.message and mine(home) == "# new\n" + MINE


@pytest.mark.parametrize("name", ["list", "hot", "12", "a b", "a=b", "rc.x"])
def test_names_that_wont_do(home, name):
    assert screen().name_problem(name)


def test_in_the_app(tui, home):
    code, out = tui([b"7", b"j", b"n", b"\x1b", b"q"])
    assert code == 0 and "Aliases" in out and "worth a look" in out
    code, out = tui([b"q"], ["aliases", "nope"])
    assert code == 1 and "no alias" in out

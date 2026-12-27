"""The UDAs tab: what task reads from where, and changes made at the right line."""
import subprocess

import pytest

import tweak_udas as tu

SHARE = "# sharing\nuda.user.type = string\nuda.user.label = User\nuda.state.type=string\nuda.state.label=State\nother=1\n"
WEB = "uda.state.type=string\nuda.state.indicator=K\nurgency.uda.state.todo.coefficient=5\nuda.took.type=duration\nuda.took.Label=Took\n"
URGENCY = "urgency.uda.state.todo.coefficient=9  # mine\nurgency.uda.state.done.coefficient=1\n"


@pytest.fixture
def home(box, monkeypatch):
    monkeypatch.setattr(tu, "TASK_DIR", box / ".task")
    config = box / ".task/config"
    for name, text in (("share", SHARE), ("web", WEB), ("urgency", URGENCY)):
        (config / f"{name}.rc").write_text(text)
    (box / ".task/local.rc").write_text("uda.gone.type=string\n")
    with (box / ".taskrc").open("a") as f:
        f.write(f"include {config}/share.rc\ninclude {config}/web.rc\ninclude {box}/.task/local.rc\n")
    for args in (["user:sam", "state:todo", "one"], ["state:review", "gone:x", "two"]):
        subprocess.run(["task", "add", *args], check=True, capture_output=True)
    (box / ".task/local.rc").write_text("# this station\n")
    return box


def screen(name=None):
    scr = type("Scr", (), {"getmaxyx": lambda self: (40, 160)})()
    return tu.start([name] if name else [])(scr)


def on(s, key):
    s.focus = "settings"
    s.at["settings"] = [r.key for r in s.rows()].index(key)
    return s.row


def typed(monkeypatch, *answers):
    left = iter(answers)
    monkeypatch.setattr(tu, "line_edit", lambda *a, **k: next(left))


def editor(monkeypatch, change):
    """An editor that applies change to the text; returns [(file name, line, the line's text)]."""
    seen = []

    def run(scr, path, line=None):
        text = path.read_text()
        seen.append((path.name, line, text.splitlines()[line - 1]))
        path.write_text(change(text))
        return "ed", ""
    monkeypatch.setattr(tu, "run_editor", run)
    monkeypatch.setattr(tu.UdasScreen, "enter", lambda self: None)
    return seen


def test_what_is_listed(home):
    s = screen("state")
    assert s.names == ["priority", "state", "took", "user", "gone"]
    assert s.counts["state"] == 2 and s.counts["user"] == 1 and s.orphans == {"gone": 1}
    assert s.flagged == {"state", "took", "gone"}
    labels = [r.label for r in s.rows()]
    assert labels[:8] == ["type", "label", "values", "default", "indicator", "urgency", "color", "color, without"]
    assert {"todo: urgency", "done: urgency", "review: indicator"} <= set(labels)      # set, set, only in use


def test_twice_the_same_is_fine_but_a_different_value_is_not(home):
    s = screen("state")
    same = on(s, "uda.state.type")
    assert not s.overridden(same.key) and "also in share.rc:4, the same" in s.details(same)
    row = on(s, "urgency.uda.state.todo.coefficient")
    assert s.values[row.key] == "5" and s.where(row) == "web.rc:3"
    assert "! overrides 9 (urgency.rc:1)" in s.details(row)


def test_a_misspelled_setting(home):
    s = screen("took")
    row = on(s, "uda.took.Label")
    assert row.problem == "task ignores this: label?" and s.where(row) == "web.rc:5"


def test_another_programs_settings_are_no_problem(home):
    with (home / ".taskrc").open("a") as f:
        f.write("uda.some-tui.info.on=true\n")
    s = screen("some-tui")
    assert "some-tui" not in s.flagged and [r.problem for r in s.rows()] == [""]


def test_edit_opens_the_line_that_counts(home, monkeypatch):
    s, seen = screen("state"), editor(monkeypatch, lambda t: t.replace("coefficient=5", "coefficient=7"))
    on(s, "urgency.uda.state.todo.coefficient")
    s.handle(ord("E"))
    assert seen == [("web.rc", 3, "urgency.uda.state.todo.coefficient=5")]
    assert s.values["urgency.uda.state.todo.coefficient"] == "7" and "saved" in s.message
    s.handle(ord("u"))
    assert (home / ".task/config/web.rc").read_text() == WEB


@pytest.mark.parametrize("key,name,line", [
    ("uda.user.default", "share.rc", 4), ("uda.state.todo.indicator", "web.rc", 3),
    ("urgency.uda.state.review.coefficient", "web.rc", 4), ("color.uda.user.sam", "share.rc", 4)])
def test_an_unset_one_gets_a_line_beside_its_kin(home, monkeypatch, key, name, line):
    s = screen(key.split("uda.")[1].split(".")[0])
    seen = editor(monkeypatch, lambda t: t.replace(key + "=\n", key + "=1\n"))
    row = on(s, key)
    assert f"not set; E adds it to ~/.task/config/{name}, line {line}" in s.details(row)
    s.handle(ord("E"))
    assert seen == [(name, line, key + "=")] and s.values[key] == "1" and s.row.key == key


@pytest.mark.parametrize("text", [SHARE, SHARE.rstrip("\n")])
def test_a_line_left_empty_goes_again(home, monkeypatch, text):
    rc = home / ".task/config/share.rc"
    rc.write_text(text)
    s = screen("user")
    editor(monkeypatch, lambda t: t)
    on(s, "uda.user.default")
    s.handle(ord("E"))
    assert rc.read_text() == text and "unchanged" in s.message and not s.undo


def test_an_edit_that_breaks_the_config_can_be_undone(home, monkeypatch):
    s = screen("user")
    editor(monkeypatch, lambda t: t.replace("type = string", "type = text"))
    on(s, "uda.user.type")
    s.handle(ord("E"))
    assert "can't read its config" in s.message
    s.handle(ord("u"))
    assert (home / ".task/config/share.rc").read_text() == SHARE and "user" in s.defined


def test_a_new_uda(home, monkeypatch):
    before = (home / ".taskrc").read_text()
    s = screen("user")
    typed(monkeypatch, "area", "string", "Area", "home,work,", "~/.taskrc")
    s.handle(ord("n"))
    lines = (home / ".taskrc").read_text().splitlines()
    assert lines[-4:-1] == ["uda.area.type=string", "uda.area.label=Area", "uda.area.values=home,work,"]
    assert lines[-1].endswith("local.rc") and s.name == "area" and s.row.label == "type"
    assert {"home: color", "work: urgency"} <= {r.label for r in s.rows()}
    subprocess.run(["task", "add", "area:work", "three"], check=True, capture_output=True)
    assert subprocess.run(["task", "area:work", "count"], capture_output=True, text=True).stdout.strip() == "1"
    s.handle(ord("u"))
    assert (home / ".taskrc").read_text() == before and s.orphans["area"] == 1


def test_a_new_uda_in_another_file(home, monkeypatch):
    s = screen("gone")
    typed(monkeypatch, "gone", "", "Gone", "", "~/.task/config/share.rc")
    s.handle(ord("n"))
    assert (home / ".task/config/share.rc").read_text() == \
        SHARE.replace("other", "uda.gone.type=string\nuda.gone.label=Gone\nother")
    assert not s.orphans and s.counts["gone"] == 1


@pytest.mark.parametrize("answers,why", [
    (["a-b"], "can't be a UDA's name"), (["project"], "task's own"), (["user"], "already"),
    (["area", "text"], "a type is"), (["area", "string", "A # b"], "comment"),
    (["area", "date", "Area", "~/nowhere.rc"], "doesn't read"), (["area", "date", None], "")])
def test_not_made(home, monkeypatch, answers, why):
    before = {p: p.read_bytes() for p in home.rglob("*rc")}
    s = screen()
    typed(monkeypatch, *answers)
    s.handle(ord("n"))
    assert why in s.message and before == {p: p.read_bytes() for p in home.rglob("*rc")} and not s.undo


def test_a_link_stays_a_link(home, monkeypatch):
    rc, real = home / ".taskrc", home / ".task/.taskrc"
    rc.rename(real)
    rc.symlink_to(real)
    s = screen()
    typed(monkeypatch, "area", "date", "Area", "~/.taskrc")
    s.handle(ord("n"))
    assert rc.is_symlink() and "uda.area.type=date" in real.read_text()


@pytest.mark.parametrize("size", [(24, 160), (24, 60), (6, 24), (2, 10)])
def test_tui(tui, home, size):
    code, out = tui([b"j", b"\t", b"G", b"g", b"\t", b"G", b"n", b"\x1b", b"r", b"u", b"1", b"6", b"q"], ["udas", "state"], size)
    assert code == 0

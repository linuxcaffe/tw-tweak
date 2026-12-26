"""The Reports tab: what it writes is what Taskwarrior then does, and the original comes back."""
import curses
import subprocess

import pytest

import tweak_reports as tr
import tw_tui

LIST = ("report.mylist.description=Mine\nreport.mylist.columns=id,project,description\n"
        "report.mylist.labels=ID,Project,Description\nreport.mylist.sort=project+/,urgency-\n"
        "report.mylist.filter=status:pending\n")


@pytest.fixture
def home(box, monkeypatch):
    monkeypatch.setattr(tr, "REPORTS_RC", box / ".task/config/reports.rc")
    monkeypatch.setattr(tr, "TASK_DIR", box / ".task")
    monkeypatch.setattr(tr, "THEMES_RC", box / ".task/config/themes.rc")
    with (box / ".taskrc").open("a") as f:
        f.write("uda.user.type=string\nuda.user.label=User\nuda.user.indicator=🦫\n" + LIST)
    subprocess.run(["task", "add", "project:home", "user:djp", "--", "wash up"], check=True, capture_output=True)
    return box


def screen(name="mylist"):
    s = tr.start([name])(type("Scr", (), {"getmaxyx": lambda self: (40, 160)})())
    s.message = ""
    return s


def press(s, *keys, text=None, monkeypatch=None):
    if text is not None:
        monkeypatch.setattr(tr, "line_edit", lambda *a, **k: text)
    for key in keys:
        s.handle(ord(key) if isinstance(key, str) else key)


def run(name):
    out = subprocess.run(["task", "rc.verbose=label", name], capture_output=True, text=True)
    return out.stdout.splitlines()


def setting(name, field):
    return subprocess.run(["task", "_get", f"rc.report.{name}.{field}"], capture_output=True, text=True).stdout.strip()


def test_a_format_changed_and_written_shows_in_the_report(home, monkeypatch):
    s = screen()
    press(s, "a", text="user.indicator", monkeypatch=monkeypatch)
    assert s.report.columns == ["id", "user.indicator", "project", "description"]
    assert s.report.labels == ["ID", "U", "Project", "Description"]
    assert "user" not in "".join(run("mylist"))
    press(s, "w")
    assert s.message.startswith("written to ~/.task/config/reports.rc")
    assert run("mylist")[0].split() == ["ID", "U", "Project", "Description"]
    assert "🦫" in run("mylist")[2]


def test_only_what_changed_is_written(home):
    s = screen()
    s.at["columns"] = 1
    press(s, "s", "s")                              # project + → - → out of the sort
    press(s, "w")
    lines = [l for l in tr.REPORTS_RC.read_text().splitlines() if l.startswith("report.")]
    assert lines == ["report.mylist.sort=urgency-"]


def test_a_report_with_a_dash_in_its_name_is_previewed(home):
    with (home / ".taskrc").open("a") as f:
        f.write(LIST.replace("mylist", "my-list"))
    s = screen("my-list")
    press(s, "x")
    s.idle()
    assert any("wash up" in line for line in s.lines) and not any("ID" in line for line in s.lines), s.lines


def test_the_preview_is_of_the_unsaved_report_and_writes_nothing(home):
    s = screen()
    press(s, "x")
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    s.idle()
    assert any("wash up" in line for line in s.lines) and not any("ID" in line for line in s.lines)
    assert {p: p.read_bytes() for p in home.rglob("*") if p.is_file()} == before


def test_undo_and_no_change(home):
    s = screen()
    press(s, "J", "x", curses.KEY_RIGHT)
    assert "mylist" in s.pending
    press(s, "u", "u", "u")
    assert s.report.columns == ["id", "project", "description"] and not s.pending
    press(s, "u")
    assert s.message == "nothing to undo in this report"


def test_back_to_the_original(home, monkeypatch):
    s = screen()
    press(s, "x", "w")
    assert setting("mylist", "columns") == "project,description"
    s.focus = "reports"
    monkeypatch.setattr(tr, "ask_key", lambda *a: ord("n"))
    press(s, "R")
    assert setting("mylist", "columns") == "project,description"
    monkeypatch.setattr(tr, "ask_key", lambda *a: ord("y"))
    press(s, "R")
    assert setting("mylist", "columns") == "id,project,description"
    assert not s.own and "report." not in tr.REPORTS_RC.read_text()


def test_a_new_report_is_a_command_once_written(home, monkeypatch):
    s = screen()
    s.focus = "reports"
    for taken in ("list", "add", "mylist", "no good"):
        press(s, "n", text=taken, monkeypatch=monkeypatch)
        assert taken not in s.pending and s.message
    press(s, "n", text="chores", monkeypatch=monkeypatch)
    s.idle()
    assert any("wash up" in line for line in s.lines)
    press(s, "w")
    assert "wash up" in "".join(run("chores"))
    assert setting("mylist", "columns") == "id,project,description"


def test_what_taskwarrior_would_misread(home, monkeypatch):
    s = screen()
    s.focus = "settings"
    press(s, "=", text="status:pending #x", monkeypatch=monkeypatch)
    assert not s.pending and "comment" in s.message
    press(s, "=", text=r"description~wash\sup", monkeypatch=monkeypatch)
    press(s, "w")
    assert "not in effect" not in s.message
    assert setting("mylist", "filter") == r"description~wash\sup"
    s.focus = "columns"
    press(s, "=", text="a,b", monkeypatch=monkeypatch)
    assert not s.pending
    for wrong, why in (("nope", "no column"), ("due.nope", "no format")):
        press(s, "a", text=wrong, monkeypatch=monkeypatch)
        assert why in s.message and not s.pending


def test_a_later_file_that_wins_is_named(home):
    s = screen()                                    # .taskrc, after our include, sets it again
    press(s, "x", "w")
    with (home / ".taskrc").open("a") as f:
        f.write(LIST)
    s.reload()
    press(s, "x", "w")
    assert "not in effect for mylist" in s.message


def test_an_empty_preview_says_why(home):
    with (home / ".taskrc").open("a") as f:
        f.write("context.away.read=project:away\ncontext=away\n")
    s = screen()
    s.idle()
    assert "in your context, away" in s.lines[1]
    press(s, "c")
    s.idle()
    assert any("wash up" in line for line in s.lines) and not s.pending


def test_where_the_include_goes(home):
    rc, config = home / ".taskrc", home / ".task/config"
    (home / ".task/local.rc").write_text("")
    with rc.open("a") as f:
        f.write("include ~/.task/local.rc\ncontext=none\n")
    (path, text), = tr.include_change(rc).items()
    assert path == rc and text.splitlines()[-3:] == [
        "include ~/.task/config/reports.rc", "include ~/.task/local.rc", "context=none"]
    (config / "included.rc").write_text("include ~/.task/config/urgency.rc")
    with rc.open("a") as f:
        f.write("include ~/.task/config/included.rc\n")
    (path, text), = tr.include_change(rc).items()
    assert path == config / "included.rc" and text.splitlines()[-1] == "include ~/.task/config/reports.rc"
    path.write_text("#include ~/.task/config/reports.rc\n")        # switched off in the Hooks tab
    tr.REPORTS_RC.write_text("")
    assert tr.include_change(rc) == {}


def test_a_report_without_labels_gets_them_all(home, monkeypatch):
    with (home / ".taskrc").open("a") as f:
        f.write("report.bare.columns=id,due.relative,description\n")
    s = screen("bare")
    press(s, "=", text="No", monkeypatch=monkeypatch)
    assert s.report.labels[0] == "No" and len(s.report.labels) == 3 and all(s.report.labels)
    press(s, "w")
    assert run("bare")[0].split()[0] == "No"


@pytest.mark.parametrize("text,width,out", [("🦫 beaver", 4, "🦫 b"), ("🦫🦫", 3, "🦫 "), ("abc", 5, "abc  ")])
def test_wide_characters_keep_their_columns(text, width, out):
    assert tw_tui.pad(text, width) == out and tw_tui.cells(out) == width


def test_in_the_terminal(tui, home):
    # down to project, take it out, type an emoji label for the next column, write
    code, out = tui([b"j", b"x", b"=", b"\x15", "Tâche 🦫".encode(), b"\r", b"w", b"q"], ["reports", "mylist"], (40, 140))
    assert code == 0 and "Preview" in out
    assert setting("mylist", "columns") == "id,description"
    assert setting("mylist", "labels") == "ID,Tâche 🦫"


def test_quitting_asks(tui, home):
    code, _ = tui([b"x", b"q", b"n", b"4", b"q", b"d"], ["reports", "mylist"])
    assert code == 0 and setting("mylist", "columns") == "id,project,description"

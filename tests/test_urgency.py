"""The Urgency tab: every setting it writes must really change task's urgency."""
import json
import subprocess

import pytest

import tweak_urgency


@pytest.fixture
def ut(box, monkeypatch):
    monkeypatch.setattr(tweak_urgency, "RC_PATH", box / ".task" / "config" / "urgency.rc")
    tweak_urgency.taskrc = box / ".taskrc"
    return tweak_urgency


def add(*args):
    subprocess.run(["task", "add", *args], check=True, capture_output=True)


def urgency(n=1):
    out = subprocess.run(["task", str(n), "export"], check=True, capture_output=True, text=True)
    return json.loads(out.stdout)[0]["urgency"]


def test_defaults_match_taskwarrior(ut):
    assert ut.get_effective() == ut.DEFAULTS


@pytest.mark.parametrize("project", ["Home", "Home.Garden", "Home Repair", "Déco"])
def test_saved_project_coefficient_changes_urgency(ut, project):
    add(f"project:{project}", "--", "x")
    before = urgency()
    c = ut.Coefficients()
    key = ut.project_key(project)
    assert project in dict(ut.Model().values(ut.PROJECTS))
    c.adjust(key, 5)
    c.save()
    assert urgency() == pytest.approx(before + 5)
    assert c.ineffective() == []


def test_saved_base_coefficient_changes_urgency(ut):
    add("+a", "--", "x")
    c = ut.Coefficients()
    c.adjust("urgency.tags.coefficient", 9)
    c.save()
    assert urgency() == pytest.approx(8)


def test_save_keeps_everything_else(ut):
    ut.RC_PATH.write_text("# mine\nurgency.inherit=1\nurgency.age.max=90\n"
                          "urgency.user.tag.x.coefficient=3.25  # why\nurgency.due.coefficient=20\n")
    c = ut.Coefficients()
    c.adjust(ut.project_key("Home"), 5)
    c.adjust("urgency.user.tag.x.coefficient", 1)
    c.save()
    text = ut.RC_PATH.read_text()
    for line in ("# mine", "urgency.inherit=1", "urgency.age.max=90", "urgency.due.coefficient=20"):
        assert line in text.splitlines()
    assert ut.parse_line(text.splitlines()[3]) == ("urgency.user.tag.x.coefficient", 4.25, "# why")
    assert c.saved[ut.project_key("Home")] == 5


def test_old_settings_are_converted_on_save_only(ut):
    old = ("urgency.age=4.0      # default=2.0 *\nurgency.due=12.0     # default=12.0\n"
           "urgency.next=20.0\nurgency.priority.H=8.0\nurgency.overdue=23.0\nurgency.uda=1.0\n"
           "urgency.project.Home=5.0\nurgency.project.Work=1.0\nurgency.tag.x=2\n")
    ut.RC_PATH.write_text(old)
    c = ut.Coefficients()
    want = {"urgency.age.coefficient": 4, "urgency.user.tag.next.coefficient": 20,
            "urgency.uda.priority.H.coefficient": 8, "urgency.user.project.Home.coefficient": 5,
            "urgency.user.tag.x.coefficient": 2}
    assert c.pending == want
    assert ut.RC_PATH.read_text() == old
    c.save()
    assert c.saved == want and c.ineffective() == []
    assert "# not a Taskwarrior setting: urgency.overdue=23" in ut.RC_PATH.read_text()
    assert ut.Coefficients().pending == {}


def test_working_setting_beats_old_one(ut):
    ut.RC_PATH.write_text("urgency.age.coefficient=3\nurgency.age=9\n")
    assert ut.Coefficients().pending == {}


def test_reports_settings_overridden_elsewhere(ut):
    with ut.taskrc.open("a") as f:
        f.write("urgency.due.coefficient=1\n")
    c = ut.Coefficients()
    assert c.value("urgency.due.coefficient") == 1
    c.adjust("urgency.due.coefficient", 5)
    c.save()
    assert c.ineffective() == ["urgency.due.coefficient"]


def define(ut, text):
    with ut.taskrc.open("a") as f:
        f.write(text)


def subset(model, name):
    return next(s for s in model.subsets() if s.name == name)


def test_values_and_counts(ut):
    define(ut, "uda.size.type=numeric\nuda.seen.type=date\nuda.idle.type=string\n")
    add("project:Home.Garden", "+shop", "priority:H", "size:2.5", "due:yesterday", "--", "buy milk")
    add("project:Home", "+shop", "seen:today", "wait:tomorrow", "--", "waiting")
    add("project:Homestead", "--", "other")
    m = ut.Model()
    assert dict(m.values(ut.PROJECTS)) == {"Home": 2, "Home.Garden": 1, "Homestead": 1}
    assert dict(m.values(ut.TAGS)) == {"next": 0, "shop": 2}
    assert dict(m.values(ut.VIRTUAL))["OVERDUE"] == 1
    assert dict(m.values(subset(m, "priority"))) == {ut.ANY: 1, "H": 1, "M": 0, "L": 0}
    assert dict(m.values(subset(m, "size"))) == {ut.ANY: 1, "2.5": 1}
    assert dict(m.values(subset(m, "seen"))) == {ut.ANY: 1}
    assert "idle" not in [s.name for s in m.subsets()]


@pytest.mark.parametrize("name,value", [
    ("projects", "Home"), ("tags", "shop"), ("virtual", "OVERDUE"), ("keywords", "milk"),
    ("priority", "H"), ("size", "2.5"), ("size", None), ("seen", None)])
def test_every_subset_changes_urgency(ut, name, value):
    define(ut, "uda.size.type=numeric\nuda.seen.type=date\n")
    add("project:Home.Garden", "+shop", "priority:H", "size:2.5", "seen:today", "due:2020-01-01",
        "entry:2019-01-01", "--", "buy milk")
    before = urgency()
    m = ut.Model()
    m.coeffs.adjust(subset(m, name).key(value), 5)
    m.coeffs.save()
    assert urgency() == pytest.approx(before + 5, abs=0.01)
    assert value in dict(m.values(subset(m, name)))


def test_virtual_tags_are_all_known_to_task(ut):
    """A name task doesn't treat as virtual would count as a plain tag: add refuses real ones."""
    for tag in ut.VIRTUAL_TAGS:
        out = subprocess.run(["task", "add", f"+{tag}", "--", "x"], capture_output=True, text=True)
        assert "Virtual tags" in out.stderr, tag


def test_unusable_values_are_left_out(ut):
    add("project:a=b", "--", "x")
    assert "a=b" not in dict(ut.Model().values(ut.PROJECTS))


RIGHT = b"\x1bOC"


def test_tui_last_factor_in_a_small_window(tui, ut):
    code, _ = tui([b"\t", b"G", RIGHT, b"w", b"q"], size=(12, 60))
    assert code == 0
    assert "urgency.blocked.coefficient=-4" in ut.RC_PATH.read_text()


@pytest.mark.parametrize("size", [(24, 80), (6, 24), (2, 10)])
def test_tui_starts_at_a_subset(tui, ut, size):
    add("project:Home", "--", "x")
    code, _ = tui([b"=", b"\x15", b"7.5", b"\r", b"w", b"q"], ["urgency", "_projects"], size)
    assert code == 0
    assert "urgency.user.project.Home.coefficient=7.5" in ut.RC_PATH.read_text()


def test_tui_adds_a_keyword_and_asks_before_quitting(tui, ut):
    code, _ = tui([b"a", b"milk", b"\r", RIGHT, b"q", b"j", b"q", b"w"], ["urgency", "keywords"])
    assert code == 0
    assert "urgency.user.keyword.milk.coefficient=1" in ut.RC_PATH.read_text()


def test_tui_discards_on_request(tui, ut):
    code, _ = tui([b"\t", RIGHT, b"q", b"d"])
    assert code == 0 and ut.RC_PATH.read_text() == ""


def test_unknown_subset(tui, ut):
    code, out = tui([], ["urgency", "nope"])
    assert code == 2 and "projects" in out


def screen(ut, name="factors"):
    s = ut.UrgencyScreen(None, ut.Model(), name)
    s.top, s.info_w = 3, 60
    s.scr = type("Scr", (), {"getmaxyx": lambda self: (24, 160)})()
    return s


def test_rows_sort_themselves_under_the_cursor(ut):
    s = screen(ut)
    s.focus = "values"
    s.cursor = [v for v, _ in s.rows].index("age")
    places = []
    for _ in range(14):
        s.handle(ut.curses.KEY_RIGHT)
        assert s.rows[s.cursor][0] == "age"
        places.append(s.cursor)
    assert places == sorted(places, reverse=True) and places[-1] == 0
    for _ in range(25):
        s.handle(ut.curses.KEY_LEFT)
    assert s.rows[s.cursor][0] == "age" and s.cursor == len(s.rows) - 1
    s.handle(ord("u"))
    assert s.rows == s.model.values(s.subset)


def text(ut, s):
    s.idle()
    assert not s.idle_due()
    return [ut._ANSI_RE.sub("", l).strip() for l in s.info[0]], [ut._ANSI_RE.sub("", l).strip() for l in s.info[1]]


def test_task_panel_follows_unsaved_changes(ut):
    add("+a", "project:Home Repair", "--", "tagged one")
    add("due:yesterday", "--", "due one")
    subprocess.run(["task", "2", "modify", "priority:H"], check=True, capture_output=True)
    s = screen(ut)
    info, calc = text(ut, s)
    assert any(l.startswith("Description") and "due one" in l for l in info)
    assert any(l.startswith("due") for l in calc) and calc[-1][0].isdigit()
    assert not any("Modification" in l or "Priority set" in l for l in info + calc)

    s.coeffs.adjust(ut.project_key("Home Repair"), 50)
    assert s.idle_due()
    info, calc = text(ut, s)
    assert any("tagged one" in l for l in info)
    assert any(l.startswith("PROJECT Home Repair") and l.endswith("50") for l in calc)
    assert ut.RC_PATH.read_text() == ""

    s.handle(ord("]"))
    assert any("due one" in l for l in text(ut, s)[0])
    s.handle(ord("["))
    assert s.picked is None and any("tagged one" in l for l in text(ut, s)[0])


def test_task_panel_without_urgency_or_tasks(ut):
    assert text(ut, screen(ut)) == (["no pending tasks"], [])
    add("--", "plain")
    info, calc = text(ut, screen(ut))
    assert any("plain" in l for l in info) and calc == []


def test_short_window_keeps_the_description_and_the_calculation(ut, monkeypatch):
    add("due:yesterday", "--", "buy milk")
    s = screen(ut)
    s.idle()
    shown = []
    monkeypatch.setattr(ut, "addstr_ansi", lambda win, y, x, line, w: shown.append(ut._ANSI_RE.sub("", line)))
    s.draw_info(len(s.info[1]) + 2, 0, 60)
    assert "buy milk" in shown[0] and len(shown) == len(s.info[1]) + 2


@pytest.mark.parametrize("size", [(24, 160), (8, 106), (24, 105)])
def test_tui_with_task_panel(tui, ut, size):
    add("due:yesterday", "--", "buy milk")
    code, out = tui([b"\t", RIGHT, b"]", b"i", b"i", b"q", b"d"], size=size)
    assert code == 0
    assert ("Most urgent task" in out) == (size[1] >= 106)


def test_task_panel_is_as_wide_as_task_info_needs(ut):
    """task info can't be narrower than a UUID and its label: in less, lines were cut off at the edge."""
    add("project:home", "--", "Call the plumber about the dripping kitchen tap")
    s = screen(ut)
    s.info_w = ut.INFO_W[0]
    s.idle()
    lines = [ut._ANSI_RE.sub("", l).rstrip() for l in s.info[0] + s.info[1]]
    assert max(map(len, lines)) <= s.info_w - 2
    assert ut.LEFT_W[0] + 2 + ut.VALUES_MIN_W + ut.INFO_W[0] == 106     # as the README says

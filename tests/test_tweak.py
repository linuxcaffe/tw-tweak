"""The tabs together, the launchers, and the Themes tab's writes."""
import subprocess

import pytest

import tweak_themes
from conftest import REPO

RIGHT = b"\x1bOC"


@pytest.fixture
def themes(box):
    """Two themes of our own, my-dark the default."""
    d = box / ".task" / "themes"
    d.mkdir()
    for name in ("aa-dark", "aa-light"):
        (d / f"{name}.theme").write_text("rule.precedence.color=overdue,tagged,active\n"
                                         "color.overdue=red\ncolor.tagged=blue\ncolor.active=green\n")
    rc = box / ".task" / "config" / "themes.rc"
    rc.write_text(f"include {d}/aa-dark.theme\n")
    with (box / ".taskrc").open("a") as f:
        f.write(f"include {rc}\n")
    return box


def includes(box):
    return [l for l in (box / ".task/config/themes.rc").read_text().splitlines() if l.startswith("include")]


def test_switching_tabs_keeps_unsaved_changes(tui, themes):
    code, out = tui([b"\t", RIGHT, b"2", b"1", b"w", b"q"])
    assert code == 0
    assert "aa-light" in out
    assert "urgency.due.coefficient=13" in (themes / ".task/config/urgency.rc").read_text()


def test_quitting_asks_for_unsaved_changes_in_another_tab(tui, themes):
    # change urgency, go to themes, q: asked about urgency; stay (n), q again, write
    code, _ = tui([b"\t", RIGHT, b"2", b"q", b"n", b"q", b"w"])
    assert code == 0
    assert "urgency.due.coefficient=13" in (themes / ".task/config/urgency.rc").read_text()


def test_quitting_asks_each_tab(tui, themes):
    # precedence moved in themes, urgency changed too: discard one, write the other
    code, _ = tui([b"2", b"\t", b"J", b"1", b"\t", RIGHT, b"q", b"d", b"w"])
    assert code == 0
    assert (themes / ".task/config/urgency.rc").read_text() == ""
    first = (themes / ".task/themes/aa-dark.theme").read_text().splitlines()[0]
    assert first == "rule.precedence.color=tagged,overdue,active"


def test_selecting_and_binding_a_theme(tui, themes):
    code, _ = tui([b"j", b"\r", b"b", b"q"], ["themes", "list"])
    assert code == 0
    assert [l.rsplit("/", 1)[1] for l in includes(themes)] == ["aa-light.theme"]
    assert "report.list.theme=aa-light" in (themes / ".task/config/themes.rc").read_text()


@pytest.mark.parametrize("args,code,says", [
    (["nope"], 2, "urgency, themes"), (["--version"], 0, "tw-tweak"),
    (["themes", "nope"], 1, "not a report"), (["themes", "-l"], 0, "aa-light")])
def test_command_line(tui, themes, args, code, says):
    got, out = tui([], args)
    assert got == code and says in out


def test_a_tab_that_cannot_open_says_so(tui, themes, monkeypatch):
    monkeypatch.setattr(tweak_themes, "THEME_SEARCH_PATHS", [])
    with pytest.raises(tweak_themes.Unavailable):
        tweak_themes.start([])


def test_opens_on_the_tab_used_last(tui, themes):
    state = themes / ".local/state/tw-tweak/tab"
    tui([b"2", b"q"])
    assert state.read_text() == "themes\n"
    _, out = tui([b"q"])                         # no tab named: Themes again
    assert "Preview" in out and state.read_text() == "themes\n"
    tui([b"q"], ["urgency"])                     # a tab named wins, and is the last one now
    assert state.read_text() == "urgency\n"


@pytest.mark.parametrize("last", ["nope", "hooks"])      # unknown; can't open: there is no hooks folder
def test_a_last_tab_that_cannot_open_gives_urgency(tui, themes, last):
    state = themes / ".local/state/tw-tweak/tab"
    state.parent.mkdir(parents=True)
    state.write_text(last)
    code, out = tui([b"q"])
    assert code == 0 and "Subsets" in out and state.read_text() == "urgency\n"


def test_launchers_work_through_a_link(themes):
    link = themes / "theme"
    link.symlink_to(REPO / "tweak-themes")
    out = subprocess.run([str(link), "-l"], capture_output=True, text=True)
    assert "aa-dark" in out.stdout, out.stderr
    out = subprocess.run([str(REPO / "tweak-urgency"), "nope"], capture_output=True, text=True)
    assert out.returncode == 2 and "projects" in out.stderr

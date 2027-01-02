"""The Summary tab: what it says is so, and Enter goes to the place a row is about."""
import subprocess
from types import SimpleNamespace

import pytest

import tweak_summary as ts

DOWN = b"j"


@pytest.fixture
def home(box, monkeypatch):
    task = box / ".task"
    for name in ("hooks", "scripts"):
        (task / name).mkdir()
    (task / "config/.tw_manifest").write_text("need|1.0|~/.task/config/need.rc||\n")
    monkeypatch.setattr(ts, "TASK_DIR", task)
    monkeypatch.setattr(ts, "THEMES_RC", task / "config/themes.rc")
    monkeypatch.setattr(ts.tweak_udas, "TASK_DIR", task)
    monkeypatch.setattr(ts.tweak_reports, "REPORTS_RC", task / "config/reports.rc")
    monkeypatch.setattr(ts.tweak_urgency, "RC_PATH", task / "config/urgency.rc")
    return box


def rc(home, *lines):
    (home / ".taskrc").write_text("\n".join((f"data.location={home}/.task", "confirmation=no", *lines)) + "\n")


def hook(home, name, mode=0o755):
    path = home / ".task/hooks" / name
    path.write_text("#!/bin/sh\ncat\n")
    path.chmod(mode)


def summary(home):
    s = ts.SummaryScreen(SimpleNamespace(getmaxyx=lambda: (24, 120)), home / ".taskrc")
    s.reload()
    if s.idle_due():
        s.idle()
    return s


def rows(s, section):
    return {r.label: r for r in s.panel.items if r.section == section}


def test_nothing_needs_you(home):
    rc(home, "verbose=label,context")
    hook(home, "on-add_a")
    hook(home, "on-exit_b", 0o644)
    s = summary(home)
    assert not rows(s, ts.NEEDS) and ts.NEEDS not in s.panel.rows
    force = rows(s, ts.FORCE)
    assert force["context"].text == "none" and force["hooks"].text == "1 of 2 on"
    assert force["verbosity"].text == "1 of 16 words", "context prints nothing while footnote is off"


def test_what_is_in_force_and_yours(home):
    (home / ".task/config/urgency.rc").write_text("urgency.due.coefficient=13\nurgency.blocking.coefficient=8\n")
    (home / ".task/config/reports.rc").write_text("report.mine.columns=id\n")
    rc(home, "context.home.read=project:home", "context=home", "alias.x=next", "uda.size.type=string",
       "include ~/.task/config/urgency.rc", "include ~/.task/config/reports.rc")
    s = summary(home)
    assert rows(s, ts.FORCE)["context"].text == "home"
    yours = {label: row.text.split()[0] for label, row in rows(s, ts.YOURS).items()}
    assert yours["urgency"] == "1", "8 is Taskwarrior's own value for blocking"
    assert [yours[k] for k in ("reports", "contexts", "aliases", "UDAs")] == ["1"] * 4, "task's own rm and priority don't count"


def test_what_needs_you(home):
    config = home / ".task/config"
    (config / "need.rc").write_text("span=3\n")
    (config / "need.rc.new").write_text("span=4\n")
    (home / ".task/hooks/on-add_gone").symlink_to("nowhere")
    rc(home, "span=2", "include ~/.task/config/need.rc", "alias.list=next", "uda.size.type=string", "uda.size.lable=S",
       "hooks=off")
    needs = [(r.label, r.jump) for r in summary(home).panel.items if r.section == ts.NEEDS]
    assert needs == [("hooks", ("hooks", "hooks")), ("hooks", ("hooks", home / ".task/hooks/on-add_gone")),
                     ("overrides", ("hooks", "overrides")), ("new defaults", ("hooks", "new")),
                     ("aliases", ("aliases", "list")), ("UDAs", ("udas", "size"))]


def test_yours_over_an_apps_is_no_fault(home):
    config = home / ".task/config"
    (config / "need.rc").write_text("urgency.uda.size.coefficient=3\nalias.x=next\n")
    (config / "urgency.rc").write_text("urgency.uda.size.coefficient=5\n")
    rc(home, "uda.size.type=string", "include ~/.task/config/need.rc", "include ~/.task/config/urgency.rc", "alias.x=list")
    assert not rows(summary(home), ts.NEEDS)


def test_a_uda_nothing_defines(home):
    rc(home, "hooks=off", "verbose=nothing", "uda.size.type=string")
    subprocess.run(["task", "add", "one", "size:L"], check=True, capture_output=True)
    rc(home)
    row = rows(summary(home), ts.NEEDS)["UDAs"]
    assert row.text == "size: nothing defines it, and a task has it" and row.jump == ("udas", "size")


def test_a_config_task_cannot_read(home):
    rc(home, "include ~/.task/config/gone.rc")
    s = summary(home)
    assert [r.label for r in s.panel.items] == ["config"] and s.panel.item.jump == ("hooks", "includes")


def test_coming_back_keeps_the_row(home):
    rc(home)
    s = summary(home)
    s.panel.move(3)
    at = s.panel.item.label
    (home / ".task/hooks/on-add_gone").symlink_to("nowhere")        # a group above it, now
    s.reload()
    assert s.panel.item.label == at


def test_opens_first_then_where_you_left(tui, home):
    (home / ".local/state/tw-tweak/tab").unlink()
    rc(home)
    code, out = tui([b"q"])
    assert code == 0 and "In force" in out and "All is well" in out


@pytest.mark.parametrize("keys, says, tab", [
    ([b"\r"], "Context", "contexts"), ([DOWN] * 2 + [b"\r"], "Scripts", "hooks"),
    ([DOWN] * 3 + [b"\r"], "say nothing", "hooks"), ([b"G", b"\r"], "UDAs", "udas")])
def test_enter_goes_there(tui, home, keys, says, tab):
    rc(home, "uda.size.type=string")
    code, out = tui([b"0", *keys, b"q"])
    assert code == 0 and says in out
    assert (home / ".local/state/tw-tweak/tab").read_text() == tab + "\n"


def test_enter_opens_the_overrides(tui, home):
    (home / ".task/config/need.rc").write_text("span=3\n")
    rc(home, "span=2", "include ~/.task/config/need.rc")
    code, out = tui([b"0", b"g", b"\r", b"\x1b", b"0", b"g", b"\r", b"q"])
    assert code == 0 and "An app's file wins over yours: 1" in out


def test_enter_opens_the_alias_at_fault(tui, home):
    rc(home, "alias.aaa=next", "alias.list=next")
    code, out = tui([b"0", b"g", b"\r", b"q"])
    assert code == 0 and "hides task's own list" in out


@pytest.mark.parametrize("size", [(24, 45), (6, 30), (2, 10), (40, 200)])
def test_any_size(tui, home, size):
    rc(home)
    code, _ = tui([b"0", b"G", b"g", b"r", b"q"], ["summary"], size)
    assert code == 0

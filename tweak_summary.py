"""The Summary tab (0): what is in force, whether anything needs you, and what you have made yourself.

Every row is a way in: Enter shows the tab it is about, at that spot (Tab.jump, which the shell acts on, and
the other tab's open_at). Nothing is changed here, and what the other tabs know is asked of them, never worked
out again. It is read afresh whenever it is shown; what aliases and UDAs say takes longer, and comes after.
"""

import argparse
import curses

import tw_app
import tweak_aliases
import tweak_contexts
import tweak_hooks as hooks
import tweak_reports
import tweak_themes
import tweak_udas
import tweak_urgency
from tw_tui import (
    CP_ACTIVE, CP_BASE, CP_DIM, CP_HDR_DIM, CP_HDR_WARN, CP_HEADER, CP_SELECTED, CP_TITLE, CP_WARN, TASK_DIR,
    THEMES_RC, Tab, Unavailable, area, cells, clip, draw_header, draw_status, get_taskrc, init_colors, pad, put,
    scroll_to, ui_mode)
from tweak_overrides import find_overrides
from tweak_verbosity import Verbosity

FORCE, NEEDS, YOURS = "In force", "Needs you", "Yours"
LABEL_W = 12


class Row:
    """jump: the tab it is about, and what open_at is to show there."""

    def __init__(self, section, label, text, *jump):
        self.section, self.label, self.text, self.jump = section, label, text, (*jump, None)[:2]


def count(n, one, more=""):
    return f"{n} {one if n == 1 else more or one + 's'}"


def quick_rows(taskrc, base):
    """What the files and a few calls of task tell."""
    error = tw_app.config_error()
    if error:                                   # no answer of task's means anything now
        return [Row(NEEDS, "config", f"Taskwarrior can't read its config: {error}", "hooks", "includes")]
    contexts, active, kept = tweak_contexts.read_settings()
    theme = tweak_themes.get_active_theme(THEMES_RC, taskrc)
    own_themes = tweak_themes.get_report_themes(THEMES_RC)
    apps, lines = tw_app.app_files(base), list(hooks.rc_lines(taskrc))
    words = Verbosity(lines, apps).rows
    hooks_dir = hooks.get_hooks_dir()
    programs = [p for p in hooks.load_programs(hooks_dir) if p.event != hooks.OTHER]
    off, broken = hooks.hooks_are_off(), [p for p in programs if p.mode is None]
    rows = [
        Row(FORCE, "context", ", ".join(tweak_contexts.members(active, kept)) or "none", "contexts"),
        Row(FORCE, "theme", (theme.stem if theme else "none") +
            (f", and {count(len(own_themes), 'report')} with its own" if len(own_themes) == 1 else
             f", and {len(own_themes)} reports with their own" if own_themes else ""), "themes"),
        Row(FORCE, "hooks", "none run: hooks=off" if off else f"{sum(p.on for p in programs)} of {len(programs)} on",
            "hooks", "hooks"),
        Row(FORCE, "verbosity", f"{sum(w.on and not w.shut for w in words)} of {len(words)} words", "hooks",
            "verbosity")]
    if off and programs:
        rows.append(Row(NEEDS, "hooks", "hooks=off: Taskwarrior runs none of them", "hooks", "hooks"))
    if broken:
        rows.append(Row(NEEDS, "hooks", f"{broken[0].name} is a link to nothing" +
                        (f", and {len(broken) - 1} more" if len(broken) > 1 else ""), "hooks", broken[0].path))
    wrong = [o for o in find_overrides(lines, apps) if o.wrong]
    if wrong:
        rows.append(Row(NEEDS, "overrides", f"{count(len(wrong), 'setting')} of yours undone by an app's file",
                        "hooks", "overrides"))
    new = tw_app.new_defaults(base)
    if new:
        rows.append(Row(NEEDS, "new defaults", f"{len(new)} waiting: {', '.join(n.target.name for n in new)}",
                        "hooks", "new"))
    reports = tweak_reports.REPORTS_RC
    changed = len(tweak_reports.own_reports(reports.read_text())) if reports.exists() else 0
    values, old = tweak_urgency.read_rc()
    moved = sum(v != tweak_urgency.default_for(k) for k, v in {**old, **values}.items())
    return rows + [
        Row(YOURS, "urgency", f"{moved} changed from Taskwarrior's", "urgency"),
        Row(YOURS, "reports", f"{changed} changed or added", "reports"),
        Row(YOURS, "contexts", count(len(contexts), "context"), "contexts")]


def needs(label, wrong):
    """One row for [(name, what is wrong with it)], which goes to the first."""
    return Row(NEEDS, label, wrong[0][1] + (f"   and {len(wrong) - 1} more" if len(wrong) > 1 else ""),
               label.lower(), wrong[0][0])


def slow_rows(taskrc):
    """What the Aliases and UDAs tabs find, by opening them without a screen."""
    aliases = tweak_aliases.AliasesScreen(None, taskrc).aliases
    udas = tweak_udas.UdasScreen(None, taskrc)
    own = sum(bool(a.line) for a in aliases), len(udas.defined & {s.uda for s in udas.found})   # not task's: rm, priority
    rows = []
    # One line of yours over another is no fault here; an app's over yours is under overrides
    wrong = [(a.name, f"{a.name}: {p}") for a in aliases for p in a.problems if not p.startswith("overrides ")]
    if wrong:
        rows.append(needs("aliases", wrong))
    wrong = [(n, f"{n}: {r.key}: {r.problem}") for n in udas.names if n in udas.defined for r in udas.rows(n) if r.problem]
    wrong += [(n, f"{n}: nothing defines it, and {'a task has' if k == 1 else f'{k} tasks have'} it")
              for n, k in udas.orphans.items()]
    if wrong:
        rows.append(needs("UDAs", wrong))
    return rows + [Row(YOURS, "aliases", count(own[0], "alias", "aliases"), "aliases"),
                   Row(YOURS, "UDAs", count(own[1], "UDA"), "udas")]


class SummaryScreen(Tab):
    def __init__(self, scr, taskrc):
        self.scr, self.taskrc, self.base = scr, taskrc, TASK_DIR
        self.panel = hooks.Panel("Summary")
        self.found, self.slow = [], None        # slow: None until idle() has asked
        self.top, self.page = 2, 10

    def reload(self):
        self.found = quick_rows(self.taskrc, self.base)
        self.asked = self.found[0].label == "config"        # nothing more to learn then
        self.lay_out(self.found + (self.slow or [] if not self.asked else []))

    def lay_out(self, rows):
        """Under their headings, the cursor staying on the row it was on."""
        at = self.panel.item
        laid = []
        for section in (NEEDS, FORCE, YOURS):
            group = [r for r in rows if r.section == section]
            laid += [section, *group] if group else []
        self.panel.set(laid)
        same = next((i for i, r in enumerate(laid) if at and not isinstance(r, str) and
                     (r.section, r.label) == (at.section, at.label)), None)
        if same is not None:
            self.panel.cursor = same

    def enter(self):
        init_colors(ui_mode())
        self.scr.bkgd(" ", curses.color_pair(CP_BASE))
        self.reload()

    def idle_due(self):
        return not self.asked

    def idle(self):
        self.asked = True
        self.slow = slow_rows(self.taskrc)
        self.lay_out(self.found + self.slow)

    # ── drawing ──

    def header(self):
        needs = sum(r.section == NEEDS for r in self.panel.items)
        if needs:
            return [(f" {count(needs, 'thing needs', 'things need')} you", curses.color_pair(CP_HDR_WARN) | curses.A_BOLD)]
        if not self.asked:
            return [(" looking…", curses.color_pair(CP_HDR_DIM))]
        return [(" All is well: nothing needs you", curses.color_pair(CP_HEADER) | curses.A_BOLD)]

    def draw(self):
        scr, panel = self.scr, self.panel
        scr.erase()
        h, w = scr.getmaxyx()
        header = [*self.tabs, self.header()]
        draw_header(scr, header)
        self.top = len(header)
        self.page = rows = max(1, h - self.top - 1)
        panel.scroll = scroll_to(panel.cursor, panel.scroll, rows)
        if panel.scroll == panel.cursor and panel.cursor and isinstance(panel.rows[panel.cursor - 1], str):
            panel.scroll -= rows > 1            # keep the heading above the cursor in view
        area(self.top, 0, rows, w - 1, lambda row, col: panel.point(panel.scroll + row), self.roll)
        for y, row in enumerate(panel.rows[panel.scroll:panel.scroll + rows], self.top):
            if isinstance(row, str):
                put(scr, y, 0, f"── {row} ".ljust(w - 1, "─"), curses.color_pair(CP_TITLE) | curses.A_BOLD, w - 1)
                continue
            where = f" → {row.jump[0].capitalize().replace('Udas', 'UDAs')} "
            room = w - 1 - cells(where)
            text = f" {pad(row.label, LABEL_W)} {row.text}"
            if room < LABEL_W + 20:             # a phone: the words matter more
                room, where = w - 1, ""
            attr = curses.color_pair(CP_WARN if row.section == NEEDS else
                                     CP_ACTIVE if row.section == FORCE else CP_BASE)
            here = panel.rows[panel.cursor] is row
            if here:
                attr = curses.color_pair(CP_SELECTED) | curses.A_BOLD
            put(scr, y, 0, pad(clip(text, room), room), attr, room)
            put(scr, y, room, where, attr if here else curses.color_pair(CP_DIM), w - 1 - room)
        draw_status(scr, "  " + (self.message or "↑↓ move  Enter go there  r reread  q quit"), keys=not self.message)
        scr.refresh()

    def handle(self, key):
        self.message = ""
        steps = {curses.KEY_UP: -1, ord("k"): -1, curses.KEY_DOWN: 1, ord("j"): 1,
                 curses.KEY_PPAGE: -self.page, curses.KEY_NPAGE: self.page,
                 curses.KEY_HOME: -10**6, ord("g"): -10**6, curses.KEY_END: 10**6, ord("G"): 10**6}
        if key in (ord("q"), ord("Q"), 27):
            return False
        if key in steps:
            self.panel.move(steps[key])
        elif key in (10, 13, curses.KEY_ENTER, curses.KEY_RIGHT, ord("l")) and self.panel.item:
            self.jump = self.panel.item.jump
        elif key == ord("r"):
            self.slow = None
            self.reload()
            self.message = "reread"
        return True


def start(argv):
    argparse.ArgumentParser(prog="tw-tweak summary", description="What is in force, what needs you, and what is yours."
                            ).parse_args(argv)
    taskrc = get_taskrc()
    if not taskrc.exists():
        raise Unavailable(f"TASKRC not found: {taskrc}")
    return lambda scr: SummaryScreen(scr, taskrc)

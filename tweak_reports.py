"""The Reports tab: change a report's columns, formats, labels, sort and filter, or make a new
one, and see the result on your own tasks as you go.

Changes are kept until w writes them to ~/.task/config/reports.rc, only what differs. The files
that define the reports (Taskwarrior's own, an app's) are never touched: reports.rc is included
after them, and taking a report out of it brings the original back.

i on a column is for its symbols (user.indicator): that part is tweak_symbols.
"""

import argparse
import curses
import re

from tw_app import config_error
from tw_tui import (
    CP_DIM, CP_HDR_DIM, CP_HDR_HL, CP_HDR_WARN, CP_HEADER, CP_LINE, CP_SELECTED, CP_TITLE, CP_WARN, TASK_DIR,
    THEMES_RC, Tab, Unavailable, addstr_ansi, area, ask_key, draw_frame, draw_header, draw_status, get_taskrc,
    init_colors, line_edit, pad, put, rc_path, reset_ansi_pairs, run_editor, scroll_to, task_lines, ui_mode)
from tweak_hooks import load_includes, rc_lines, rewrite
from tweak_symbols import SymbolPage, Symbols
from tweak_themes import _preview_cache, get_active_theme, get_preview, get_report_theme_path

REPORTS_RC = TASK_DIR / "config" / "reports.rc"
FIELDS = ("description", "columns", "labels", "sort", "filter", "context")
HEADER = ("# Changes to Taskwarrior's reports, and new ones, written by tw-tweak.\n"
          "# Included after the files that define them, so what's here wins.\n\n")
SAFE = ("rc.gc=off", "rc.recurrence=no")        # a preview changes nothing in the data
LEFT_W = 24
FILTER_FIELDS = ("filter", "sort", "description", "context")

_LINE_RE = re.compile(r"^\s*report\.([^\s.=]+)\.([^\s.=]+)\s*=\s*(.*?)\s*$")

# ──────────────────────────────────────────────────────────────
# What Taskwarrior knows
# ──────────────────────────────────────────────────────────────

def parse_columns(lines):
    """{column: [formats, the default first]} from `task columns`."""
    result, at, name = {}, None, None
    for line in lines:
        if at is None:
            at = line.find("Supported Formats") if line.startswith("Columns") else None
            continue
        if line.startswith("--"):
            continue
        if line[:1].strip():
            name = line.split()[0]
            result.setdefault(name, [])
        fmt = line[at:].split(" ")[0] if len(line) > at else ""
        if name and re.fullmatch(r"[a-z_]+\*?", fmt):
            if fmt.endswith("*"):
                result[name].insert(0, fmt[:-1])
            elif fmt not in result[name]:
                result[name].append(fmt)
    return result


def read_settings():
    """(reports {name: {field: value}}, {uda: label}), all rc files read."""
    reports, labels = {}, {}
    for line in task_lines("_show"):
        key, _, value = line.partition("=")
        part = key.split(".")
        if len(part) == 3 and part[0] == "report" and part[2] in FIELDS:
            reports.setdefault(part[1], {})[part[2]] = value
        elif len(part) == 3 and part[0] == "uda" and part[2] == "label":
            labels[part[1]] = value
    return {n: r for n, r in reports.items() if r.get("columns")}, labels

# ──────────────────────────────────────────────────────────────
# A report being edited
# ──────────────────────────────────────────────────────────────

def split_list(text):
    return [part.strip() for part in text.split(",")] if text.strip() else []


def split_sort(text):
    """[(column, '+' or '-', break)]; Taskwarrior reads a missing direction as +."""
    result = []
    for part in split_list(text):
        m = re.fullmatch(r"(.*?)([+-]?)(/?)", part)
        if m.group(1):
            result.append((m.group(1), m.group(2) or "+", bool(m.group(3))))
    return result


def join_sort(items):
    return ",".join(name + way + ("/" if brk else "") for name, way, brk in items)


class Report:
    """One report's settings. columns and labels are lists; the rest is text as in the rc."""

    def __init__(self, settings, known):
        self.known = known
        self.text = {f: settings.get(f, "") for f in FIELDS}
        self.columns = split_list(self.text["columns"])
        self.labels = split_list(self.text["labels"])
        if self.labels:                         # task refuses a report whose counts differ
            self.labels = (self.labels + [known.label(c) for c in self.columns[len(self.labels):]])[:len(self.columns)]

    def settings(self):
        return dict(self.text, columns=",".join(self.columns), labels=",".join(self.labels))

    def label(self, i):
        return self.labels[i] if self.labels else ""

    def name_all(self):
        """Labels are all or none: before one is set, the others get what they'd be called."""
        if not self.labels:
            self.labels = [self.known.label(c) for c in self.columns]

    def insert(self, i, column):
        self.columns.insert(i, column)
        if self.labels:
            self.labels.insert(i, self.known.label(column))

    def remove(self, i):
        del self.columns[i]
        if self.labels:
            del self.labels[i]

    def move(self, i, step):
        for items in (self.columns, self.labels):
            if items:
                items[i], items[i + step] = items[i + step], items[i]

    def cycle_format(self, i, step):
        name, _, fmt = self.columns[i].partition(".")
        formats = self.known.columns.get(name, [])
        if len(formats) < 2:
            return False
        at = formats.index(fmt) if fmt in formats else 0
        at = (at + step) % len(formats)
        self.columns[i] = name if at == 0 else f"{name}.{formats[at]}"
        return True

    def cycle_sort(self, i):
        """A column's place in the sort: not in it, up, down, out again."""
        name = self.columns[i].split(".")[0]
        items = [s for s in split_sort(self.text["sort"]) if s[0] != "none"]
        at = next((n for n, s in enumerate(items) if s[0] == name), None)
        if at is None:
            items.append((name, "+", False))
        elif items[at][1] == "+":
            items[at] = (name, "-", items[at][2])
        else:
            del items[at]
        self.text["sort"] = join_sort(items)

    def sort_mark(self, i):
        """'2▼/' beside the second sort column, descending, with a break; '' when it isn't one."""
        name = self.columns[i].split(".")[0]
        for n, (column, way, brk) in enumerate(split_sort(self.text["sort"]), 1):
            if column == name:
                return f"{n}{'▲' if way == '+' else '▼'}{'/' if brk else ''}"
        return ""

    @property
    def uses_context(self):
        return self.text["context"].lower() not in ("0", "n", "no", "f", "false", "off")


class Known:
    """The columns task has, and what the reports there are call them."""

    def __init__(self):
        self.reload()

    def reload(self):
        self.columns = parse_columns(task_lines("rc.verbose=label", "rc.color=off", "rc._forcecolor=off",
                                                "rc.defaultwidth=200", "columns"))
        self.reports, self.uda_labels = read_settings()
        self.seen = {}
        for settings in self.reports.values():
            columns, labels = split_list(settings["columns"]), split_list(settings.get("labels", ""))
            if len(columns) == len(labels):
                for column, label in zip(columns, labels):
                    self.seen.setdefault(column, label)

    def label(self, column):
        name, _, fmt = column.partition(".")
        if fmt == "indicator":                  # one symbol wide
            return self.seen.get(column) or name[0].upper()
        return self.seen.get(column) or self.uda_labels.get(name) or self.seen.get(name) or name.capitalize()

    def complete(self, prefix):
        """For Tab: column names; after a dot, that column's formats."""
        name, dot, fmt = prefix.partition(".")
        if dot:
            return [f"{name}.{f}" for f in self.columns.get(name, []) if f.startswith(fmt)]
        return sorted(c for c in self.columns if c.startswith(prefix))

    def problem(self, column):
        """Why task would refuse a column, or ''."""
        name, dot, fmt = column.partition(".")
        if name not in self.columns:
            return f"task has no column '{name}'"
        if dot and fmt not in self.columns[name]:
            return f"{name} has no format '{fmt}': {', '.join(self.columns[name])}"
        return ""

# ──────────────────────────────────────────────────────────────
# reports.rc
# ──────────────────────────────────────────────────────────────

def changed_fields(settings, base):
    """What to write for a report: the settings that differ from base. Columns and labels go
    together, since task refuses a report with more of one than the other."""
    fields = {f: v for f, v in settings.items() if v != base.get(f, "")}
    if "columns" in fields or "labels" in fields:
        fields.update(columns=settings["columns"], labels=settings["labels"])
    return fields


def set_lines(text, name, fields):
    """reports.rc's text with a report's fields set; the lines there are stay in place."""
    left, out = dict(fields), []
    for line in text.splitlines():
        m = _LINE_RE.match(line)
        if m and m.group(1) == name and m.group(2) in fields:
            if m.group(2) not in left:
                continue                        # set twice: one is enough
            line = rc_line(name, m.group(2), left.pop(m.group(2)))
        out.append(line)
    if left:
        last = next((i for i in reversed(range(len(out)))
                     if (m := _LINE_RE.match(out[i])) and m.group(1) == name), None)
        new = [rc_line(name, f, left[f]) for f in FIELDS if f in left]
        if last is None:
            out += ([""] if out and out[-1].strip() else []) + new
        else:
            out[last + 1:last + 1] = new
    return "\n".join(out) + "\n"


def rc_line(name, field, value):
    return f"report.{name}.{field}=" + value.replace("\\", "\\\\")      # task reads \\ as \


def drop_report(text, name):
    kept = [line for line in text.splitlines()
            if not ((m := _LINE_RE.match(line)) and m.group(1) == name and m.group(2) in FIELDS)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).rstrip("\n") + "\n"


def own_reports(text):
    return {m.group(1) for m in map(_LINE_RE.match, text.splitlines()) if m and m.group(2) in FIELDS}


def find_reports(taskrc):
    """{report: [(file, line number)]}: the files that set it, the one that counts most first, at the
    line for its columns if there is one."""
    found = {}
    for path, i, lines in rc_lines(taskrc):
        m = _LINE_RE.match(lines[i].split("#")[0])
        if m and m.group(2) in FIELDS:
            files = found.setdefault(m.group(1), {})
            at = i if m.group(2) == "columns" or path not in files else files[path]
            files.pop(path, None)               # to the end: read last
            files[path] = at
    return {name: list(files.items())[::-1] for name, files in found.items()}


def include_change(taskrc, target=None):
    """{file: text} that makes taskrc read target, reports.rc if not given; {} when a line is there already (on, or
    switched off in the Hooks tab, which is left alone). It goes at the end of included.rc, or
    into .taskrc, before local.rc: this station's own settings keep the last word."""
    target = target or REPORTS_RC
    found = [i for _, items in load_includes(taskrc) for i in items]
    if any(i.target.resolve() == target.resolve() for i in found):
        return {}
    line = f"include {rc_path(target)}\n"
    included = target.parent / "included.rc"
    if any(i.on and i.target.resolve() == included.resolve() for i in found) and included.exists():
        text = included.read_text()
        return {included: text + ("" if text.endswith("\n") or not text else "\n") + line}
    lines = taskrc.read_text().splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    local = (TASK_DIR / "local.rc").resolve()
    at = next((i.line_no for i in found if i.source == taskrc and i.on and i.target.resolve() == local),
              len(lines))
    return {taskrc: "".join(lines[:at] + [line] + lines[at:])}

# ──────────────────────────────────────────────────────────────
# The tab
# ──────────────────────────────────────────────────────────────

UP, DOWN = (curses.KEY_UP, ord("k")), (curses.KEY_DOWN, ord("j"))
LEFT, RIGHT = (curses.KEY_LEFT, ord("h")), (curses.KEY_RIGHT, ord("l"))
SHIFT_UP, SHIFT_DOWN = (curses.KEY_SR, ord("K")), (curses.KEY_SF, ord("J"))
ENTER = (10, 13, curses.KEY_ENTER)
PANELS = ("reports", "columns", "settings")


class ReportsScreen(Tab):
    def __init__(self, scr, taskrc, name=None):
        self.scr, self.taskrc = scr, taskrc
        self.known = Known()
        self.unsaved = {}                       # name → Report, not written yet
        self.symbols = Symbols(taskrc, REPORTS_RC.parent / "indicators.rc")
        self.page = None                        # a column's symbols, in place of the panels
        self.no_context = False                 # c: preview every context's tasks
        self.undo = {}                          # name → [settings before each change]
        self.focus = "columns" if name else "reports"
        self.message = ""
        self.at = {"reports": 0, "columns": 0, "settings": 0}
        self.scroll = {"reports": 0, "columns": 0}
        self.lines, self.shown = [], None       # the preview, and what it is a preview of
        self.top = 3
        self.reload(name or "next")

    # ── state ──

    @property
    def pending(self):
        """What w would write."""
        return {**self.unsaved, **({"symbols": self.symbols} if self.symbols.changes else {})}

    def reload(self, name=None):
        name = name or self.name
        self.known.reload()
        _preview_cache.clear()
        self.saved_text = REPORTS_RC.read_text() if REPORTS_RC.exists() else ""
        self.own = own_reports(self.saved_text)
        self.files = find_reports(self.taskrc)
        self.symbols.read()
        self.names = sorted(set(self.known.reports) | set(self.unsaved))
        self.select(name)
        self.shown = None

    def select(self, name):
        self.at["reports"] = self.names.index(name) if name in self.names else 0
        self.at["columns"] = 0
        self.open_report()

    def open_report(self):
        name = self.name
        self.report = self.unsaved.get(name) or Report(self.known.reports.get(name, {}), self.known)
        self.at["columns"] = max(0, min(self.at["columns"], len(self.report.columns) - 1))

    @property
    def name(self):
        return self.names[self.at["reports"]]

    def change(self, act):
        """Apply act to the report, keeping what it was for undo. False from act: nothing changed."""
        before = self.report.settings()
        if act() is False or self.report.settings() == before:
            return
        self.undo.setdefault(self.name, []).append(before)
        self.note_pending()

    def note_pending(self):
        base = self.known.reports.get(self.name, {})
        if changed_fields(self.report.settings(), base):
            self.unsaved[self.name] = self.report
        else:
            self.unsaved.pop(self.name, None)

    def undo_last(self):
        stack = self.undo.get(self.name)
        if not stack:
            self.message = "nothing to undo in this report"
            return
        self.report = Report(stack.pop(), self.known)
        if self.name in self.known.reports:
            self.note_pending()
        else:
            self.unsaved[self.name] = self.report
        self.at["columns"] = max(0, min(self.at["columns"], len(self.report.columns) - 1))

    # ── preview ──

    @property
    def preview_name(self):
        """With a - in the name, task takes rc.report.<name>… on its command line for filter text."""
        return "tweakpreview" if "-" in self.name else self.name

    def overrides(self, report=None):
        settings = (report or self.report).settings()
        return [*SAFE, *self.symbols.overrides(), *(["rc.context=none"] if self.no_context else []), *(f"rc.report.{self.preview_name}.{f}={v}" for f, v in settings.items()
                         if f != "context" or v)]

    def preview_key(self):
        return self.name, tuple(self.overrides()), self.preview_size()

    def preview_size(self):
        h, w = self.scr.getmaxyx()
        return w - 1, max(3, h - self.split() - 2)

    def idle_due(self):
        return self.shown != self.preview_key()

    def theme(self):
        """(the theme this report shows in, whether it is the report's own)."""
        own = get_report_theme_path(THEMES_RC, self.name)
        return own or get_active_theme(THEMES_RC, self.taskrc), bool(own)

    def idle(self, report=None):
        cols, rows = self.preview_size()
        theme, _ = self.theme()
        if (report or self.report).columns:
            self.lines = get_preview(self.taskrc, theme or "/dev/null", self.preview_name, cols, rows=rows,
                                     overrides=self.overrides(report))
            if not "".join(self.lines).strip():
                self.lines = ["", "  no tasks match" + self.context_note(report or self.report)]
        else:
            self.lines = ["", "  a report needs a column: a adds one"]
        self.shown = None if report else self.preview_key()

    def context_note(self, report):
        context = "".join(task_lines("_get", "rc.context"))
        if self.no_context or not report.uses_context or context in ("", "none"):
            return ""
        return f" in your context, {context}: c previews without it"

    # ── drawing ──

    def enter(self):
        init_colors(ui_mode())
        _preview_cache.clear()                  # another tab may have changed the settings
        self.shown = None

    def split(self):
        """The row of the line above the preview."""
        h, _ = self.scr.getmaxyx()
        want = max(len(self.report.columns), 8) + 1
        return self.top + max(5, min(want, (h - self.top) * 55 // 100))

    def widths(self):
        """(where the settings panel starts, whether there's room for it)."""
        w = self.scr.getmaxyx()[1]
        right_x = LEFT_W + min(46, max(30, (w - LEFT_W) // 2)) + 1
        return right_x, w - right_x >= 24

    def header(self):
        dim, hdr = curses.color_pair(CP_HDR_DIM), curses.color_pair(CP_HEADER)
        where = "new" if self.name not in self.known.reports else \
            " over ".join(f"{rc_path(path)}:{i + 1}" for path, i in self.files.get(self.name, [])[:2]) \
            or "built into Taskwarrior"
        theme, own = self.theme()
        line = [(" report ", dim), (f" {self.name} ", curses.color_pair(CP_HDR_HL) | curses.A_BOLD),
                (f"  {where}  ", dim), (" theme ", dim), (theme.stem if theme else "none", hdr),
                (" (its own)" if own else "", dim)]
        if self.name in self.unsaved or self.symbols.changes:
            line.append(("  ✱ not written yet", curses.color_pair(CP_HDR_WARN) | curses.A_BOLD))
        line.append((f"   {self.report.text['description']}", hdr))
        return [*self.tabs, line]

    def draw(self):
        self.scr.erase()
        reset_ansi_pairs()
        h, w = self.scr.getmaxyx()
        header = self.header()
        draw_header(self.scr, header)
        self.top = len(header)
        split = self.split()
        right_x, wide = self.widths()
        panels = [(0, "Reports", self.focus == "reports"),
                  (LEFT_W + 1, f"Columns · {len(self.report.columns)}", self.focus == "columns")]
        if wide:
            panels.append((right_x, "Settings", self.focus == "settings"))
        if self.page:
            panels = [(0, self.page.title, True)]
        draw_frame(self.scr, self.top, panels, split)
        rows = split - self.top - 1
        if self.page:
            self.page.draw(self.top + 1, rows, w - 1)
        else:
            self.draw_reports(rows)
            self.draw_columns(LEFT_W + 1, (right_x if wide else w) - LEFT_W - 3, rows)
        if wide and not self.page:
            self.draw_settings(right_x + 1, w - right_x - 2, rows)
        put(self.scr, split, 0, "─" * (w - 1), curses.color_pair(CP_LINE))
        for x, _, _ in panels[1:]:
            put(self.scr, split, x - 1, "┴", curses.color_pair(CP_LINE))
        put(self.scr, split, 1, f" Preview · {self.name}{' · no context' if self.no_context else ''} ", curses.color_pair(CP_TITLE) | curses.A_BOLD)
        for i, line in enumerate(self.lines[:h - split - 2]):
            addstr_ansi(self.scr, split + 1 + i, 0, line, w - 1)
        draw_status(self.scr, " " + (self.message or self.keys()), keys=not self.message)
        self.scr.refresh()

    def row_attr(self, panel, i):
        if i != self.at[panel]:
            return None
        if self.focus == panel:
            return curses.color_pair(CP_SELECTED) | curses.A_BOLD
        return curses.color_pair(CP_TITLE) | curses.A_BOLD

    def list_area(self, panel, x, w, rows):
        area(self.top + 1, x, rows, w, lambda row, col: self.point(panel, self.scroll[panel] + row),
             lambda steps: self.roll(steps, panel))

    def draw_reports(self, rows):
        top = self.scroll["reports"] = scroll_to(self.at["reports"], self.scroll["reports"], rows)
        self.list_area("reports", 0, LEFT_W, rows)
        for y, name in enumerate(self.names[top:top + rows]):
            mark = "✱" if name in self.unsaved else "●" if name in self.own else " "
            put(self.scr, self.top + 1 + y, 0, pad(f" {mark} {name}", LEFT_W - 1), self.row_attr("reports", top + y))

    def draw_columns(self, x, w, rows):
        top = self.scroll["columns"] = scroll_to(self.at["columns"], self.scroll["columns"], rows)
        self.list_area("columns", x, w, rows)
        name_w = max(10, min(max(map(len, self.report.columns), default=0) + 2, w - 12))
        for y, column in enumerate(self.report.columns[top:top + rows]):
            i = top + y
            text = pad(" " + column, name_w - 1) + " " + pad(self.report.label(i), w - name_w - 4) + pad(self.report.sort_mark(i), 4)
            attr = self.row_attr("columns", i)
            if attr is None and self.known.problem(column):
                attr = curses.color_pair(CP_WARN)
            put(self.scr, self.top + 1 + y, x, text, attr)

    def draw_settings(self, x, w, rows):
        y, starts = self.top + 1, []            # the row of each setting
        area(y, x, rows, w, lambda row, col: self.point("settings", sum(s <= row for s in starts) - 1),
             lambda steps: self.roll(steps, "settings"))
        for i, field in enumerate(FILTER_FIELDS):
            starts.append(y - self.top - 1)
            value = ("on: follows the current context" if self.report.uses_context else "off: shows every context") \
                if field == "context" else self.report.text[field] or "none"
            if y >= self.top + 1 + rows:
                return
            put(self.scr, y, x, pad(field.capitalize(), w), self.row_attr("settings", i) or curses.color_pair(CP_DIM))
            y += 1
            while value and y < self.top + 1 + rows:
                put(self.scr, y, x + 2, value[:w - 2])
                value, y = value[w - 2:], y + 1

    def keys(self):
        if self.page:
            return self.page.keys()
        here = {"reports": "n new from this  R back to the original  e its file",
                "columns": "←→ format  = label  a add  x remove  J/K move  s sort  i symbols",
                "settings": "Enter edit"}[self.focus]
        return f"{here}  Tab panel  [ ] report  c context  u undo  w write  r reread  q quit"

    # ── editing ──

    def ask(self, prompt, initial="", complete=None, seps=" ", preview=None):
        """line_edit on the status row. preview(text) → a Report to show while typing."""
        h, _ = self.scr.getmaxyx()

        def on_idle(text):
            self.idle(preview(text))
            self.draw()
        text = line_edit(self.scr, h - 1, prompt, initial, complete, seps, on_idle if preview else None)
        self.shown = None
        if text is not None and "#" in text:
            self.message = "not changed: Taskwarrior reads # as the start of a comment"
            return None
        return text if text is None else text.strip()

    def with_text(self, field):
        def make(text):
            return Report(dict(self.report.settings(), **{field: text}), self.known)
        return make

    def add_column(self):
        text = self.ask(" add a column (Tab lists them; name.format): ", complete=self.known.complete)
        if not text:
            return
        problem = self.known.problem(text)
        if problem:
            self.message = problem
            return
        name, _, fmt = text.partition(".")
        if fmt == self.known.columns[name][0]:
            text = name                         # the default format goes without saying
        i = self.at["columns"] + 1 if self.report.columns else 0
        self.change(lambda: self.report.insert(i, text))
        self.at["columns"] = i
        key = self.symbols.key(name) if fmt == "indicator" else None
        if key and not self.symbols.get(key) and not any(map(self.symbols.get, self.keys_of(name))):
            self.message = f"{name} has no symbol yet: i picks one"

    def keys_of(self, name):
        return [self.symbols.key(name, value) for value in self.symbols.values(name)]

    def open_symbols(self):
        name = self.report.columns[self.at["columns"]].split(".")[0]
        if self.symbols.key(name):
            self.page = SymbolPage(self, name)
        else:
            self.message = f"{name} has no symbol: start, tags, depends, recur and your own columns (UDAs) do"

    def open_file(self, which):
        files = self.files.get(self.name, [])
        if len(files) <= which:
            self.message = f"{self.name} is set in one file: e opens it" if files else \
                f"{self.name} is built into Taskwarrior: no file to open" if self.name in self.known.reports else \
                f"{self.name} isn't written yet"
            return
        path, line = files[which]
        editor, error = run_editor(self.scr, path, line + 1)
        self.enter()
        self.reload()
        broken = config_error()
        self.message = error or (f"Taskwarrior can't read its config now: {broken}" if broken else
                                 f"back from {editor}: {rc_path(path)} reread")

    def edit_label(self):
        i = self.at["columns"]
        column = self.report.columns[i]
        text = self.ask(f" label for {column}: ", self.report.label(i) or self.known.label(column))
        if text is None:
            return
        if "," in text or not text:
            self.message = "not changed: a label can't be empty or have a comma"
            return

        def act():
            self.report.name_all()
            self.report.labels[i] = text
        self.change(act)

    def edit_setting(self):
        field = FILTER_FIELDS[self.at["settings"]]
        if field == "context":
            text = "0" if self.report.uses_context else "1"
        else:
            complete = (lambda p: sorted(c for c in self.known.columns if c.startswith(p))) if field == "sort" else None
            text = self.ask(f" {field}: ", self.report.text[field], complete, " ,",
                            self.with_text(field) if field != "description" else None)
        if text is not None:
            self.change(lambda: self.report.text.update({field: text}))

    def new_report(self):
        name = self.ask(f" name for a new report, starting as a copy of {self.name}: ")
        if not name:
            return
        taken = set(task_lines("_commands")) | set(task_lines("_aliases")) | set(self.names)
        if not re.fullmatch(r"[A-Za-z][\w-]*", name):
            self.message = "not a report name: letters, digits, - and _, starting with a letter"
        elif name in taken:
            self.message = f"task already has a report or command called {name}"
        else:
            settings = dict(self.report.settings(), description=f"{self.name}, changed")
            self.unsaved[name] = Report(settings, self.known)
            self.names = sorted([*self.names, name])
            self.select(name)
            self.focus = "columns"
            self.message = f"{name} is a copy of the report you were on; w writes it"

    def revert(self):
        """Take the report out of reports.rc: its own definition counts again."""
        name = self.name
        if name not in self.own and name not in self.unsaved:
            self.message = f"{name} is as its own file has it"
            return
        key = ask_key(self.scr, f"  take your changes to {name} out"
                                f"{' of reports.rc' if name in self.own else ''}?   y yes · any other key no")
        if key != ord("y"):
            return
        self.unsaved.pop(name, None)
        self.undo.pop(name, None)
        if name in self.own:
            rewrite({REPORTS_RC: drop_report(REPORTS_RC.read_text(), name)})
        self.reload(name)
        self.message = f"{name} is back to its original" if name in self.known.reports else f"{name} is gone"

    def write(self):
        if not self.pending:
            self.message = "nothing to write"
            return
        empty = [n for n, r in self.unsaved.items() if not r.columns]
        if empty:
            self.message = f"not written: {', '.join(empty)} has no columns"
            return
        try:
            symbols = self.write_symbols() if self.symbols.changes else ""
        except OSError as e:
            self.message = f"not written: {e}"
            return
        if not self.unsaved:
            self.reload()
            self.message = symbols
            return
        text = REPORTS_RC.read_text() if REPORTS_RC.exists() else HEADER
        wanted = {}
        for name, report in self.unsaved.items():
            wanted[name] = changed_fields(report.settings(), self.known.reports.get(name, {}))
            if name not in self.known.reports:
                wanted[name] = {f: v for f, v in wanted[name].items() if v}
            text = set_lines(text, name, wanted[name])
        try:
            rewrite({REPORTS_RC: text, **include_change(self.taskrc)})
        except OSError as e:
            self.message = f"not written: {e}"
            return
        self.unsaved, self.undo = {}, {}
        self.reload()
        self.lost_reports(wanted)
        if "not in effect" in symbols:
            self.message = symbols

    def write_symbols(self):
        """Write the symbols; what to say about it."""
        lost = self.symbols.write(lambda path: include_change(self.taskrc, path))
        if self.page:
            self.page.reload()
        return "symbols written" if not lost else \
            f"written, but not in effect: {', '.join(lost)}: a later file sets it, or indicators.rc isn't included"

    def lost_reports(self, wanted):
        lost = [name for name, fields in wanted.items()
                if any(self.known.reports.get(name, {}).get(f, "") != v for f, v in fields.items())]
        self.message = f"written to {rc_path(REPORTS_RC)}" if not lost else \
            f"written, but not in effect for {', '.join(lost)}: a later file sets it, or reports.rc isn't included"

    def may_quit(self):
        if not self.pending:
            return True
        key = ask_key(self.scr, f"  unsaved: {', '.join(self.pending)}   "
                                "w write · d discard · any other key stays")
        if key == ord("w"):
            self.write()
        elif key == ord("d"):
            self.unsaved, self.symbols.changes, self.symbols.undo = {}, {}, []
        return not self.pending

    # ── keys ──

    def count(self, panel):
        return {"reports": len(self.names), "columns": len(self.report.columns), "settings": len(FILTER_FIELDS)}[panel]

    def point(self, panel, i):
        """Put the cursor on row i of a panel; False if it has none."""
        self.focus = panel
        if i >= self.count(panel):
            return False
        self.move(i - self.at[panel])
        return True

    def move(self, step):
        count = self.count(self.focus)
        self.at[self.focus] = max(0, min(count - 1, self.at[self.focus] + step))
        if self.focus == "reports":
            self.at["columns"] = 0
            self.open_report()

    def handle(self, key):
        self.message = ""
        if self.page and key not in map(ord, "qwrc"):
            if self.page.handle(key) is False:
                self.page = None
            return True
        columns = self.focus == "columns" and bool(self.report.columns)
        i = self.at["columns"]
        if key in (ord("q"), 27):
            return False
        elif key in (9, curses.KEY_BTAB):
            panels = PANELS if self.widths()[1] else PANELS[:2]
            at = panels.index(self.focus) if self.focus in panels else 0
            self.focus = panels[(at + (1 if key == 9 else -1)) % len(panels)]
        elif key in UP + DOWN:
            self.move(-1 if key in UP else 1)
        elif key in (curses.KEY_PPAGE, curses.KEY_NPAGE):
            self.move(-10 if key == curses.KEY_PPAGE else 10)
        elif key in (ord("["), ord("]")):
            self.at["reports"] = (self.at["reports"] + (1 if key == ord("]") else -1)) % len(self.names)
            self.at["columns"] = 0
            self.open_report()
        elif columns and key in LEFT + RIGHT:
            def act():
                return self.report.cycle_format(i, 1 if key in RIGHT else -1)
            before = self.report.columns[i]
            self.change(act)
            if self.report.columns[i] == before:
                self.message = f"{before.split('.')[0]} has only one format"
        elif columns and key in SHIFT_UP + SHIFT_DOWN:
            step = -1 if key in SHIFT_UP else 1
            if 0 <= i + step < len(self.report.columns):
                self.change(lambda: self.report.move(i, step))
                self.at["columns"] = i + step
        elif columns and key in (ord("x"), curses.KEY_DC):
            self.change(lambda: self.report.remove(i))
            self.at["columns"] = max(0, min(i, len(self.report.columns) - 1))
        elif columns and key == ord("s"):
            self.change(lambda: self.report.cycle_sort(i))
        elif columns and key in (ord("="), *ENTER):
            self.edit_label()
        elif columns and key == ord("i"):
            self.open_symbols()
        elif key in (ord("e"), ord("E")):
            self.open_file(int(key == ord("E")))
        elif self.focus == "columns" and key == ord("a"):
            self.add_column()
        elif self.focus == "settings" and key in (ord("="), *ENTER):
            self.edit_setting()
        elif self.focus == "reports" and key in ENTER + RIGHT:
            self.focus = "columns"
        elif self.focus == "reports" and key == ord("n"):
            self.new_report()
        elif self.focus == "reports" and key == ord("R"):
            self.revert()
        elif key == ord("c"):
            self.no_context = not self.no_context
        elif key == ord("u"):
            self.undo_last()
        elif key == ord("w"):
            self.write()
        elif key == ord("r"):
            self.reload()
            self.message = "reread" + ("; your unsaved changes are kept" if self.pending else "")
        return True


def start(argv):
    parser = argparse.ArgumentParser(prog="tw-tweak reports",
                                     description="Build reports: columns, formats, labels, sort and filter.")
    parser.add_argument("report", nargs="?", help="the report to start at (default: next)")
    args = parser.parse_args(argv)
    taskrc = get_taskrc()
    if not taskrc.exists():
        raise Unavailable(f"TASKRC not found: {taskrc}")
    reports, _ = read_settings()
    if not reports:
        raise Unavailable("task lists no reports")
    if args.report and args.report not in reports:
        raise Unavailable(f"task has no report '{args.report}'")
    return lambda scr: ReportsScreen(scr, taskrc, args.report)

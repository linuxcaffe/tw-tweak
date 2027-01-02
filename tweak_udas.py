"""The UDAs tab: every user defined attribute with all its settings, set or not, and the file and
line each comes from.

Settings are changed in the editor, which E opens at the line. For one that isn't set, the line is
put in first, beside its kin, and taken out again if it comes back empty. n makes a new UDA.
"""

import argparse
import curses
import difflib
import re

from tw_app import app_files, config_error, find_app, is_secret, kept_by_hook
from tw_tui import (
    CP_ACTIVE, CP_DIM, CP_HDR_HL, CP_HDR_WARN, CP_HEADER, CP_LINE, CP_SELECTED, CP_TITLE, CP_WARN, TASK_DIR, Tab,
    Unavailable, area, cells, clip, draw_frame, draw_header, draw_status, get_taskrc, init_colors, line_edit, pad,
    put, rc_path, reset_ansi_pairs, run_editor, scroll_to, task_lines, ui_mode)
from tweak_contexts import DOWN, ENTER, LEFT, RIGHT, UP, wrap_text
from tweak_hooks import Changed, put_back, rc_lines, resolve_include, rewrite

LOOK = ("rc.gc=off", "rc.recurrence=no", "rc.context=none", "rc.verbose=nothing", "rc.color=off",
        "rc.defaultwidth=1000")
TYPES = ("string", "numeric", "date", "duration")
DEFINITION = {"type": ", ".join(TYPES),
              "label": "the column's heading in reports",
              "values": "the only values allowed, highest first; an empty one allows none",
              "default": "what a new task gets when you don't give one",
              "indicator": "the symbol in a NAME.indicator column"}
MAX_VALUES = 12         # more different values in use than this aren't a set worth settings of their own

_KEY_RE = re.compile(r"^\s*((?:urgency\.|color\.)?uda\.([^.=\s]+)(?:\.([^=]*?))?)\s*=(.*)$")
_INC_RE = re.compile(r"^\s*include\s+(.+?)\s*$")

# ──────────────────────────────────────────────────────────────
# What the rc files and task say
# ──────────────────────────────────────────────────────────────

class Setting:
    """One uda.*, urgency.uda.* or color.uda.* line."""

    def __init__(self, path, line_no, match, kept):
        self.path, self.line_no, self.kept = path, line_no, kept
        self.key, self.uda, self.value = match.group(1), match.group(2), match.group(4).strip()

    @property
    def where(self):
        return f"{self.path.name}:{self.line_no + 1}"


class Row:
    """A setting a UDA has or could have."""

    def __init__(self, key, label, about, problem=""):
        self.key, self.label, self.about, self.problem = key, label, about, problem


def find_settings(taskrc):
    """[Setting] in the order task reads them: of those with one key, the last counts."""
    found = []
    for path, i, lines in rc_lines(taskrc):
        m = _KEY_RE.match(lines[i].split("#")[0])
        if m:
            found.append(Setting(path, i, m, kept_by_hook(lines, i)))
    return found


def usage():
    """({defined UDA: tasks that have it}, {orphan: tasks that have it}) from `task udas`."""
    tables, at = ({}, {}), None
    for line in task_lines(*LOOK, "udas"):
        m = re.match(r"^(\S+)\s.*?(\d+)\s*$", line)
        if re.match(r"^Orphan UDA\s", line):
            at = tables[1]
        elif re.match(r"^Name\s+Type\s", line):
            at = tables[0]
        elif m and at is not None:
            at[m.group(1)] = int(m.group(2))
    return tables


def split_key(key):
    """(kind, uda, value it is for or '', the setting's name) of a key task knows, else None."""
    m = _KEY_RE.match(key + "=")
    rest = m.group(3) or ""
    if key.startswith("color."):
        return "color", m.group(2), rest, "color"
    value, _, name = rest.rpartition(".")
    if key.startswith("urgency."):
        return ("urgency", m.group(2), value, name) if name == "coefficient" else None
    if name == "indicator" or not value and name in DEFINITION:
        return "uda", m.group(2), value, name
    return None


def meant(key):
    """What a setting task doesn't know was probably meant to be, or ''."""
    known = ["coefficient"] if key.startswith("urgency.") else list(DEFINITION)
    return next(iter(difflib.get_close_matches(key.rpartition(".")[2].lower(), known, 1)), "")


def new_line_at(lines, path):
    """Where a new UDA goes in a file: after the UDAs there, else before local.rc, whose settings
    keep the last word, else at the end."""
    ours = [i for i, l in enumerate(lines) if re.match(r"^\s*uda\.[^=]*=", l)]
    if ours:
        return ours[-1] + 1
    local = (TASK_DIR / "local.rc").resolve()
    return next((i for i, l in enumerate(lines) if (m := _INC_RE.match(l.split("#")[0]))
                 and resolve_include(path, m.group(1)).resolve() == local), len(lines))


def split_lines(text):
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    return lines

# ──────────────────────────────────────────────────────────────
# The tab
# ──────────────────────────────────────────────────────────────

class UdasScreen(Tab):
    def __init__(self, scr, taskrc, name=None):
        self.scr, self.taskrc = scr, taskrc
        self.focus, self.message = "udas", ""
        self.at = {"udas": 0, "settings": 0}
        self.scroll = {"udas": 0, "settings": 0}
        self.top, self.page = 0, 10
        self.undo = []                          # (what it was, the function that takes it back)
        self.names = []
        self.reload(name)

    # ── state ──

    def reload(self, name=None):
        name = name or self.name
        key = self.row.key if self.row else None
        self.values = {}                        # setting → value, as task has them
        for line in task_lines(*LOOK, "_show"):
            k, eq, value = line.partition("=")
            if eq and re.match(r"(urgency\.|color\.)?uda\.", k):
                self.values[k] = value
        self.found = find_settings(self.taskrc)
        self.apps = app_files(TASK_DIR)
        self.columns = task_lines("_columns")
        self.counts, self.orphans = usage()
        self.used = {}                          # UDA → the values its tasks have
        self.defined = {k.split(".")[1] for k, v in self.values.items() if re.fullmatch(r"uda\.[^.]+\.type", k) and v}
        others = {s.uda for s in self.found} | set(self.orphans)
        self.names = sorted(self.defined, key=str.lower) + sorted(others - self.defined, key=str.lower)
        self.at["udas"] = self.names.index(name) if name in self.names else \
            max(0, min(self.at["udas"], len(self.names) - 1))
        self.flagged = {n for n in self.names if n in self.orphans or
                        n in self.defined and any(r.problem or self.overridden(r.key) for r in self.rows(n))}
        self.look_up()
        self.select(key)

    @property
    def name(self):
        return self.names[self.at["udas"]] if self.names else ""

    @property
    def row(self):
        rows = self.rows()
        return rows[min(self.at["settings"], len(rows) - 1)] if rows else None

    def select(self, key):
        """Keep the cursor on the setting it was on."""
        keys = [r.key for r in self.rows()]
        self.at["settings"] = keys.index(key) if key in keys else max(0, min(self.at["settings"], len(keys) - 1))

    def look_up(self):
        """The values the selected UDA's tasks have, when they are few."""
        name = self.name
        if name in self.defined and name not in self.used:
            found = task_lines(*LOOK, "_unique", name) if self.values.get(f"uda.{name}.type") == "string" else []
            self.used[name] = found if len(found) <= MAX_VALUES else []

    def idle_due(self):
        return self.name in self.defined and self.name not in self.used

    def idle(self):
        key = self.row.key if self.row else None
        self.look_up()
        self.select(key)

    def lines_of(self, key):
        return [s for s in self.found if s.key == key]

    def overridden(self, key):
        """The lines that another one overrides with a different value. The same said twice is fine."""
        lines = self.lines_of(key)
        return [s for s in lines[:-1] if s.value != lines[-1].value]

    def rows(self, name=None):
        """Every setting the UDA has or could have."""
        name = name or self.name
        if not name:
            return []
        keys = [s.key for s in self.found if s.uda == name]
        keys += [k for k in self.values if (m := _KEY_RE.match(k + "=")) and m.group(2) == name]
        parts = {k: split_key(k) for k in dict.fromkeys(keys)}
        ours = name in self.defined or name in self.orphans or any(parts.values())
        rows = []
        if ours:
            rows = [Row(f"uda.{name}.{p}", p, about.replace("NAME", name)) for p, about in DEFINITION.items()]
            rows += [Row(f"urgency.uda.{name}.coefficient", "urgency", "added to the urgency of a task that has any value"),
                     Row(f"color.uda.{name}", "color", "for a task that has any value"),
                     Row(f"color.uda.{name}.none", "color, without", "for a task that has no value")]
        allowed = [v for v in self.values.get(f"uda.{name}.values", "").split(",") if v]
        default = self.values.get(f"uda.{name}.default")
        if allowed and default and default not in allowed:
            next(r for r in rows if r.label == "default").problem = "not one of the values allowed"
        with_own = [p[2] for p in parts.values() if p and p[2] and (p[0], p[2]) != ("color", "none")]
        for value in dict.fromkeys(allowed + with_own + self.used.get(name, [])):
            rows += [Row(f"uda.{name}.{value}.indicator", f"{value}: indicator", f"the symbol for {value}; needs Taskwarrior 2.7"),
                     Row(f"urgency.uda.{name}.{value}.coefficient", f"{value}: urgency", f"added to the urgency of a task with {value}"),
                     Row(f"color.uda.{name}.{value}", f"{value}: color", f"for a task with {value}")]
        for key, known in parts.items():
            if not known:
                hint = meant(key) if ours else ""
                rows.append(Row(key, key.partition(f"uda.{name}.")[2] or key, "",
                                "task ignores this" + (f": {hint}?" if hint else "") if ours else ""))
        return rows

    # ── places ──

    def home(self, name=None):
        """The line that defines the UDA, or None."""
        name = name or self.name
        lines = self.lines_of(f"uda.{name}.type") or \
            [s for s in self.found if s.uda == name and s.key.startswith("uda.")]
        return lines[-1] if lines else None

    def place(self, key):
        """(file, line number) for a setting that has no line: after the UDA's others of its kind,
        else after its definition."""
        kind, name, _, what = split_key(key)
        kin = [s for s in self.found if s.uda == name and s.path.suffix != ".theme" and (p := split_key(s.key))
               and p[0] == kind and (kind != "uda" or what == p[3] == "indicator")]
        home = self.home(name)
        if not kin and home:
            kin = [s for s in self.found if s.uda == name and s.path == home.path and s.key.startswith("uda.")]
        if kin:
            return kin[-1].path, kin[-1].line_no + 1
        return self.taskrc, new_line_at(self.taskrc.read_text().splitlines(), self.taskrc)

    # ── drawing ──

    def open_at(self, name):
        self.reload(name)

    def enter(self):
        init_colors(ui_mode())

    def header(self):
        line = [(f" {len(self.defined)} UDAs ", curses.color_pair(CP_HDR_HL) | curses.A_BOLD)]
        if self.flagged:
            line.append((f"  ! worth a look: {', '.join(n for n in self.names if n in self.flagged)}",
                         curses.color_pair(CP_HDR_WARN) | curses.A_BOLD))
        line.append((" ", curses.color_pair(CP_HEADER)))
        return [*self.tabs, line]

    def kind(self, name):
        if name in self.defined:
            return self.values.get(f"uda.{name}.type", "")
        return "undefined" if name in self.orphans else "no type"

    def narrow(self):
        """No room for the types and the files: the notes below say them."""
        return self.scr.getmaxyx()[1] < 80

    def left_width(self):
        w = self.scr.getmaxyx()[1]
        return min(max([cells(n) for n in self.names] + [8]) + (10 if self.narrow() else 20), max(20, w * 45 // 100))

    def draw(self):
        self.scr.erase()
        reset_ansi_pairs()
        h, w = self.scr.getmaxyx()
        header = self.header()
        draw_header(self.scr, header)
        self.top = len(header)
        left = self.left_width()
        draw_frame(self.scr, self.top, [(0, "UDAs", self.focus == "udas"),
                                        (left + 1, self.name or "None yet", self.focus == "settings")])
        rows = max(0, h - self.top - 2)
        self.page = max(1, rows - 1)
        self.draw_udas(left, rows)
        self.draw_settings(left + 1, w - left - 2, rows)
        draw_status(self.scr, " " + (self.message or self.keys()), keys=not self.message)
        self.scr.refresh()

    def draw_udas(self, width, rows):
        if not self.names:
            put(self.scr, self.top + 1, 1, "n makes your first UDA", curses.color_pair(CP_DIM), width - 1)
        self.scroll["udas"] = first = scroll_to(self.at["udas"], self.scroll["udas"], rows)
        area(self.top + 1, 0, rows, width, lambda row, col: self.point("udas", first + row),
             lambda steps: self.roll(steps, "udas"))
        for y, name in enumerate(self.names[first:first + rows]):
            count = self.counts.get(name, self.orphans.get(name, ""))
            kind = "" if self.narrow() else f" {self.kind(name):<9}"
            text = pad(f" {'!' if name in self.flagged else ' '} {name}", width - 6 - len(kind)) + f"{kind}{count:>5}"
            attr = curses.color_pair(CP_WARN) if name in self.flagged else \
                None if name in self.defined else curses.color_pair(CP_DIM)
            if first + y == self.at["udas"]:
                attr = curses.color_pair(CP_SELECTED if self.focus == "udas" else CP_TITLE) | curses.A_BOLD
            put(self.scr, self.top + 1 + y, 0, pad(text, width), attr)

    def app(self, path):
        name = find_app(path, self.apps)
        return f"  · {name}" if name else ""

    def details(self, row=None):
        """What there is to say about a setting, or about the UDA when row is None."""
        if row is None:
            name, home = self.name, self.home()
            if name in self.orphans:
                return [f"{self.orphans[name]} tasks have {name}, but nothing defines it: n does"]
            if name not in self.defined:
                return [f"no uda.{name}.type, so not a UDA to task: another program's settings, or a misspelled name"]
            out = [f"{self.kind(name)}, defined in {rc_path(home.path)}, line {home.line_no + 1}{self.app(home.path)}" if home else f"{self.kind(name)}, built into task"]
            return out + ([f"in use: {', '.join(self.used[name])}"] if self.used.get(name) else [])
        out, lines = [row.key + (f": {row.about}" if row.about else "")], self.lines_of(row.key)
        if lines:
            last, different = lines[-1], self.overridden(row.key)
            out.append(f"{rc_path(last.path)}, line {last.line_no + 1}{self.app(last.path)}" +
                       ("  ⚙ written by a hook" if last.kept else ""))
            if different:
                out.append("! overrides " + ", ".join(f"{s.value or 'empty'} ({s.where})" for s in different))
            same = [s.where for s in lines[:-1] if s not in different]
            if same:
                out.append(f"also in {', '.join(same)}, the same")
        elif row.key in self.values:
            out.append("task's own default")
        else:
            path, line = self.place(row.key)
            out.append(f"not set; E adds it to {rc_path(path)}, line {line + 1}")
        return out + ([f"! {row.problem}"] if row.problem else [])

    def draw_settings(self, x, w, rows):
        if not self.name or w < 4:
            return
        settings = self.rows()
        at = min(self.at["settings"], max(0, len(settings) - 1))
        inside = self.focus == "settings"
        notes = [part for text in self.details(self.row if inside else None) for part in wrap_text(text, w - 2)]
        notes = notes[:max(0, rows // 2)]
        room = max(1, rows - len(notes) - 1)
        self.scroll["settings"] = first = max(0, min(scroll_to(at, self.scroll["settings"], room), len(settings) - room))
        area(self.top + 1, x, room, w, lambda row, col: self.point("settings", first + row),
             lambda steps: self.roll(steps, "settings"))
        label_w = min(max([cells(r.label) for r in settings] + [0]) + 5, w * 2 // 3)
        where_w = 0 if self.narrow() else min(max([cells(self.where(r)) for r in settings] + [0]) + 1, w // 3)
        for y, row in enumerate(settings[first:first + room]):
            is_set = row.key in self.values
            bad = row.problem or self.overridden(row.key)
            value = (self.values[row.key] or "empty") if is_set else "·"
            text = pad(clip(f" {'!' if bad else ' '} {row.label}", label_w - 1), label_w) + \
                pad(clip(value, w - label_w - where_w - 1), w - label_w - where_w) + clip(self.where(row), where_w)
            attr = curses.color_pair(CP_WARN if bad else CP_ACTIVE if is_set else CP_DIM)
            if inside and first + y == at:
                attr = curses.color_pair(CP_SELECTED) | curses.A_BOLD
            put(self.scr, self.top + 1 + y, x, pad(text, w), attr)
        if rows > len(notes) + 1:
            put(self.scr, self.top + 1 + room, x, "─" * w, curses.color_pair(CP_LINE))
            for y, text in enumerate(notes):
                put(self.scr, self.top + 2 + room + y, x + 1, text,
                    curses.color_pair(CP_WARN) if text.startswith("!") else None, w - 1)

    def where(self, row):
        lines = self.lines_of(row.key)
        return lines[-1].where if lines else "task" if row.key in self.values else ""

    def keys(self):
        here = {"udas": "Enter its settings  E open its file", "settings": "E edit at the line  Tab back"}[self.focus]
        return f"{here}  n new  u undo  r reread  q quit"

    # ── changing ──

    def open_file(self):
        """The editor at the selected line; a setting without one gets it first."""
        row = self.row if self.focus == "settings" else None
        line = (self.lines_of(row.key) or [None])[-1] if row else self.home()
        if not line and not row:
            self.message = f"nothing defines {self.name}: n does" if self.name in self.orphans else \
                "it has no line in your files: Enter, then E on a setting adds one"
            return
        blank = "" if line else f"{row.key}=\n"
        try:
            path, at = (line.path, line.line_no) if line else self.place(row.key)
            path = path.resolve()               # through a link, so it stays one
            before = path.read_bytes()
            if blank:
                lines = split_lines(before.decode())
                lines.insert(at, blank)
                path.write_text("".join(lines))
            try:
                editor, error = run_editor(self.scr, path, at + 1)
            finally:
                if blank:
                    self.drop_blank(path, blank, before)
            after = path.read_bytes()
        except (OSError, UnicodeDecodeError) as e:
            self.message = str(e)
            return
        self.enter()
        if after != before:
            self.undo.append((f"edit of {path.name}", put_back(path, before, after)))
        self.reload()
        broken = config_error()
        self.message = error or (f"Taskwarrior can't read its config now: {broken}   u undoes the edit" if broken else
                                 f"{path.name} unchanged" if after == before else f"{path.name} saved and reread")

    @staticmethod
    def drop_blank(path, blank, before):
        """Take the line put in for the editor out again, if nothing was filled in."""
        lines = split_lines(path.read_text())
        if blank in lines:
            lines.remove(blank)
            old = before.decode()
            path.write_text(old if lines == split_lines(old) else "".join(lines))

    def ask(self, prompt, initial="", choices=()):
        """The text typed, or None for Esc or something task can't have in a setting."""
        text = line_edit(self.scr, self.scr.getmaxyx()[0] - 1, prompt, initial,
                         (lambda prefix: [c for c in choices if c.startswith(prefix)]) if choices else None, "")
        if text is not None and "#" in text:
            self.message = "not made: Taskwarrior reads # as the start of a comment"
            return None
        return text if text is None else text.strip()

    def name_problem(self, name):
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
            return f"'{name}' can't be a UDA's name: letters, digits and _ (task doesn't read a-b:value)"
        if name in self.defined:
            return f"there is a UDA {name} already"
        return f"{name} is one of task's own attributes" if name in self.columns else ""

    def new_uda(self):
        name = self.ask(" name for a new UDA: ", self.name if self.name in self.orphans else "")
        if not name:
            return
        self.message = self.name_problem(name)
        if self.message:
            return
        kind = self.ask(f" {name}'s type (Tab: {', '.join(TYPES)}): ", "", TYPES)
        if kind is None:
            return
        kind = kind or "string"
        if kind not in TYPES:
            self.message = f"not made: a type is {', '.join(TYPES)}"
            return
        label = self.ask(f" {name}'s heading in reports: ", name.replace("_", " ").capitalize())
        if label is None:
            return
        values = self.ask(f" {name}'s only values, as a,b,c (empty: anything goes): ") if kind == "string" else ""
        if values is None:
            return
        files = {rc_path(p): p for p in [self.taskrc, *(p for p, _, _ in rc_lines(self.taskrc))]
                 if p.suffix != ".theme" and not is_secret(p)}
        where = self.ask(" in file (Tab completes): ", rc_path(self.taskrc), sorted(files))
        if not where:
            return
        if where not in files:
            self.message = f"not made: task doesn't read {where}, or it is empty"
            return
        settings = [("type", kind), ("label", label or name)] + ([("values", values)] if values else [])
        self.write_new(name, settings, files[where])

    def write_new(self, name, settings, path):
        real = path.resolve()
        try:
            lines = split_lines(real.read_text())
            at = new_line_at(lines, path)
            lines[at:at] = [f"uda.{name}.{k}=" + v.replace("\\", "\\\\") + "\n" for k, v in settings]
            back = rewrite({real: "".join(lines)})
        except (OSError, UnicodeDecodeError) as e:
            self.message = f"not made: {e}"
            return
        error = config_error()
        if error:
            back()
            self.message = f"not made: Taskwarrior can't read its config with it: {error}"
            return
        self.undo.append((f"new UDA {name}", back))
        self.reload(name)
        self.at["settings"] = self.scroll["settings"] = 0
        self.message = f"{name} is in {rc_path(path)}, line {at + 1}: Enter for its other settings"

    def undo_last(self):
        if not self.undo:
            self.message = "nothing to undo"
            return
        what, undo = self.undo.pop()
        try:
            undo()
            message = f"undone: {what}"
        except (OSError, Changed) as e:
            message = str(e)
        self.reload()
        self.message = message

    # ── keys ──

    def point(self, panel, i):
        """Put the cursor on row i of a panel; False if it has none."""
        if self.names:
            self.focus = panel
        if i >= len(self.names if panel == "udas" else self.rows()):
            return False
        if panel == "udas" and i != self.at["udas"]:
            self.at["settings"] = self.scroll["settings"] = 0
        self.at[panel] = i
        return True

    def handle(self, key):
        self.message = ""
        steps = {curses.KEY_PPAGE: -self.page, curses.KEY_NPAGE: self.page, curses.KEY_HOME: -10**6,
                 ord("g"): -10**6, curses.KEY_END: 10**6, ord("G"): 10**6}
        steps.update({**{k: -1 for k in UP}, **{k: 1 for k in DOWN}})
        if key in (ord("q"), 27):
            return False
        elif key == ord("n"):
            self.new_uda()
        elif key == ord("u"):
            self.undo_last()
        elif key == ord("r"):
            self.reload()
            self.message = "reread"
        elif not self.names:
            pass
        elif key in steps:
            count = len(self.names if self.focus == "udas" else self.rows())
            self.at[self.focus] = max(0, min(count - 1, self.at[self.focus] + steps[key]))
            if self.focus == "udas":
                self.at["settings"] = self.scroll["settings"] = 0
        elif key in (9, curses.KEY_BTAB):
            self.focus = "udas" if self.focus == "settings" else "settings"
        elif key in (ord("e"), ord("E")) or self.focus == "settings" and key in ENTER:
            self.open_file()
        elif self.focus == "udas" and key in ENTER + RIGHT:
            self.focus = "settings"
        elif self.focus == "settings" and key in LEFT:
            self.focus = "udas"
        return True


def start(argv):
    parser = argparse.ArgumentParser(prog="tw-tweak udas",
                                     description="See every setting a UDA has or could have, and where it is set.")
    parser.add_argument("uda", nargs="?", help="the UDA to start at")
    args = parser.parse_args(argv)
    taskrc = get_taskrc()
    if not taskrc.exists():
        raise Unavailable(f"TASKRC not found: {taskrc}")
    error = config_error()
    if error:
        raise Unavailable(f"Taskwarrior can't read its config: {error}")
    if args.uda and args.uda not in {s.uda for s in find_settings(taskrc)} | set(task_lines("_udas")) | set(usage()[1]):
        raise Unavailable(f"there is no UDA '{args.uda}'")
    return lambda scr: UdasScreen(scr, taskrc, args.uda)

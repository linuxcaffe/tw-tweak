"""The Aliases tab: every alias, what it stands for, what kind of thing that is and the file and line
it comes from, with a live preview of the ones that show tasks.

Changes are written at once, and u takes them back. A preview can't change a task: the report is
named first on its command line, so task takes nothing in the alias for a command.
"""

import argparse
import curses
import re
import shutil
from pathlib import Path

from tw_app import config_error, is_secret
from tw_tui import (
    CP_ACTIVE, CP_DIM, CP_HDR_DIM, CP_HDR_HL, CP_HDR_WARN, CP_HEADER, CP_LINE, CP_SELECTED, CP_TITLE, CP_WARN,
    TASK_DIR, THEMES_RC, Tab, Unavailable, addstr_ansi, area, ask_key, cells, clip, draw_frame, draw_header,
    draw_status, get_taskrc, init_colors, line_edit, pad, put, rc_path, reset_ansi_pairs, run_editor, scroll_to,
    task_lines, ui_mode)
from tweak_contexts import DOWN, ENTER, SAFE, UP, wrap_text
from tweak_hooks import Changed, put_back, rc_lines, rewrite
from tweak_themes import _preview_cache, get_active_theme, get_preview, get_report_theme_path
from tweak_udas import new_line_at, split_lines

TRY = "tweakpreview"
MAX_NESTED = 10         # as in CLI2.cpp
KINDS = ("query", "filter", "command", "change", "shell", "empty")     # in the order listed
ABOUT = {"query": "shows tasks", "filter": "no command in it: for use with one, or with your default command",
         "command": "a command of task's", "change": "changes tasks: not previewed",
         "shell": "runs a program: not previewed; words typed after it go to the program", "empty": "stands for nothing"}
CHANGES = {"add", "annotate", "append", "delete", "denotate", "done", "duplicate", "edit", "import", "log",
           "modify", "prepend", "purge", "start", "stop", "undo"}
VIEWS = {"calendar", "count", "projects", "stats", "summary", "tags", "timesheet",
         *(f"{v}.{p}" for v in ("burndown", "ghistory", "history") for p in ("daily", "weekly", "monthly", "annual"))}

_KEY_RE = re.compile(r"^\s*alias\.([^=]+?)\s*=(.*)$")
_WORD_RE = re.compile(r"""(?:"[^"]*"|'[^']*'|[^\s"'()]|["'])+""")

# ──────────────────────────────────────────────────────────────
# What an alias comes to
# ──────────────────────────────────────────────────────────────

class Line:
    """An alias.* line of a file; off when task doesn't read the file."""

    def __init__(self, path, line_no, name, value, off=False):
        self.path, self.line_no, self.name, self.value, self.off = path, line_no, name, value, off

    @property
    def where(self):
        return f"{self.path.name}:{self.line_no + 1}"


class Alias:
    def __init__(self, name, value, lines, off=False):
        self.name, self.value, self.lines, self.off = name, value, lines, off
        self.kind, self.problems = "", []

    @property
    def line(self):
        return self.lines[-1] if self.lines else None

    @property
    def key(self):
        return self.name, str(self.line.path) if self.off else ""

    @property
    def where(self):
        return self.line.where if self.line else "task"


def parse_line(path, i, text, off=False):
    m = _KEY_RE.match(text.split("#")[0])
    return m and Line(path, i, m.group(1), m.group(2).strip().replace("\\\\", "\\"), off)


def find_lines(taskrc):
    """([Line] in the order task reads them, [Line] in files of ~/.task/config it doesn't read)."""
    on, read = [], {taskrc.resolve()}
    for path, i, lines in rc_lines(taskrc):
        read.add(path.resolve())
        line = parse_line(path, i, lines[i])
        if line:
            on.append(line)
    off = []
    for path in sorted((TASK_DIR / "config").glob("*.rc")):
        if path.resolve() in read or is_secret(path):
            continue
        try:
            lines = path.read_text().splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        off += [line for i, text in enumerate(lines) if (line := parse_line(path, i, text, True))]
    return on, off


def bare(word):
    """A word without the quotes around it."""
    return word[1:-1] if len(word) > 1 and word[0] == word[-1] and word[0] in "\"'" else word


class Words:
    """What task knows: its commands and reports, and your aliases."""

    def __init__(self, settings):
        self.aliases = {k[len("alias."):]: v for k, v in settings.items() if k.startswith("alias.")}
        self.reports = {k.split(".")[1] for k in settings if re.fullmatch(r"report\.[^.]+\.columns", k)}
        self.commands = set(task_lines("_commands")) | self.reports
        self.columns = task_lines("_columns")
        self.default = settings.get("default.command", "next")
        minimum = settings.get("abbreviation.minimum", "")
        self.minimum = int(minimum) if minimum.isdigit() else 2

    def command(self, word):
        """The command a word is, or is short for, else ''."""
        if word in self.commands:
            return word
        if word in self.columns or len(word) < self.minimum:
            return ""
        found = [c for c in self.commands if c.startswith(word)]
        return found[0] if len(found) == 1 else ""

    def expand(self, text, name=""):
        """(text with the aliases in it replaced, whether they go round in a circle)."""
        for _ in range(MAX_NESTED):
            before = text
            text = _WORD_RE.sub(lambda m: self.aliases.get(m.group(), m.group()) if m.group() != name else m.group(), text)
            if name and any(m.group() == name for m in _WORD_RE.finditer(text)):
                return text, True
            if text == before:
                return text, False
        return text, True

    def split(self, text):
        """(the command in text or '', the text before it, the text after it)."""
        for m in _WORD_RE.finditer(text):
            command = self.command(bare(m.group()))
            if command:
                return command, text[:m.start()], text[m.end():]
        return "", text, ""

    def kind(self, text):
        if not text.strip():
            return "empty"
        command = self.split(self.expand(text)[0])[0]
        return "filter" if not command else "shell" if command == "execute" else \
            "change" if command in CHANGES else "query" if command in self.reports | VIEWS else "command"

    def to_preview(self, text):
        """(report, the rest as its filter), or None for what isn't to be run."""
        text, circle = self.expand(text)
        command, before, after = self.split(text)
        if circle or not text.strip():
            return None
        if not command:
            command, more, rest = self.split(self.expand(self.default)[0])
            after = f"{more} {rest}"
        return (command, f"{before} {after}".strip()) if command in self.reports | VIEWS else None

    def problems(self, name, value):
        out = []
        if name in self.commands:
            out.append(f"hides task's own {name}")
        text, circle = self.expand(value, name)
        if circle:
            return out + ["goes round in a circle: it comes back to itself"]
        words = [m.group() for m in _WORD_RE.finditer(text)]
        if len(words) == 1 and bare(words[0]) != words[0] and " " in words[0]:
            out.append("quoted as a whole, it is one word to task, and nothing in it is a command: take the quotes off")
        settings = [w for w in words if re.match(r"rc[.:]", w)]
        if settings and self.kind(value) != "shell":
            out.append(f"task ignores {' '.join(settings)} here: a setting works only when typed, not from an alias")
        if self.kind(value) == "shell":
            program = missing_program(self.split(text)[2])
            if program:
                out.append(f"there is no program {program}" + ("" if "/" in program else " in your PATH"))
        return out


def missing_program(text):
    """The program a shell command starts, when it isn't there, else ''."""
    words = [bare(m.group()) for m in _WORD_RE.finditer(text)]
    if len(words) > 2 and words[0] in ("sh", "bash") and words[1] == "-c":
        words = words[2].split()
    if not words or not re.fullmatch(r"~?[\w./+-]+", words[0]):
        return ""                               # shell syntax: not for us to judge
    return "" if shutil.which(str(Path(words[0]).expanduser())) or shutil.which(words[0], path="/bin:/usr/bin") \
        or words[0] in ("cd", "echo", "test", "exec", "eval", "export", "set", ".") else words[0]


def rc_line(name, value):
    return f"alias.{name}=" + value.replace("\\", "\\\\")               # task reads \\ as \


def alias_line_at(lines, path):
    """Where a new alias goes in a file: after the aliases there, else as a UDA would."""
    ours = [i for i, l in enumerate(lines) if _KEY_RE.match(l.split("#")[0])]
    return ours[-1] + 1 if ours else new_line_at(lines, path)

# ──────────────────────────────────────────────────────────────
# The tab
# ──────────────────────────────────────────────────────────────

class AliasesScreen(Tab):
    def __init__(self, scr, taskrc, name=None):
        self.scr, self.taskrc = scr, taskrc
        self.message = ""
        self.at = self.scroll = self.top = 0
        self.page = 10
        self.undo = []                          # (what it was, the function that takes it back)
        self.aliases = []
        self.show_off, self.off = False, 0      # those in files task doesn't read, and how many
        self.lines, self.shown = [], None       # the preview, and what it is of
        self.complete_words = None
        self.reload(name)

    # ── state ──

    @property
    def alias(self):
        return self.aliases[self.at] if self.aliases else None

    def reload(self, name=None):
        key = (name, "") if name else self.alias.key if self.alias else None
        settings = dict(line.partition("=")[::2] for line in task_lines("_show"))
        self.words = Words(settings)
        on, off = find_lines(self.taskrc)
        self.aliases = [Alias(n, v, [l for l in on if l.name == n]) for n, v in self.words.aliases.items()]
        self.aliases += [Alias(l.name, l.value, [l], True) for l in off if self.show_off]
        self.off = len(off)
        for a in self.aliases:
            a.kind = self.words.kind(a.value)
            a.problems = self.words.problems(a.name, a.value)
            different = [l for l in a.lines[:-1] if l.value != a.lines[-1].value]
            if different:
                a.problems.append("overrides " + ", ".join(f"{l.value or 'empty'} ({l.where})" for l in different))
        self.aliases.sort(key=lambda a: (a.off, KINDS.index(a.kind), a.name.lower()))
        keys = [a.key for a in self.aliases]
        self.at = keys.index(key) if key in keys else max(0, min(self.at, len(keys) - 1))
        self.complete_words = None
        _preview_cache.clear()
        self.shown = None

    # ── preview ──

    def preview_size(self):
        h, w = self.scr.getmaxyx()
        return w - 1, max(3, h - self.split_row() - 2 - len(self.notes()))

    def preview_key(self):
        return self.alias and (self.alias.key, self.alias.value), self.preview_size()

    def idle_due(self):
        return self.shown != self.preview_key()

    def idle(self):
        self.preview(self.alias.value if self.alias else "")
        self.shown = self.preview_key()

    def preview(self, text):
        """Show what the alias would, unless it isn't one to run."""
        self.lines = []
        found = self.words.to_preview(text)
        if not found:
            return
        report, rest = found
        cols, rows = self.preview_size()
        theme = get_report_theme_path(THEMES_RC, report) or get_active_theme(THEMES_RC, self.taskrc) or "/dev/null"
        # The report first: after it, task takes no word for a command
        extra = (*SAFE, "rc.confirmation=on", *((f"rc.alias.{TRY}={rest}", report) if rest else ()))
        self.lines = get_preview(self.taskrc, theme, TRY if rest else report, cols, rows=rows,
                                 is_report=report in self.words.reports, overrides=extra)
        if not "".join(self.lines).strip():
            self.lines = ["", "  no tasks match now"]

    # ── drawing ──

    def open_at(self, name):
        self.reload(name)

    def enter(self):
        init_colors(ui_mode())
        _preview_cache.clear()
        self.shown = None

    def split_row(self):
        """The row of the line below the list."""
        h, _ = self.scr.getmaxyx()
        return self.top + max(4, min(len(self.aliases) + 1, (h - self.top) // 2))

    def notes(self):
        a = self.alias
        if not a:
            return []
        out = [f"! {p}" for p in a.problems]
        full = self.words.expand(a.value)[0]
        out.append(f"{ABOUT[a.kind]}" + (f"; in full: {full}" if full != a.value else ""))
        if a.off:
            out.append(f"off: no rc file includes {rc_path(a.line.path)}. c makes a copy that works")
        elif not a.line:
            out.append("task's own default; Enter puts yours in .taskrc")
        if a.name.isalpha() and not a.off:
            out.append(f"task replaces the word {a.name} anywhere, in a description too, unless you put -- before the text: task add +tag -- …")
        return [part for text in out for part in wrap_text(text, self.scr.getmaxyx()[1] - 3)]

    def header(self):
        live = [a for a in self.aliases if not a.off]
        line = [(f" {len(live)} aliases ", curses.color_pair(CP_HDR_HL) | curses.A_BOLD)]
        if self.off:
            line.append((f"  {self.off} more in files task doesn't read (o {'hides' if self.show_off else 'shows'} them)", curses.color_pair(CP_HDR_DIM)))
        flagged = [a.name for a in live if a.problems]
        if flagged:
            line.append((f"  ! worth a look: {', '.join(flagged)}", curses.color_pair(CP_HDR_WARN) | curses.A_BOLD))
        line.append((" ", curses.color_pair(CP_HEADER)))
        return [*self.tabs, line]

    def draw(self):
        self.scr.erase()
        reset_ansi_pairs()
        h, w = self.scr.getmaxyx()
        header = self.header()
        draw_header(self.scr, header)
        self.top = len(header)
        split = self.split_row()
        draw_frame(self.scr, self.top, [(0, "Aliases", True)], split)
        self.draw_list(w - 1, split - self.top - 1)
        put(self.scr, split, 0, "─" * (w - 1), curses.color_pair(CP_LINE))
        if self.alias:
            put(self.scr, split, 1, f" {self.alias.name} ", curses.color_pair(CP_TITLE) | curses.A_BOLD, w - 3)
        y = split + 1
        for text in self.notes():
            if y < h - 1:
                put(self.scr, y, 1, text, curses.color_pair(CP_WARN if text.startswith("!") else CP_DIM), w - 2)
            y += 1
        for line in self.lines[:max(0, h - 1 - y)]:
            addstr_ansi(self.scr, y, 0, line, w - 1)
            y += 1
        draw_status(self.scr, " " + (self.message or self.keys()), keys=not self.message)
        self.scr.refresh()

    def draw_list(self, width, rows):
        if not self.aliases:
            put(self.scr, self.top + 1, 1, "n makes your first alias", curses.color_pair(CP_DIM), width - 1)
            return
        self.page = max(1, rows - 1)
        self.scroll = scroll_to(self.at, self.scroll, rows)
        area(self.top + 1, 0, rows, width, lambda row, col: self.point(self.scroll + row), self.roll)
        name_w = min(max(cells(a.name) for a in self.aliases) + 5, width // 3)
        where_w = min(max(cells(a.where) for a in self.aliases) + 1, width // 3)
        value_w = max(0, width - name_w - where_w - 9)
        for y, a in enumerate(self.aliases[self.scroll:self.scroll + rows]):
            text = pad(clip(f" {'!' if a.problems else ' '} {a.name}", name_w - 1), name_w) + \
                f"{'off' if a.off else a.kind:<9}" + pad(clip(a.value, value_w - 1), value_w) + clip(a.where, where_w)
            attr = curses.color_pair(CP_DIM if a.off else CP_WARN if a.problems else CP_ACTIVE)
            if self.scroll + y == self.at:
                attr = curses.color_pair(CP_SELECTED) | curses.A_BOLD
            put(self.scr, self.top + 1 + y, 0, pad(text, width), attr)

    def keys(self):
        return "Enter change  n new  c copy  m move to a file  x remove  E open its file  u undo  r reread  q quit"

    # ── asking ──

    def complete(self, prefix):
        """For Tab: attributes, reports and commands; projects after project:, tags after + and -."""
        if self.complete_words is None:
            self.complete_words = (task_lines(*SAFE, "rc.context=none", "_projects"),
                                   task_lines(*SAFE, "rc.context=none", "_tags"))
        projects, tags = self.complete_words
        if prefix[:1] in ("+", "-"):
            return sorted(prefix[0] + t for t in tags if t.startswith(prefix[1:]))
        name, colon, value = prefix.partition(":")
        if colon:
            return sorted(f"{name}:{p}" for p in projects if p.startswith(value) and " " not in p) \
                if name.split(".")[0] in ("project", "pro") else []
        return sorted([c + ":" for c in self.words.columns if c.startswith(prefix)] +
                      [c for c in self.words.commands if c.startswith(prefix) and not c.startswith("_")])

    def ask(self, prompt, initial="", complete=None, preview=False):
        def show(text):
            self.preview(text.strip())
            self.draw()
        text = line_edit(self.scr, self.scr.getmaxyx()[0] - 1, prompt, initial, complete, " (", show if preview else None)
        self.shown = None
        if text is not None and "#" in text:
            self.message = "not changed: Taskwarrior reads # as the start of a comment"
            return None
        return text if text is None else text.strip()

    def ask_file(self, initial):
        """A file task reads, or None."""
        files = {rc_path(p): p for p in [self.taskrc, *(p for p, _, _ in rc_lines(self.taskrc))]
                 if p.suffix != ".theme" and not is_secret(p)}
        where = self.ask(" in file (Tab completes): ", initial if initial in files else rc_path(self.taskrc),
                         lambda prefix: sorted(f for f in files if f.startswith(prefix)))
        if where and where not in files:
            self.message = f"not changed: task doesn't read {where}, or it is empty"
        return files.get(where)

    def name_problem(self, name):
        if name in self.words.aliases:
            return f"there is an alias {name} already"
        if name in self.words.commands:
            return f"task has a {name} of its own, which the alias would hide"
        if name.isdigit():
            return f"{name} is a task's ID"
        if re.search(r"""[\s="'()\\]""", name) or re.match(r"rc[.:]|--$", name):
            return f"'{name}' can't be an alias: no spaces, quotes, brackets, = or \\, and not rc. or --"
        return ""

    # ── changing ──

    def write(self, what, changes, name=None):
        """Write {path: lines}, unless task can't read its config then."""
        try:
            back = rewrite({path: "".join(lines) for path, lines in changes.items()})
        except (OSError, UnicodeDecodeError) as e:
            self.message = f"not changed: {e}"
            return False
        error = config_error()
        if error:
            back()
            self.message = f"not changed: Taskwarrior can't read its config with it: {error}"
            return False
        self.undo.append((what, back))
        self.reload(name)
        self.message = f"{what}  (u undoes it)"
        return True

    @staticmethod
    def file_lines(line):
        """(real path, its lines) with the alias still where we read it."""
        real = line.path.resolve()              # through a link, so it stays one
        lines = split_lines(real.read_text())
        now = parse_line(line.path, line.line_no, lines[line.line_no]) if line.line_no < len(lines) else None
        if not now or (now.name, now.value) != (line.name, line.value):
            raise Changed(f"{rc_path(line.path)} has changed: r rereads it")
        return real, lines

    def insert(self, name, value, path, changes):
        real = path.resolve()
        lines = changes.get(real) or split_lines(real.read_text())
        lines.insert(alias_line_at(lines, path), rc_line(name, value) + "\n")
        changes[real] = lines
        return changes

    def edit(self):
        a = self.alias
        value = self.ask(f" {a.name} = ", a.value, self.complete, preview=True)
        if value is None or value == a.value:
            return
        if not value:
            self.message = "not changed: x removes an alias"
            return
        if a.line:
            real, lines = self.file_lines(a.line)
            old = lines[a.line.line_no]
            comment = "  " + old[old.index("#"):].rstrip("\n") if "#" in old else ""
            lines[a.line.line_no] = rc_line(a.name, value) + comment + "\n"
            self.write(f"{a.name} changed in {a.line.where}", {real: lines})
        else:
            self.write(f"{a.name} set in {self.taskrc.name}", self.insert(a.name, value, self.taskrc, {}))

    def new(self, name="", value=""):
        name = self.ask(" name for a new alias (best not a word you'd use in a task): ", name)
        if not name:
            return
        self.message = self.name_problem(name)
        if self.message:
            return
        value = self.ask(f" {name} = ", value, self.complete, preview=True)
        if not value:
            return
        if self.words.expand(value, name)[1]:
            self.message = f"not made: {name} would come back to itself"
            return
        near = self.alias.line if self.alias and self.alias.line and not self.alias.off else None
        path = self.ask_file(rc_path(near.path if near else self.taskrc))
        if path:
            self.write(f"new alias {name} in {path.name}", self.insert(name, value, path, {}), name)

    def copy(self):
        a = self.alias
        self.new(a.name if a.off else "", a.value)

    def move(self):
        a = self.alias
        if not a.line:
            self.message = f"{a.name} is task's own: Enter puts yours in .taskrc"
            return
        path = self.ask_file(rc_path(a.line.path))
        if not path or path.resolve() == a.line.path.resolve():
            return
        if a.off and a.name in self.words.aliases:
            self.message = f"not moved: there is an alias {a.name} already"
            return
        real, lines = self.file_lines(a.line)
        del lines[a.line.line_no]
        self.write(f"{a.name} moved to {path.name}", self.insert(a.name, a.line.value, path, {real: lines}), a.name)

    def remove(self):
        a = self.alias
        if not a.line:
            self.message = f"{a.name} is built into task: it can be changed, not removed"
            return
        real, lines = self.file_lines(a.line)
        if ask_key(self.scr, f" remove {a.name} from {a.line.where}?  y yes  any other key: no") not in (ord("y"), ord("Y")):
            return
        del lines[a.line.line_no]
        self.write(f"{a.name} removed from {a.line.path.name}", {real: lines})

    def open_file(self):
        line = self.alias.line
        if not line:
            self.message = f"{self.alias.name} is built into task: no file to open"
            return
        path = line.path.resolve()
        before = path.read_bytes()
        _, error = run_editor(self.scr, path, line.line_no + 1)
        after = path.read_bytes()
        self.enter()
        if after != before:
            self.undo.append((f"edit of {path.name}", put_back(path, before, after)))
        self.reload()
        broken = config_error()
        self.message = error or (f"Taskwarrior can't read its config now: {broken}   u undoes the edit" if broken else
                                 f"{path.name} unchanged" if after == before else f"{path.name} saved and reread")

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

    def point(self, i):
        """Put the cursor on row i; False if there is none."""
        if i < len(self.aliases):
            self.at = i
            return True
        return False

    def handle(self, key):
        self.message = ""
        steps = {curses.KEY_PPAGE: -self.page, curses.KEY_NPAGE: self.page, curses.KEY_HOME: -10**6,
                 ord("g"): -10**6, curses.KEY_END: 10**6, ord("G"): 10**6}
        steps.update({**{k: -1 for k in UP}, **{k: 1 for k in DOWN}})
        acts = {ord("c"): self.copy, ord("m"): self.move, ord("x"): self.remove, ord("e"): self.open_file,
                ord("E"): self.open_file, **{k: self.edit for k in ENTER}}
        if key in (ord("q"), 27):
            return False
        try:
            if key == ord("n"):
                self.new()
            elif key == ord("u"):
                self.undo_last()
            elif key == ord("r"):
                self.reload()
                self.message = "reread"
            elif key == ord("o"):
                self.show_off = not self.show_off
                self.reload()
            elif self.aliases and key in steps:
                self.at = max(0, min(len(self.aliases) - 1, self.at + steps[key]))
            elif self.aliases and key in acts:
                acts[key]()
        except (OSError, UnicodeDecodeError, Changed) as e:
            self.message = str(e)
        return True


def start(argv):
    parser = argparse.ArgumentParser(prog="tw-tweak aliases",
                                     description="See, make and change aliases, with a live preview of what they show.")
    parser.add_argument("alias", nargs="?", help="the alias to start at")
    args = parser.parse_args(argv)
    taskrc = get_taskrc()
    if not taskrc.exists():
        raise Unavailable(f"TASKRC not found: {taskrc}")
    error = config_error()
    if error:
        raise Unavailable(f"Taskwarrior can't read its config: {error}")
    if args.alias and args.alias not in task_lines("_aliases"):
        raise Unavailable(f"task has no alias '{args.alias}'")
    return lambda scr: AliasesScreen(scr, taskrc, args.alias)

"""The Contexts tab: make, change and remove contexts, see which file each is defined in, and
which of your tasks it shows, as you type its filter.

Changes are kept until w writes them, each to the file that defines the context; a new one goes to
.taskrc. A context whose file says a hook keeps it (need, tod) is shown, not edited: the hook would
write over it. tw's sets (context.cmx, context.cmx:a,b) are tw's own, made from the contexts here.
"""

import argparse
import curses
import re
import shlex
import subprocess

from tw_app import app_files, config_error, find_app, find_tw
from tw_tui import (
    CP_ACTIVE, CP_DIM, CP_HDR_DIM, CP_HDR_HL, CP_HDR_WARN, CP_HEADER, CP_LINE, CP_SELECTED, CP_TITLE,
    CP_WARN, TASK_DIR, THEMES_RC, Tab, Unavailable, addstr_ansi, ask_key, cells, clip, draw_frame,
    draw_header, draw_status, get_taskrc, init_colors, line_edit, pad, put, rc_path, reset_ansi_pairs,
    run_editor, scroll_to, task_lines, ui_mode)
from tweak_hooks import resolve_include, rewrite
from tweak_themes import _preview_cache, get_active_theme, get_preview

SAFE = ("rc.gc=off", "rc.recurrence=no")        # looking changes nothing in the data
KINDS = ("read", "write")
TRY = "tweakpreview"        # a context only our overrides have; with a - in it, task takes them for filter text
REPORT = "next"
RESERVED = ("none", "list", "show", "define", "delete", "cmx")
NOT_DEFAULTS = {"id", "uuid", "status", "urgency", "entry", "modified", "end", "start"}

_KEY_RE = re.compile(r"^\s*context\.([^.=]+?)(?:\.(read|write))?\s*=(.*)$")
_INC_RE = re.compile(r"^\s*include\s+(.+?)\s*$")
_KEPT_RE = re.compile(r"auto-?maintained|maintained by|generated|do not edit", re.I)

# ──────────────────────────────────────────────────────────────
# What the rc files say
# ──────────────────────────────────────────────────────────────

class Line:
    """One context.<name>[.read|.write]= line."""

    def __init__(self, path, line_no, kind, kept):
        self.path, self.line_no, self.kind, self.kept = path, line_no, kind, kept


def is_set(name):
    """Is it one of the contexts tw makes for a set (tw @+)?"""
    return name == "cmx" or name.startswith("cmx:")


def kept_by_hook(lines, i):
    """Whether the comment right above line i says a program writes it."""
    comment = []
    while i and lines[i - 1].lstrip().startswith("#"):
        i -= 1
        comment.append(lines[i])
    return bool(_KEPT_RE.search(" ".join(comment)))


def find_lines(taskrc):
    """{name: [Line]} in the order task reads them, so the last of a kind counts."""
    found = {}

    def walk(path, above):
        real = path.resolve()
        if real in above or len(above) > 10:
            return
        try:
            lines = path.read_text().splitlines()
        except (OSError, UnicodeDecodeError):
            return
        for i, line in enumerate(lines):
            text = line.split("#")[0]
            include, m = _INC_RE.match(text), _KEY_RE.match(text)
            if include:
                walk(resolve_include(path, include.group(1)), above | {real})
            elif m and not is_set(m.group(1)):
                found.setdefault(m.group(1), []).append(Line(path, i, m.group(2) or "", kept_by_hook(lines, i)))
    walk(taskrc, frozenset())
    return found


def read_settings():
    """({name: {'read': …, 'write': …}}, the active context, the set tw keeps) as task has them."""
    contexts, active, kept = {}, "", []
    for line in task_lines("_show"):
        key, _, value = line.partition("=")
        if key == "context":
            active = value
        elif key == "cmx.contexts":
            kept = [n.strip() for n in value.split(",") if n.strip()]
        elif key.startswith("context."):
            name, _, kind = key[len("context."):].partition(".")
            if not is_set(name) and kind in ("", *KINDS):
                fields = contexts.setdefault(name, {"read": "", "write": ""})
                if kind or not fields["read"]:
                    fields[kind or "read"] = value
    return contexts, active, kept


def members(active, kept):
    """The contexts that are on: a set's, or the one."""
    if active == "cmx":
        return kept
    if active.startswith("cmx:"):
        return active[len("cmx:"):].split(",")
    return [active] if active and active != "none" else []

# ──────────────────────────────────────────────────────────────
# Filters and defaults
# ──────────────────────────────────────────────────────────────

def default_problem(text, columns):
    """Why text can't be the defaults of new tasks, or ''. Stricter than task, which would put a
    word it doesn't know into every new task's description."""
    try:
        words = shlex.split(text)
    except ValueError:
        return "a quote isn't closed"
    for word in words:
        if re.fullmatch(r"\+[^\W\d]\w*", word) and not word[1:].isupper():
            continue
        m = re.fullmatch(r"([a-z_]+)(?:\.(?:is|equals))?:(.+)", word)
        if not m:
            return f"'{word}' isn't something to give a new task: use attribute:value and +tag"
        name = m.group(1)
        if not any(c.startswith(name) for c in columns):
            return f"task has no attribute '{name}'"
        if name in NOT_DEFAULTS:
            return f"a new task can't be given its {name}"
    return ""


def suggest_defaults(read, columns):
    """Defaults that make a new task match a simple filter (project:home +x), else ''."""
    words = [w for w in read.split() if w != "and"]
    text = " ".join(words)
    return "" if default_problem(text, columns) else text


def try_filter(text):
    return (*SAFE, f"rc.context.{TRY}.read={text}", f"rc.context={TRY}")


def count_tasks(text):
    """How many pending tasks a filter shows, or what task has against it."""
    try:
        run = subprocess.run(["task", "rc.hooks=off", "rc.verbose=nothing", *try_filter(text), "status:pending", "count"],
                             stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except OSError as e:
        return str(e)
    out = run.stdout.strip()
    if run.returncode == 0 and out.isdigit():
        return int(out)
    lines = [l for l in (run.stderr + "\n" + run.stdout).splitlines()
             if l.strip() and not l.startswith(("TASKRC", "TASKDATA", "Configuration override"))]
    return lines[-1] if lines else f"task exits with {run.returncode}"

# ──────────────────────────────────────────────────────────────
# Writing
# ──────────────────────────────────────────────────────────────

def rc_line(name, kind, value):
    return f"context.{name}.{kind}=" + value.replace("\\", "\\\\") + "\n"       # task reads \\ as \


def new_line_at(lines, name, taskrc):
    """Where a context's new line goes in .taskrc: with the others, else before local.rc, whose
    settings keep the last word."""
    ours = [i for i, l in enumerate(lines) if (m := _KEY_RE.match(l)) and not is_set(m.group(1))]
    same = [i for i in ours if _KEY_RE.match(lines[i]).group(1) == name]
    if ours:
        return (same or ours)[-1] + 1
    local = (TASK_DIR / "local.rc").resolve()
    return next((i for i, l in enumerate(lines) if (m := _INC_RE.match(l.split("#")[0]))
                 and resolve_include(taskrc, m.group(1)).resolve() == local), len(lines))


def plan(taskrc, wanted):
    """{file: new text} for wanted: {name: {kind: value} of what changed, or None to remove it}.
    A line is changed where it is; a kind that has none goes beside the context's other line,
    or into .taskrc when that one is a hook's."""
    found, texts = find_lines(taskrc), {}

    def text_of(path):
        path = path.resolve()                   # through a link, so it stays one
        if path not in texts:
            lines = path.read_text().splitlines(keepends=True)
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            texts[path] = [[l] for l in lines]  # each line a list: edits don't move the others
        return texts[path]

    new = []
    for name, fields in wanted.items():
        lines = found.get(name, [])
        if fields is None:
            for l in lines:
                text_of(l.path)[l.line_no].clear()
            continue
        for kind, value in fields.items():
            mine = [l for l in lines if l.kind == kind] or [l for l in lines if kind == "read" and not l.kind]
            beside = [l for l in lines if not l.kept]
            if mine and value:
                text_of(mine[-1].path)[mine[-1].line_no][:] = [rc_line(name, kind, value)]
            elif mine:
                for l in mine:
                    text_of(l.path)[l.line_no].clear()
            elif value and beside:
                text_of(beside[-1].path)[beside[-1].line_no].append(rc_line(name, kind, value))
            elif value:
                new.append((name, rc_line(name, kind, value)))
    if new:
        text_of(taskrc)
    result = {path: [part for line in lines for part in line] for path, lines in texts.items()}
    for name, line in new:
        lines = result[taskrc.resolve()]
        lines.insert(new_line_at(lines, name, taskrc), line)
    return {path: "".join(lines) for path, lines in result.items()}

# ──────────────────────────────────────────────────────────────
# The tab
# ──────────────────────────────────────────────────────────────

UP, DOWN = (curses.KEY_UP, ord("k")), (curses.KEY_DOWN, ord("j"))
LEFT, RIGHT = (curses.KEY_LEFT, ord("h")), (curses.KEY_RIGHT, ord("l"))
ENTER = (10, 13, curses.KEY_ENTER)
TITLES = {"read": "Filter: the tasks it shows", "write": "Defaults: what a task added in it gets"}


class ContextsScreen(Tab):
    def __init__(self, scr, taskrc, name=None):
        self.scr, self.taskrc = scr, taskrc
        self.pending = {}                       # name → {'read', 'write'}, or None: to be removed
        self.undo = {}                          # name → [what pending had before each change]
        self.focus, self.message = "contexts", ""
        self.at = {"contexts": 0, "settings": 0}
        self.scroll = self.top = 0
        self.counts = {}                        # filter → how many tasks, or task's complaint
        self.lines, self.shown = [], None       # the preview, and the filter it is of
        self.words = None                       # for Tab in a filter
        self.reload(name)

    # ── state ──

    def reload(self, name=None):
        name = name or (self.name if getattr(self, "names", None) else None)
        self.saved, self.active, self.kept_set = read_settings()
        self.on = members(self.active, self.kept_set)
        self.found = find_lines(self.taskrc)
        self.columns = task_lines("_columns")
        self.apps = app_files(TASK_DIR)
        self.words = None
        self.counts.clear()
        _preview_cache.clear()
        self.shown = None
        self.list_names(name or next((n for n in self.on if n in self.saved), None))

    def list_names(self, name):
        self.names = sorted(set(self.saved) | {n for n, f in self.pending.items() if f}, key=str.lower)
        self.at["contexts"] = self.names.index(name) if name in self.names else \
            max(0, min(self.at["contexts"], len(self.names) - 1))

    @property
    def name(self):
        return self.names[self.at["contexts"]] if self.names else ""

    def fields(self, name=None):
        name = name or self.name
        return self.pending.get(name) or self.saved.get(name) or {"read": "", "write": ""}

    def going(self, name):
        return name in self.pending and self.pending[name] is None

    def line(self, name, kind="read"):
        """The Line that counts for a context, or None."""
        lines = self.found.get(name, [])
        mine = [l for l in lines if l.kind == kind] or [l for l in lines if kind == "read" and not l.kind]
        return mine[-1] if mine else None

    def home(self, name):
        """The Line that says where a context lives: its filter's, else any it has."""
        return self.line(name) or self.line(name, "write")

    def kept(self, name):
        line = self.line(name)
        return bool(line and line.kept)

    def set(self, name, fields):
        """Hold fields (None: remove it) for name until w."""
        self.undo.setdefault(name, []).append(self.pending.get(name, "saved"))
        if fields is not None and fields == self.saved.get(name):
            self.pending.pop(name, None)
        else:
            self.pending[name] = fields

    def undo_last(self):
        name, stack = self.name, self.undo.get(self.name)
        if not stack:
            self.message = "nothing to undo in this context"
            return
        before = stack.pop()
        if before == "saved":
            self.pending.pop(name, None)
        else:
            self.pending[name] = before
        self.list_names(name)

    # ── counts and preview ──

    def uncounted(self):
        """The next filter to count, the selected context's first; None when all are known."""
        texts = [self.fields()["read"]] if self.name else []
        texts += [self.fields(n)["read"] for n in self.names]
        return next((t for t in texts if t and t not in self.counts), None)

    def preview_key(self):
        return self.name and self.fields()["read"], self.preview_size()

    def preview_size(self):
        h, w = self.scr.getmaxyx()
        return w - 1, max(3, h - self.split() - 2)

    def idle_due(self):
        return self.shown != self.preview_key() or self.uncounted() is not None

    def idle(self):
        if self.shown != self.preview_key():
            self.preview(self.fields()["read"] if self.name else "")
            self.shown = self.preview_key()
        else:
            text = self.uncounted()
            self.counts[text] = count_tasks(text)

    def preview(self, text):
        self.lines = []
        if not text:
            return
        if text not in self.counts:
            self.counts[text] = count_tasks(text)
        found = self.counts[text]
        if not isinstance(found, int):
            self.lines = ["", f"  task can't use this filter: {found}"]
            return
        cols, rows = self.preview_size()
        self.lines = get_preview(self.taskrc, get_active_theme(THEMES_RC, self.taskrc) or "/dev/null", REPORT,
                                 cols, rows=rows, overrides=(*try_filter(text), f"rc.report.{REPORT}.context=1"))
        if not "".join(self.lines).strip():
            self.lines = ["", f"  no tasks match in {REPORT}"]

    # ── drawing ──

    def enter(self):
        init_colors(ui_mode())
        _preview_cache.clear()
        self.shown = None

    def split(self):
        """The row of the line above the preview."""
        h, _ = self.scr.getmaxyx()
        return self.top + max(5, min(max(len(self.names), 11) + 1, (h - self.top) * 55 // 100))

    def left_width(self):
        w = self.scr.getmaxyx()[1]
        names = max([cells(n) for n in self.names] + [8])
        files = max([cells(self.file(n)) for n in self.names] + [8])
        return min(names + files + 12, max(24, w * 45 // 100))

    def file(self, name):
        line = self.home(name)
        return line.path.name if line else ".taskrc"

    def header(self):
        dim, hdr = curses.color_pair(CP_HDR_DIM), curses.color_pair(CP_HEADER)
        line = [(" active ", dim), (f" {' + '.join(self.on) or 'none'} ", curses.color_pair(CP_HDR_HL) | curses.A_BOLD)]
        if len(self.on) > 1:
            line.append(("  tasks that match all of them", dim))
        if not self.on and self.kept_set:
            line.append((f"  paused: {' + '.join(self.kept_set)} (tw @@ brings it back)", dim))
        if self.pending:
            line.append((f"   ✱ not written yet: {', '.join(self.pending)}", curses.color_pair(CP_HDR_WARN) | curses.A_BOLD))
        line.append((" ", hdr))
        return [*self.tabs, line]

    def draw(self):
        self.scr.erase()
        reset_ansi_pairs()
        h, w = self.scr.getmaxyx()
        header = self.header()
        draw_header(self.scr, header)
        self.top = len(header)
        split, left = self.split(), self.left_width()
        draw_frame(self.scr, self.top, [(0, f"Contexts · {len(self.names)}", self.focus == "contexts"),
                                        (left + 1, self.name or "None yet", self.focus == "settings")], split)
        rows = split - self.top - 1
        self.draw_contexts(left, rows)
        self.draw_settings(left + 2, w - left - 3, rows)
        put(self.scr, split, 0, "─" * (w - 1), curses.color_pair(CP_LINE))
        put(self.scr, split, left, "┴", curses.color_pair(CP_LINE))
        put(self.scr, split, 1, f" Preview · {REPORT} in {self.name} " if self.name else " Preview ",
            curses.color_pair(CP_TITLE) | curses.A_BOLD, w - 3)
        for i, line in enumerate(self.lines[:h - split - 2]):
            addstr_ansi(self.scr, split + 1 + i, 0, line, w - 1)
        draw_status(self.scr, " " + (self.message or self.keys()))
        self.scr.refresh()

    def draw_contexts(self, width, rows):
        if not self.names:
            put(self.scr, self.top + 1, 1, "n makes your first context", curses.color_pair(CP_DIM), width - 1)
        self.scroll = scroll_to(self.at["contexts"], self.scroll, rows)
        file_w = min(max([cells(self.file(n)) for n in self.names] + [0]), max(0, width - 20))
        for y, name in enumerate(self.names[self.scroll:self.scroll + rows]):
            found = self.counts.get(self.fields(name)["read"])
            count = "" if found is None else str(found) if isinstance(found, int) else "!"
            mark = "✗" if self.going(name) else "✱" if name in self.pending else "●" if name in self.on else " "
            text = pad(f" {mark} {name}", width - file_w - 8) + pad(f"{count:>5}", 6) + \
                ("⚙ " if self.kept(name) else "  ") + pad(self.file(name), file_w)
            attr = curses.color_pair(CP_ACTIVE) if name in self.on else None
            if count == "!":
                attr = curses.color_pair(CP_WARN)
            if self.scroll + y == self.at["contexts"]:
                attr = curses.color_pair(CP_SELECTED if self.focus == "contexts" else CP_TITLE) | curses.A_BOLD
            put(self.scr, self.top + 1 + y, 0, pad(text, width), attr)

    def source_lines(self, name):
        """Where the context is defined, in words."""
        home = self.home(name)
        if not home:
            return [f"{rc_path(self.taskrc)}, once written"]
        lines = []
        for kind in KINDS:
            line = self.line(name, kind)
            if line and (kind == "read" or line.path != home.path):
                lines.append(f"{rc_path(line.path)}, line {line.line_no + 1}" + ("  (the defaults)" if kind == "write" else ""))
        lines = lines or [f"{rc_path(home.path)}, line {home.line_no + 1}"]
        app = find_app(home.path, self.apps)
        if app:
            lines[0] += f"  · {app}"
        if self.kept(name):
            lines.append("⚙ a hook keeps the filter: change it with the settings in that file (e)")
        used = {id(self.line(name, k)) for k in KINDS}
        hidden = [l for l in self.found[name] if id(l) not in used]
        if hidden:
            lines.append("overrides " + ", ".join(f"{rc_path(l.path)}:{l.line_no + 1}" for l in hidden))
        return lines

    def draw_settings(self, x, w, rows):
        if not self.name:
            return
        dim, end = curses.color_pair(CP_DIM), self.top + 1 + rows
        y, fields = self.top + 1, self.fields()
        source = [part for text in self.source_lines(self.name) for part in wrap_text(text, w - 2)]

        def write(text, attr=None, indent=2):
            nonlocal y
            if y < end:
                put(self.scr, y, x + indent, clip(text, w - indent), attr)
            y += 1
        for i, kind in enumerate(KINDS):
            attr = dim
            if i == self.at["settings"] and self.focus == "settings":
                attr = curses.color_pair(CP_SELECTED) | curses.A_BOLD
            write(pad(TITLES[kind], w), attr, 0)
            text, attr = fields[kind], None
            if not text:
                text, attr = "none", dim
                hint = suggest_defaults(fields["read"], self.columns) if kind == "write" else ""
                if hint:
                    text += f"  (Enter suggests {hint})"
            parts = wrap_text(text, w - 2)
            # a long filter leaves room for the defaults and the source
            room = max(1, rows - len(source) - 4) if kind == "read" else 1
            if len(parts) > room:
                parts = [*parts[:room - 1], clip(parts[room - 1], w - 4) + " …"]
            for part in parts:
                write(part, attr)
        write("Defined in", dim, 0)
        for part in source:
            write(part)

    def keys(self):
        here = {"contexts": "Space on/off  Enter edit  n new  x remove",
                "settings": "Enter edit  Tab back"}[self.focus]
        return f"{here}  e open the file  u undo  w write  r reread  q quit"

    # ── editing ──

    def complete(self, prefix):
        """For Tab in a filter: attributes, then their values; +tags and -tags."""
        if self.words is None:
            self.words = (task_lines("rc.gc=off", "rc.context=none", "_projects"), task_lines("rc.gc=off", "rc.context=none", "_tags"))
        projects, tags = self.words
        if prefix[:1] in ("+", "-"):
            return sorted(prefix[0] + t for t in tags if t.startswith(prefix[1:]))
        name, colon, value = prefix.partition(":")
        if colon:
            if name.split(".")[0] in ("project", "pro"):
                return sorted(f"{name}:{p}" for p in projects if p.startswith(value) and " " not in p)
            return []
        return sorted(c + ":" for c in self.columns if c.startswith(prefix))

    def ask(self, prompt, initial="", complete=None, on_idle=None):
        h, _ = self.scr.getmaxyx()

        def show(text):
            on_idle(text.strip())
            self.draw()
        text = line_edit(self.scr, h - 1, prompt, initial, complete, " (", show if on_idle else None)
        self.shown = None
        if text is not None and "#" in text:
            self.message = "not changed: Taskwarrior reads # as the start of a comment"
            return None
        return text if text is None else text.strip()

    def ask_filter(self, name, initial=""):
        """A filter task can use, or None."""
        text = self.ask(f" {name} shows (Tab completes): ", initial, self.complete, self.preview)
        if not text:
            if text == "":
                self.message = "not changed: a context without a filter shows everything; x removes it"
            return None
        found = self.counts[text] = count_tasks(text)
        if not isinstance(found, int):
            self.message = f"not changed: {found}"
            return None
        if not found:
            self.message = "no pending task matches that filter now"
        return text

    def edit(self):
        name, kind = self.name, KINDS[self.at["settings"]]
        if self.going(name):
            self.message = f"{name} is to be removed: u keeps it"
            return
        fields = self.fields()
        if kind == "read":
            if self.kept(name):
                self.message = f"a hook keeps {name}'s filter and would write over yours: e opens {self.file(name)}"
                return
            text = self.ask_filter(name, fields["read"])
        else:
            line = self.line(name, "write")
            if line and line.kept:
                self.message = f"a hook keeps {name}'s defaults: e opens {line.path.name}"
                return
            text = self.ask(f" a task added in {name} gets: ",
                            fields["write"] or suggest_defaults(fields["read"], self.columns), self.complete)
            problem = default_problem(text, self.columns) if text else ""
            if problem:
                self.message = f"not changed: {problem}"
                return
        if text is not None and text != fields[kind]:
            self.set(name, dict(fields, **{kind: text}))

    def new_context(self):
        name = self.ask(" name for a new context: ")
        if not name:
            return
        if not re.fullmatch(r"[A-Za-z][\w-]*", name) or name in RESERVED:
            self.message = f"'{name}' can't be a context's name: letters, digits, - and _, and not {', '.join(RESERVED)}"
        elif name in self.names:
            self.message = f"there is a context {name} already"
        else:
            text = self.ask_filter(name)
            if text:
                self.set(name, {"read": text, "write": ""})
                self.list_names(name)
                self.message = self.message or f"{name} goes into {rc_path(self.taskrc)}; w writes it"
            elif not self.message:
                self.message = "no new context"

    def remove(self):
        name = self.name
        if name not in self.saved:              # never written
            self.pending.pop(name, None)
            self.undo.pop(name, None)
            self.list_names(None)
            self.message = f"{name} is gone"
        elif any(l.kept for l in self.found.get(name, [])):
            self.message = f"a hook keeps {name} and would write it again: switch its app off in the Hooks tab"
        elif name in self.on:
            self.message = f"{name} is active: Space switches it off first"
        elif name in self.kept_set:
            self.message = f"{name} is in the set tw keeps for tw @@: {', '.join(self.kept_set)}"
        elif not self.going(name):
            self.set(name, None)
            self.message = f"w removes {name} from {', '.join(sorted({l.path.name for l in self.found.get(name, [])}))}; u keeps it"

    def write(self):
        if not self.pending:
            self.message = "nothing to write"
            return
        wanted = {}
        for name, fields in self.pending.items():
            saved = self.saved.get(name, {})
            wanted[name] = fields and {k: v for k, v in fields.items() if v != saved.get(k, "")}
        try:
            changes = plan(self.taskrc, wanted)
            back = rewrite(changes)
        except (OSError, UnicodeDecodeError) as e:
            self.message = f"not written: {e}"
            return
        error = config_error()
        if error:
            back()
            self.message = f"not written: Taskwarrior can't read its config with it: {error}"
            return
        self.pending, self.undo = {}, {}
        in_set = [n for n in wanted if n in self.kept_set]
        self.reload()
        lost = [n for n, f in wanted.items()
                if (n in self.saved if f is None else any(self.saved.get(n, {}).get(k, "") != v for k, v in f.items()))]
        self.message = "written to " + ", ".join(rc_path(self.shown_path(p)) for p in changes)
        if lost:
            self.message += f", but not in effect for {', '.join(lost)}: another line sets it"
        elif in_set:
            self.message += self.rebuild_set()

    def shown_path(self, path):
        return self.taskrc if path == self.taskrc.resolve() else path

    def rebuild_set(self):
        """tw keeps a set's filter as text: have it made again from the changed contexts."""
        marker = TASK_DIR / "config" / ".cmx_stale"
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
        except OSError as e:
            return f"; the set isn't rebuilt: {e}"
        self.tw("@")                            # any tw command rebuilds it first
        self.reload()
        return "; tw rebuilds the set the next time it runs" if marker.exists() else "; the set is rebuilt"

    def tw(self, *args):
        """Run tw; (whether it worked, the last thing it said)."""
        try:
            run = subprocess.run([str(find_tw(TASK_DIR)), *args], stdin=subprocess.DEVNULL, capture_output=True, text=True)
        except OSError:
            return None, "tw isn't installed"
        said = [l for l in (run.stdout + run.stderr).splitlines() if l.strip()]
        return run.returncode == 0, said[-1].replace("[tw]", "").strip() if said else ""

    def toggle(self):
        """Switch the context on or off, beside the others that are on (tw's sets)."""
        name = self.name
        if name not in self.saved or name in self.pending:
            self.message = f"{name} has changes: w writes them first"
            return
        if name in self.on:
            args = ("@-", name) if len(self.on) > 1 else ("@", "none")
        else:
            args = ("@+", name)
        done, said = self.tw(*args)
        if done is None:                        # no tw, no sets: task's own way
            wanted = "none" if name in self.on else name
            run = subprocess.run(["task", "rc.hooks=off", "rc.confirmation=off", "context", wanted],
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True)
            done, said = run.returncode == 0, run.stderr.strip()
        was = self.on
        self.reload(name)
        if not done or self.on == was:
            self.message = f"not switched: {said}"
        else:
            self.message = f"active: {' + '.join(self.on) or 'none'}"

    def open_file(self):
        line = self.line(self.name, KINDS[self.at["settings"]]) if self.focus == "settings" else None
        line = line or (self.home(self.name) if self.name else None)
        path = line.path if line else self.taskrc
        editor, error = run_editor(self.scr, path, line.line_no + 1 if line else None)
        self.enter()
        self.reload()
        broken = config_error()
        self.message = error or (f"Taskwarrior can't read its config now: {broken}" if broken else
                                 f"back from {editor}: {rc_path(path)} reread")

    def may_quit(self):
        if not self.pending:
            return True
        key = ask_key(self.scr, f"  unsaved: {', '.join(self.pending)}   "
                                "w write · d discard · any other key stays")
        if key == ord("w"):
            self.write()
        elif key == ord("d"):
            self.pending, self.undo = {}, {}
            self.list_names(self.name)
        return not self.pending

    # ── keys ──

    def handle(self, key):
        self.message = ""
        if key in (ord("q"), 27):
            return False
        elif key in (9, curses.KEY_BTAB):
            self.focus = "contexts" if self.focus == "settings" or not self.names else "settings"
        elif key in UP + DOWN + (curses.KEY_PPAGE, curses.KEY_NPAGE):
            step = {curses.KEY_PPAGE: -10, curses.KEY_NPAGE: 10}.get(key, -1 if key in UP else 1)
            count = len(self.names) if self.focus == "contexts" else len(KINDS)
            self.at[self.focus] = max(0, min(count - 1, self.at[self.focus] + step))
        elif key == ord("n"):
            self.new_context()
        elif key == ord("e"):
            self.open_file()
        elif key == ord("w"):
            self.write()
        elif key == ord("r"):
            self.reload()
            self.message = "reread" + ("; your unsaved changes are kept" if self.pending else "")
        elif not self.names:
            pass
        elif key == ord(" "):
            self.toggle()
        elif key == ord("u"):
            self.undo_last()
        elif key in (ord("x"), curses.KEY_DC):
            self.remove()
        elif self.focus == "contexts" and key in ENTER + RIGHT:
            self.focus = "settings"
        elif self.focus == "settings" and key in LEFT:
            self.focus = "contexts"
        elif self.focus == "settings" and key in (ord("="), *ENTER):
            self.edit()
        return True


def wrap_text(text, width):
    """text in lines of at most width columns, broken at spaces where it can be."""
    lines, width = [""], max(1, width)
    for word in re.findall(r"\s*\S+", text):
        if cells(lines[-1] + word) > width and lines[-1]:
            lines.append("")
            word = word.lstrip()
        while cells(word) > width:
            part = clip(word, width) or word[:1]
            lines[-1], word = part, word[len(part):]
            lines.append("")
        lines[-1] += word
    return lines


def start(argv):
    parser = argparse.ArgumentParser(prog="tw-tweak contexts",
                                     description="Make and change contexts, and see what each one shows.")
    parser.add_argument("context", nargs="?", help="the context to start at (default: the active one)")
    args = parser.parse_args(argv)
    taskrc = get_taskrc()
    if not taskrc.exists():
        raise Unavailable(f"TASKRC not found: {taskrc}")
    if args.context and args.context not in read_settings()[0]:
        raise Unavailable(f"task has no context '{args.context}'")
    return lambda scr: ContextsScreen(scr, taskrc, args.context)

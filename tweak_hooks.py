"""The Hooks tab: which hooks and scripts are executable, which rc files are included, and what task says.

Hooks and scripts are switched with their executable bit, includes by commenting the line
out. Every change is made at once, and u takes it back.
Enter opens the page of the app a file belongs to (AppPage; what it knows is in tw_app).
o lists the settings one file overrides in another (OverridesPage in tweak_overrides).
The last list is the verbose setting, a row per word (tweak_verbosity).
"""

import argparse
import curses
import os
import re
import stat
import subprocess
from pathlib import Path

import tw_app
from tweak_overrides import OverridesPage, find_overrides
from tweak_verbosity import ORDER, STANDARD, Verbosity, Word
from tw_tui import (
    CP_ACTIVE, CP_BASE, CP_DIM, CP_HDR_DIM, CP_HDR_WARN, CP_HEADER, CP_SELECTED, CP_TITLE, CP_WARN, Tab,
    Unavailable, area, ask_key, cells, clip, draw_frame, draw_header, draw_status, get_taskrc, init_colors, popup, put, rc_path,
    run_editor, scroll_to, task_lines, ui_mode)

# In the order Taskwarrior runs them
HOOK_EVENTS = ("on-launch", "on-add", "on-modify", "on-exit")
OTHER = "not a hook"            # Taskwarrior never runs it: a library, notes…
SKIP_EXTS = {".pyc", ".pyo", ".md", ".txt", ".rst"}
EXEC = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH

HOOKS_W, SCRIPTS_W, INCLUDES_MIN_W, VERBOSITY_MIN_W, VERBOSITY_W = 38, 34, 26, 32, 70

_INC_RE = re.compile(r"^(\s*)(#\s*)?include\s+(\S+)")

# ──────────────────────────────────────────────────────────────
# Where things are
# ──────────────────────────────────────────────────────────────

def task_dir(dev=False):
    return Path(os.environ.get("TW_TASK_DIR") or Path.home() / (".task-dev" if dev else ".task"))


def hooks_are_off():
    """Whether rc.hooks is off. Asked with an empty hooks folder, so that asking runs none."""
    try:
        out = subprocess.run(["task", "rc.hooks.location=/nonexistent", "rc.verbose=nothing", "_get", "rc.hooks"],
                             stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout
    except OSError:
        return False
    return out.strip().lower() in ("off", "0", "no", "n", "false")


def get_hooks_dir(dev=False):
    """The folder Taskwarrior itself uses: hooks.location, else hooks/ beside the data."""
    if dev or os.environ.get("TW_TASK_DIR"):
        return task_dir(dev) / "hooks"
    for key, sub in (("rc.hooks.location", ""), ("rc.data.location", "hooks")):
        found = task_lines("rc.verbose=nothing", "_get", key)
        if found:
            return Path(found[0]).expanduser() / sub
    return task_dir() / "hooks"


def read_wrappers(base):
    """Script name → [(keyword, type)], from tw's registry: what tw runs the script for."""
    wrappers = {}
    try:
        lines = (base / "config" / ".tw_wrappers").read_text().splitlines()
    except OSError:
        return wrappers
    for line in lines:
        parts = [p.strip() for p in line.split("|")]
        if len(parts) > 1 and not line.startswith("#"):
            kind = parts[3].lower() if len(parts) > 3 else "command"
            wrappers.setdefault(parts[1], []).append((parts[0], kind))
    return wrappers

# ──────────────────────────────────────────────────────────────
# Hooks and scripts
# ──────────────────────────────────────────────────────────────

class Program:
    """A file that is on or off by its executable bit."""

    def __init__(self, path):
        self.path = path
        self.name = path.name
        self.event = next((e for e in HOOK_EVENTS if self.name.startswith(e)), OTHER)
        try:
            st = path.stat()
        except OSError:                     # a link to nothing
            self.mode = self.file = None
        else:
            self.mode, self.file = st.st_mode, (st.st_dev, st.st_ino)
        self.on = self.mode is not None and os.access(path, os.X_OK)


def load_programs(folder):
    if not folder.is_dir():
        return []
    return sorted((Program(f) for f in folder.iterdir()
                   if (f.is_symlink() or f.is_file()) and not f.is_dir()
                   and not f.name.startswith(".") and f.suffix not in SKIP_EXTS),
                  key=lambda p: p.name.lower())


def switch(programs, on):
    """Set the executable bit of each; return a function that puts the old modes back."""
    before = {}
    for p in programs:
        if p.mode is not None and p.file not in before:
            before[p.file] = (p.path, p.mode)
    done = []

    def undo():
        for path, mode in done:
            path.chmod(stat.S_IMODE(mode))

    try:
        for path, mode in before.values():
            path.chmod(stat.S_IMODE(mode | EXEC if on else mode & ~EXEC))
            done.append((path, mode))
    except OSError:
        undo()
        raise
    return undo

# ──────────────────────────────────────────────────────────────
# Includes
# ──────────────────────────────────────────────────────────────

class Include:
    def __init__(self, source, line_no, text, match):
        self.source, self.line_no, self.text = source, line_no, text
        self.on = not match.group(2)
        self.target = resolve_include(source, match.group(3))
        self.missing = not self.target.exists()


def resolve_include(source, name):
    """As Taskwarrior does: a relative path starts from the including file's folder,
    then from its own themes folder."""
    path = Path(name).expanduser()
    if path.is_absolute():
        return path
    places = [source.parent / path, Path("/usr/share/taskwarrior") / path,
              Path("/usr/local/share/taskwarrior") / path]
    return next((p for p in places if p.exists()), places[0])


def rc_lines(taskrc):
    """(file, line number, that file's lines) for every line of taskrc and all it includes, in the
    order task reads them: of the lines that set one thing, the last counts."""
    def walk(path, above):
        real = path.resolve()
        if real in above or len(above) > 10:
            return
        try:
            lines = path.read_text().splitlines()
        except (OSError, UnicodeDecodeError):
            return
        for i, line in enumerate(lines):
            include = re.match(r"^\s*include\s+(.+?)\s*$", line.split("#")[0])
            if include:
                yield from walk(resolve_include(path, include.group(1)), above | {real})
            else:
                yield path, i, lines
    return walk(taskrc, frozenset())


def is_switch(item):
    """Whether a commented include is a line switched off, rather than a sentence or an
    example in a file's own notes (# include ~/.task/config/this.rc)."""
    return (item.target.suffix in (".rc", ".theme") or not item.missing) and \
        item.target.resolve() != item.source.resolve()


def load_includes(taskrc, max_depth=1):
    """[(file, [Include])]: .taskrc, then the files it includes that have includes themselves.
    Deeper ones (events.rc's, say) are their own app's business."""
    seen, result = set(), []

    def walk(path, depth):
        if depth > max_depth or path.resolve() in seen:
            return
        seen.add(path.resolve())
        try:
            lines = path.read_text().splitlines()
        except (OSError, UnicodeDecodeError):
            return
        found = [Include(path, i, line, m) for i, line in enumerate(lines)
                 for m in [_INC_RE.match(line)] if m]
        found = [item for item in found if item.on or is_switch(item)]
        if found:
            result.append((path, found))
        for item in found:
            if item.on:
                walk(item.target, depth + 1)

    walk(taskrc, 0)
    return result


class Changed(Exception):
    """A file isn't what it was when we read it."""


def rewrite(changes):
    """Write {path: text}; return a function that puts the old texts back, unless something
    else has written to a file since."""
    before = {path: path.read_text() if path.exists() else None for path in changes}
    for path, text in changes.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def undo():
        for path, text in changes.items():
            if not path.exists() or path.read_text() != text:
                raise Changed(f"{rc_path(path)} has changed since: not undone")
        for path, text in before.items():
            path.unlink() if text is None else path.write_text(text)
    return undo


def put_back(path, before, after):
    """A function that gives path its old bytes again, unless something else has written to it
    since. None stands for no file."""
    def undo():
        if (path.read_bytes() if path.exists() else None) != after:
            raise Changed(f"{rc_path(path)} has changed since: not undone")
        path.write_bytes(before)
    return undo


def switch_include(item):
    lines = item.source.read_text().splitlines(keepends=True)
    if item.line_no >= len(lines) or lines[item.line_no].rstrip("\r\n") != item.text:
        raise Changed(f"{rc_path(item.source)} has changed: r rereads it")
    line = lines[item.line_no]
    if item.on:
        lines[item.line_no] = re.sub(r"^(\s*)", r"\1#", line, count=1)
    else:
        lines[item.line_no] = re.sub(r"^(\s*)# ?", r"\1", line, count=1)
    return rewrite({item.source: "".join(lines)})


def switch_app(hooks, includes, on):
    """Hooks and include lines together, as one change; all or nothing."""
    undos = []

    def undo():
        while undos:
            undos[-1]()
            undos.pop()

    try:
        undos.append(switch(hooks, on))
        for item in includes:
            undos.append(switch_include(item))
    except (OSError, Changed):
        undo()
        raise
    return undo


def plan_migration(taskrc, included):
    """The includes to move from .taskrc to included.rc. Not apps.rc: tw writes it, and it has to stay first.
    Not local.rc: it is this station's own, and has to stay last so that it wins."""
    local, apps = included.parent.parent / "local.rc", included.parent / "apps.rc"
    return [item for path, items in load_includes(taskrc, 0) for item in items
            if item.on and item.target.resolve() not in (included.resolve(), local.resolve(), apps.resolve())]


def migrate(taskrc, included, items):
    """Move items to included.rc, which .taskrc then includes where the first of them was."""
    lines = taskrc.read_text().splitlines(keepends=True)
    if any(i.line_no >= len(lines) or lines[i.line_no].rstrip("\r\n") != i.text for i in items):
        raise Changed(f"{rc_path(taskrc)} has changed: r rereads it")
    pointed = any(i.on and i.target.resolve() == included.resolve()
                  for _, found in load_includes(taskrc, 0) for i in found)
    old = included.read_text() if included.exists() else ""
    if old and not old.endswith("\n"):
        old += "\n"
    moved = "".join(f"include {rc_path(i.target)}\n" for i in items)
    for item in items:
        lines[item.line_no] = "#" + lines[item.line_no]
    if not pointed:
        first = items[0].line_no
        lines[first] = f"include {rc_path(included)}\n" + lines[first]
    return rewrite({included: old + moved, taskrc: "".join(lines)})

# ──────────────────────────────────────────────────────────────
# Screen
# ──────────────────────────────────────────────────────────────

class Panel:
    """A list with section headings (strings) between its items."""

    def __init__(self, title):
        self.title = title
        self.rows = []
        self.cursor = self.scroll = 0

    @property
    def items(self):
        return [r for r in self.rows if not isinstance(r, str)]

    @property
    def item(self):
        return self.rows[self.cursor] if self.items else None

    def set(self, rows):
        self.rows = rows
        self.cursor = min(self.cursor, max(0, len(rows) - 1))
        if self.items and isinstance(self.rows[self.cursor], str):
            self.move(1) or self.move(-1)

    def point(self, i):
        """Put the cursor on row i; False if that is a heading, or nothing."""
        if i >= len(self.rows) or isinstance(self.rows[i], str):
            return False
        self.cursor = i
        return True

    def move(self, step):
        """Move over step items, past headings; False if there is none that way."""
        spots = [i for i, r in enumerate(self.rows) if not isinstance(r, str)]
        ahead = [i for i in spots if i > self.cursor] if step > 0 else [i for i in reversed(spots) if i < self.cursor]
        if not ahead:
            return False
        self.cursor = ahead[min(abs(step), len(ahead)) - 1]
        return True


# ──────────────────────────────────────────────────────────────
# The app page: Enter on a hook, script or include
# ──────────────────────────────────────────────────────────────

class Entry:
    """A row of the page: kind is info, readme, program, config, new or other; item the Program, for a
    config its Include lines, for a new default the NewDefault."""

    def __init__(self, kind, name, path=None, item=None):
        self.kind, self.name, self.path, self.item = kind, name, path, item

    @property
    def key(self):
        return self.kind, self.path


class AppPage:
    FILES_W = 38

    def __init__(self, host, path):
        self.host, self.scr, self.origin = host, host.scr, path
        self.base = host.base
        self.app = tw_app.find_app(path, tw_app.app_files(self.base))
        self.files = Panel("Files")
        self.in_text = False                # whether the arrows scroll the text
        self.scroll, self.shown, self.laid = 0, None, None
        self.body_h = 1                     # until draw() knows
        self.tracked = {}
        self.wide, self.change, self.starts = True, 0, []       # the change of a new default selected
        self.info = None
        if self.app:
            self.info = host.infos.get(self.app) or tw_app.AppInfo(self.app, tw_app.find_tw(self.base))
            host.infos[self.app] = self.info
        self.reload()
        self.select(path)

    def select(self, path):
        self.files.cursor = next((i for i, r in enumerate(self.files.rows)
                                  if isinstance(r, Entry) and r.path == path), self.files.cursor)

    def reload(self):
        """Reread the files, keeping the cursor on the same one."""
        old = self.files.item
        self.version, paths = tw_app.app_files(self.base).get(self.app, ("", []))
        paths, listed = list(paths), set(paths)
        if self.app:
            paths += [self.base / tw_app.FOLDERS[kind] / name for name, kind in self.info.files
                      if kind in tw_app.FOLDERS]
            paths.append(self.base / "config" / f"{self.app}.rc")
        paths.append(self.origin)
        lines = [i for _, found in load_includes(self.host.taskrc) for i in found]
        hooks, scripts, configs, others, seen = [], [], [], [], set()
        for path in paths:
            if path in seen or tw_app.is_secret(path) or path.suffix == ".new" and path.with_suffix("") in paths:
                continue
            seen.add(path)
            if not (path.exists() or path.is_symlink() or path in listed or path == self.origin):
                continue
            if path.parent == self.host.hooks_dir:
                hooks.append(Entry("program", path.name, path, Program(path)))
            elif path.parent == self.host.scripts_dir:
                scripts.append(Entry("program", path.name, path, Program(path)))
            elif path.suffix not in SKIP_EXTS:
                same = [i for i in lines if i.target.resolve() == path.resolve()]
                if same or path.parent == self.base / "config" or path.suffix in (".rc", ".theme"):
                    configs.append(Entry("config", path.name, path, same))
                    new = tw_app.new_path(path)
                    if path.is_file() and new.is_file():
                        configs.append(Entry("new", new.name, new, tw_app.NewDefault(path)))
                else:                       # a systemd unit, a library elsewhere…
                    others.append(Entry("other", path.name, path))
        hooks.sort(key=lambda e: ((*HOOK_EVENTS, OTHER).index(e.item.event), e.name))
        rows = [Entry("info", "Info")]
        readme = next((f for f in [self.base / "docs" / f"{self.app or self.origin.stem}_README.md",
                                   *(p for p in paths if p.suffix == ".md")] if f.is_file()), None)
        if readme:
            rows.append(Entry("readme", "Readme", readme))
        for title, group in (("hooks", hooks), ("scripts", scripts), ("config", configs), ("other files", others)):
            rows += [title, *group] if group else []
        self.files.set(rows)
        if old:
            self.files.cursor = next((i for i, r in enumerate(rows)
                                      if isinstance(r, Entry) and r.key == old.key), self.files.cursor)
        self.hooks = [e.item for e in hooks if e.item.event != OTHER and e.item.mode is not None]
        own = {p.resolve() for p in seen}
        # Not the lines inside the app's own rc: they come and go with it
        self.includes = [i for e in configs if e.kind == "config" for i in e.item if i.source.resolve() not in own]
        self.laid = None

    def close(self):
        if self.info and not self.info.done:
            self.info.close()
            del self.host.infos[self.app]

    # ── what can be done with a file ───────────────────────────

    def is_state(self, entry):
        """A config that a program writes: named so, or installed by the app without being in
        the registry's list of its files."""
        if entry.path.stem.endswith("-state"):
            return True
        return bool(self.app and self.info.files and entry.path in
                    tw_app.app_files(self.base).get(self.app, ("", []))[1]
                    and entry.path.name not in [name for name, _ in self.info.files])

    def state(self, entry):
        """(mark, color) of a row."""
        if entry.kind in ("info", "readme"):
            return " ", CP_BASE
        if entry.kind == "program":
            if entry.item.mode is None:
                return "✗", CP_WARN
            return ("●", CP_ACTIVE) if entry.item.on else ("○", CP_DIM)
        if not entry.path.exists():
            return "✗", CP_WARN
        if entry.kind == "new":
            return ("+", CP_WARN) if entry.item.changes or entry.item.error else ("·", CP_DIM)
        if entry.kind == "other":
            return " ", CP_BASE
        return ("●", CP_ACTIVE) if any(i.on for i in entry.item) else \
            ("○", CP_DIM) if entry.item else ("·", CP_BASE)

    def notes(self, entry):
        """[(text, style)] lines that go above a file's text."""
        path = entry.path
        out = [[(rc_path(path), "bold")]]
        if path.is_symlink():
            out.append([(f"a link to {rc_path(path.resolve())}", "warn")])
        if entry.kind == "program":
            on = "on" if entry.item.on else "off"
            event = entry.item.event if path.parent == self.host.hooks_dir else "script"
            out.append([(f"{event}, {on}; read-only here: an update of the app replaces it", "dim")])
            return out
        if entry.kind == "new":
            name, n = entry.item.target.name, len(entry.item.changes)
            if entry.item.error:
                return [*out, [(entry.item.error, "warn")]]
            out.append([(f"The app's new default, left by an update on {entry.item.date}. "
                         f"Taskwarrior doesn't read it: {name} is still as you had it.", "dim")])
            return [*out, [(f"{n} change{'s' * (n != 1)}: ", ""), ("- yours", "warn"), ("  ", ""), ("+ new", "code")]
                    if n else [(f"Nothing in it that {name} doesn't have, except perhaps the value of a line "
                                "that a hook writes. x removes it.", "")]]
        if entry.kind == "other":
            return [*out, [("read-only here: an update of the app replaces it", "dim")]]
        for i in entry.item:
            out.append([(f"{'included' if i.on else 'switched off'}: line {i.line_no + 1} of {rc_path(i.source)}", "dim")])
        if not entry.item:
            out.append([("no include line: Taskwarrior doesn't read it, though the app's own programs may", "dim")])
        if self.is_state(entry):
            out.append([("written by the app as it runs: view only", "warn")])
        if path not in self.tracked:
            self.tracked[path] = tw_app.git_tracks(self.base, path)
        if self.tracked[path]:
            out.append([(f"in {rc_path(self.base)}'s git: a gittw sync takes edits to your other stations", "dim")])
        return out

    # ── drawing ────────────────────────────────────────────────

    def info_lines(self, width):
        if not self.app:
            out = tw_app.wrap([("No app in tw's manifest lists this file.", "dim")], width)
            return [*out, [], [(rc_path(self.origin), "bold")]]
        fields, out = self.info.fields, []
        out.append([(self.app, "title"), (f"  {self.version}", "")])
        if fields.get("Description"):
            out += [[], *tw_app.wrap([(fields["Description"], "")], width)]
        out.append([])
        latest = fields.get("Version")
        if latest and self.version and latest != self.version:
            out.append([(f"The registry has {latest}: tw -u {self.app}", "warn")])
        for name in ("Type", "Repository"):
            if name in fields:
                out += tw_app.wrap([(f"{name:<12}", "dim"), (fields[name], "")], width, 12)
        words = [f"tw {k}" if kind == "command" else f"{e.name}, around every tw command ({kind})"
                 for e in self.files.items if e.kind == "program" and e.path.parent == self.host.scripts_dir
                 for k, kind in self.host.wrappers.get(e.name, [])]
        if words:
            out += tw_app.wrap([(f"{'Runs as':<12}", "dim"), (", ".join(words), "")], width, 12)
        if self.hooks:
            out.append([(f"{'Hooks':<12}", "dim"), (f"{sum(h.on for h in self.hooks)} of {len(self.hooks)} on", "")])
        for e in self.files.items:
            if e.kind == "config":
                word = "missing" if not e.path.exists() else "included" if any(i.on for i in e.item) else \
                    "include switched off" if e.item else "no include line"
                out.append([(f"{'Config':<12}", "dim"), (f"{e.name}: {word}", "")])
            elif e.kind == "new" and e.item.changes:
                n = len(e.item.changes)
                out.append([(" " * 12, "dim"), (f"{e.name}: a new default, {n} change{'s' * (n != 1)}", "warn")])
        if not self.info.done:
            out += [[], [("asking tw -i …", "dim")]]
        elif self.info.error:
            out += [[], *tw_app.wrap([(self.info.error, "warn")], width)]
        return out

    def text_lines(self, width):
        entry = self.files.item
        if entry.kind == "info":
            return self.info_lines(width)
        if entry.kind == "new":
            out = [line for note in self.notes(entry) for line in tw_app.wrap(note, width)] + [[]]
            self.change = max(0, min(self.change, len(entry.item.changes) - 1))
            lines, starts = entry.item.lay_out(width, self.change)
            self.starts = [len(out) + s for s in starts]
            return out + lines
        text, error = tw_app.read_text(entry.path)
        if entry.kind == "readme":
            return tw_app.markdown(text, width) if not error else [[(error, "warn")]]
        out = [line for note in self.notes(entry) for line in tw_app.wrap(note, width)]
        return [*out, [], *([[(error, "warn")]] if error else tw_app.source(text, width))]

    def draw(self, top, tabs):
        scr = self.scr
        h, w = scr.getmaxyx()
        H, D, WN = (curses.color_pair(c) for c in (CP_HEADER, CP_HDR_DIM, CP_HDR_WARN))
        head = [(" ", D), (self.app or self.origin.name, H | curses.A_BOLD), (f" {self.version}", D)]
        if self.host.hooks_off:
            head.append(("  hooks=off: Taskwarrior runs none of them", WN | curses.A_BOLD))
        if self.info and "Description" in self.info.fields:
            head.append((f"  {self.info.fields['Description']}", D))
        draw_header(scr, [*tabs, head])
        entry = self.files.item
        self.body_h = body_h = max(1, h - top - 1)
        wide = self.wide = w >= self.FILES_W + 36
        x = self.FILES_W if wide else 0
        width = max(1, w - x - 3)
        if self.shown != entry.key:
            self.shown, self.scroll, self.laid, self.change = entry.key, 0, None, 0
        if self.laid is None or self.laid[0] != width:
            self.laid = width, self.text_lines(width)
        lines = self.laid[1]
        self.scroll = max(0, min(self.scroll, len(lines) - body_h))
        title = entry.name
        if len(lines) > body_h:
            title += f" {(self.scroll + body_h) * 100 // len(lines)}%"
        frame = [(0, "Files", not self.in_text), (x, title, self.in_text)]
        draw_frame(scr, top - 1, frame if wide else [frame[self.in_text]])
        if wide or not self.in_text:
            self.draw_files(top, (x or w) - 1, body_h)
        if wide or self.in_text:
            area(top, x, body_h, w - x, lambda row, col: self.touch(True) and None, self.scroll_text)
            bold = curses.A_BOLD
            styles = {"": (CP_BASE, 0), "title": (CP_TITLE, bold), "code": (CP_ACTIVE, 0), "dim": (CP_DIM, 0),
                      "bold": (CP_BASE, bold), "warn": (CP_WARN, 0)}
            for y, line in enumerate(lines[self.scroll:self.scroll + body_h], top):
                col = 0
                for text, style in line:
                    text = tw_app.clip(text, width - col)
                    pair, attr = styles[style]
                    put(scr, y, x + 1 + col, text, curses.color_pair(pair) | attr)
                    col += tw_app.cells(text)
        draw_status(scr, "  " + (self.host.message or self.keys(entry)), keys=not self.host.message)
        scr.refresh()

    def touch(self, in_text):
        self.in_text = in_text
        return True

    def scroll_text(self, steps):
        self.scroll += steps

    def draw_files(self, top, width, body_h):
        p = self.files
        p.scroll = scroll_to(p.cursor, p.scroll, body_h)
        area(top, 0, body_h, width, lambda row, col: self.touch(False) and p.point(p.scroll + row),
             lambda steps: self.touch(False) and p.move(steps))
        for y, (i, row) in enumerate(list(enumerate(p.rows))[p.scroll:p.scroll + body_h], top):
            if isinstance(row, str):
                put(self.scr, y, 0, f"── {row} ".ljust(width, "─"), curses.color_pair(CP_TITLE) | curses.A_BOLD, width)
                continue
            mark, color = self.state(row)
            attr = curses.color_pair(color)
            if i == p.cursor:
                attr = curses.color_pair(CP_TITLE if self.in_text else CP_SELECTED) | curses.A_BOLD
            put(self.scr, y, 0, f" {mark} {row.name}".ljust(width), attr, width)

    def keys(self, entry):
        keys = ["Esc back"]
        if entry.kind == "program" or entry.kind == "config" and entry.item:
            keys.append("Space on/off")
        if self.app and (self.hooks or self.includes):
            keys.append(f"a app {'off' if self.any_on() else 'on'}")
        if entry.kind == "config" and not self.is_state(entry):
            keys.append("e edit")
        if entry.kind == "new":
            keys += ["n/p change", "t take it"] if entry.item.changes else []
            keys += [f"e edit {entry.item.target.name}", "x remove"]
        if self.host.undo:
            keys.append(f"u undo {self.host.undo[-1][0]}")
        return "  ".join([*keys, "Tab files" if self.in_text else "Tab text", "PgUp/PgDn scroll", "q quit"])

    # ── actions ────────────────────────────────────────────────

    def any_on(self):
        return any(i.on for i in self.hooks + self.includes)

    def toggle(self):
        entry = self.files.item
        if entry.kind == "program":
            self.host.toggle(entry.item)
        elif entry.kind == "config":
            if entry.item:
                self.host.toggle(next((i for i in entry.item if i.on), entry.item[0]))
            else:
                self.host.message = f"no include line for {entry.name}, so nothing to switch"

    def toggle_app(self):
        """All the app's hooks and its includes; never its scripts, which only run when asked."""
        host, on = self.host, not self.any_on()
        hooks = [h for h in self.hooks if h.on != on]
        lines, targets = [], set()
        for i in self.includes:
            if i.on != on and not (on and (i.missing or i.target.resolve() in targets)):
                lines.append(i)
                targets.add(i.target.resolve())
        if not self.app or not (hooks or lines):
            host.message = "no hooks or includes to switch"
            return
        state = "on" if on else "off"
        what = ", ".join(f"{n} {word}{'s' * (n != 1)}" for n, word in
                         ((len(hooks), "hook"), (len(lines), "include")) if n)
        if lines and not on and ask_key(
                self.scr, f"  {self.app} off: {what}. Its rc may define things your tasks or other "
                          "config use. Go on?   y yes · any other key no") != ord("y"):
            return
        if host.do(f"{self.app} {state}", switch_app, hooks, lines, on):
            host.message = f"{self.app} {state}: {what}; scripts untouched"

    def show_change(self, step=0):
        """Select a change of the new default and bring it into view; False if it was already there."""
        n = max(0, min(self.change + step, len(self.starts) - 1))
        seen = (self.wide or self.in_text) and n == self.change and \
            self.scroll <= self.starts[n] < self.scroll + self.body_h
        if not seen:
            self.change, self.laid = n, None
            self.in_text = self.in_text or not self.wide
            self.scroll = max(0, self.starts[n] - 1)
        return not seen

    def may_change(self, new):
        """Whether new's config can be written: not the app's own, and still as it was compared."""
        if self.is_state(Entry("config", new.target.name, new.target, [])):
            self.host.message = f"{new.target.name} is written by the app as it runs: view only"
        elif not new.target.is_file() or new.target.read_bytes() != new.data:
            self.host.message = f"{new.target.name} has changed: r rereads it"
        else:
            return True
        return False

    def may_lose(self, name, change):
        """Ask, naming every setting of the user's that taking change removes or replaces."""
        h, w = self.scr.getmaxyx()
        keys = "y take it · any other key no"
        title = f"This removes settings from your {name}" if change.lost else f"This changes settings in your {name}"
        rows = [f"removed  {n} = {change.before[n]}" for n in change.lost] + \
               [f"changed  {n}: {old or 'empty'} → {value or 'empty'}" for n, old, value in change.replaced]
        lines = ["".join(t for t, _ in line) for row in rows
                 for line in tw_app.wrap([(tw_app.clean(row), "")], max(8, w - 8), 9)]
        room = max(1, h - 6)                # popup cuts what doesn't fit: the keys must stay in view
        if len(lines) > room:
            lines = lines[:room - 1] + ["… and more: see the - lines of this change"]
        key = popup(self.scr, title, [*lines, "", keys] if h > 6 else [keys])
        self.scr.clear()
        return key == ord("y")

    def take(self):
        """Put the selected change of a new default in the user's config."""
        entry, host = self.files.item, self.host
        if self.show_change():
            host.message = "this is the change t takes: t again"
            return
        new, change = entry.item, entry.item.changes[self.change]
        if not self.may_change(new):
            return
        if (change.lost or change.replaced) and not self.may_lose(new.target.name, change):
            host.message = f"not taken: {new.target.name} stays as it is"
            return
        after = new.with_change(change)
        try:
            new.target.write_bytes(after)
        except OSError as e:
            host.message = f"{new.target.name}: {e.strerror}"
            return
        self.written(f"change to {new.target.name}", new.target, new.data, after)
        if not self.files.item.item.changes and "u undoes" not in host.message:
            host.message = f"{new.target.name} has all of it now: x removes {new.path.name}"

    def remove_new(self):
        entry, host = self.files.item, self.host
        try:
            before = entry.path.read_bytes()
            entry.path.unlink()
        except OSError as e:
            host.message = f"{entry.name}: {e.strerror}"
            return
        host.undo.append((f"removal of {entry.name}", put_back(entry.path, before, None)))
        self.select(entry.item.target)
        host.reload()
        host.message = f"{entry.name} removed; {entry.item.target.name} stays as it is"

    def written(self, what, path, before, after):
        """After a config was changed: its undo, and whether Taskwarrior still reads it."""
        host = self.host
        host.undo.append((what, put_back(path, before, after)))
        host.reload()
        included = any(i.on for e in self.files.items if e.kind == "config" and e.path == path for i in e.item)
        problem = tw_app.config_error()
        host.message = f"Taskwarrior can't read its config now: {problem}   u undoes the {what.split()[0]}" if problem \
            else f"{path.name} saved" + ("; Taskwarrior reads its config fine" if included else "")

    def edit(self):
        entry, host = self.files.item, self.host
        if entry.kind == "new":             # the user's own file, with this one to read beside it
            entry = Entry("config", entry.item.target.name, entry.item.target)
        if entry.kind != "config":
            host.message = "only config files can be edited here"
            return
        if self.is_state(entry):
            host.message = f"{entry.name} is written by the app as it runs: view only"
            return
        path = entry.path
        try:
            before = path.read_bytes()
            name, error = run_editor(self.scr, path)
            after = path.read_bytes()
        except OSError as e:
            host.message = f"{entry.name}: {e.strerror}"
            host.reload()
            return
        if error or after == before:
            host.message = error or f"{entry.name} unchanged"
            return
        self.written(f"edit of {entry.name}", path, before, after)

    def handle(self, key):
        """Act on a key: False to quit, None to go back to the lists."""
        page = max(1, self.body_h - 1)
        steps = {curses.KEY_UP: -1, ord("k"): -1, curses.KEY_DOWN: 1, ord("j"): 1,
                 curses.KEY_HOME: -10**6, ord("g"): -10**6, curses.KEY_END: 10**6, ord("G"): 10**6}
        if key in (ord("q"), ord("Q")):
            return False
        if key in (27, curses.KEY_BACKSPACE, 127, 8):
            return None
        if key in steps:
            if self.in_text:
                self.scroll += steps[key]
            else:
                self.files.move(steps[key])
        elif key in (curses.KEY_PPAGE, curses.KEY_NPAGE):
            self.scroll += page if key == curses.KEY_NPAGE else -page
        elif key in (ord("\t"), curses.KEY_BTAB, 10, 13):
            self.in_text = not self.in_text
        elif key in (curses.KEY_LEFT, curses.KEY_RIGHT):
            self.in_text = key == curses.KEY_RIGHT
        elif key == ord(" "):
            self.toggle()
        elif key == ord("a"):
            self.toggle_app()
        elif key == ord("e"):
            self.edit()
        elif key in map(ord, "nptx"):
            entry = self.files.item
            if entry.kind != "new":
                self.host.message = "that key is for a new default (.new), under config"
            elif key == ord("x"):
                self.remove_new()
            elif not entry.item.changes:
                self.host.message = "no changes to go through: x removes it"
            elif key == ord("t"):
                self.take()
            else:
                self.show_change(1 if key == ord("n") else -1)
        elif key == ord("u"):
            self.host.undo_last()
        elif key == ord("r"):
            self.tracked.clear()
            self.host.reload()
            self.host.message = "reread"
        return True


class HooksScreen(Tab):
    def __init__(self, scr, hooks_dir, scripts_dir, taskrc, included):
        self.scr = scr
        self.hooks_dir, self.scripts_dir = hooks_dir, scripts_dir
        self.taskrc, self.included = taskrc, included
        self.base = included.parent.parent
        self.page, self.infos = None, {}    # the app page when open; tw -i answers by app
        self.listing = None                 # the overrides page when open
        self.hooks, self.scripts, self.includes = Panel("Hooks"), Panel("Scripts"), Panel("Includes")
        self.verbosity = Panel("Verbosity")
        self.panels = [self.hooks, self.scripts, self.includes, self.verbosity]
        self.focus = self.hooks
        self.undo = []                      # [(what was done, function)]
        self.last_new = None                # the config whose new default n opened last
        self.reload()

    def reload(self):
        apps = tw_app.app_files(self.base)
        self.wrappers = read_wrappers(self.base)
        self.hooks_off = hooks_are_off()
        self.new = tw_app.new_defaults(self.base)
        programs = load_programs(self.hooks_dir)
        rows = []
        for event in (*HOOK_EVENTS, OTHER):
            group = [p for p in programs if p.event == event]
            rows += [event, *group] if group else []
        self.hooks.set(rows)
        self.scripts.set(load_programs(self.scripts_dir))
        self.includes.set([row for path, items in load_includes(self.taskrc)
                           for row in (rc_path(path), *items)])
        self.overrides = find_overrides(rc_lines(self.taskrc), apps)
        self.verbose = Verbosity(rc_lines(self.taskrc), apps)
        self.verbosity.set(self.verbose.rows)
        self.beats = {}                     # path → how many settings of yours it wins over
        for o in self.overrides:
            if o.wrong:
                self.beats[o.wins.path] = self.beats.get(o.wins.path, 0) + 1
        self.apps = {}                      # path → (app, version)
        for path in {self.path(i) for p in self.panels[:3] for i in p.items}:
            app = tw_app.find_app(path, apps)
            if app:
                self.apps[path] = app, apps[app][0]
        if self.page:
            self.page.reload()
        if self.listing:
            self.listing.reload()

    @staticmethod
    def path(item):
        return item.target if isinstance(item, Include) else item.path

    def related(self, row):
        """Whether row belongs to the app of the selected item, and isn't that item."""
        item = self.focus.item
        if item is None or row is item or isinstance(row, (str, Word)) or isinstance(item, Word):
            return False
        app = self.apps.get(self.path(item))
        return app is not None and self.apps.get(self.path(row)) == app

    def idle_due(self):
        return bool(self.page and self.page.info and not self.page.info.done)

    def idle(self):
        if self.page.info.poll():
            self.page.reload()

    # ── drawing ────────────────────────────────────────────────

    def enter(self):
        init_colors(ui_mode())
        self.scr.bkgd(" ", curses.color_pair(CP_BASE))
        self.reload()

    def app_name(self, item, attr):
        app = self.apps.get(self.path(item))
        return [("  " + " ".join(app), attr)] if app else []

    def header(self):
        H, D, WN = (curses.color_pair(c) for c in (CP_HEADER, CP_HDR_DIM, CP_HDR_WARN))
        segs, item = [(" ", D)], self.focus.item
        if self.hooks_off:
            segs.append(("hooks=off: Taskwarrior runs none of them  ", WN | curses.A_BOLD))
        if isinstance(item, Program):
            segs.append((rc_path(item.path), H | curses.A_BOLD))
            if item.path.is_symlink():
                segs.append((f" → {rc_path(item.path.resolve())}", H))
            if item.mode is None:
                segs.append(("  nothing there", WN))
            segs += self.app_name(item, D)
            if self.focus is self.scripts:
                segs += [(f"  tw {keyword}" if kind == "command" else f"  tw runs it around every command ({kind})", D)
                         for keyword, kind in self.wrappers.get(item.name, [])]
        elif isinstance(item, Word):
            segs.append((item.name, H | curses.A_BOLD))
            if item.note:
                segs.append((f"  {item.note}", WN))
            segs += [(f"  {item.sample}", H), (f"  {self.verbose.where}", D)]
        elif item:
            segs += [(rc_path(item.target), H | curses.A_BOLD),
                     *self.app_name(item, D),
                     (f"  line {item.line_no + 1} of {rc_path(item.source)}", D)]
            if item.missing:
                segs.append(("  no such file", WN))
            if item.on and self.beats.get(item.target):
                segs.append((f"  wins over {self.beats[item.target]} of your settings: o", WN))
        return segs

    def draw(self):
        scr = self.scr
        h, w = scr.getmaxyx()
        scr.erase()
        self.top = len(self.tabs) + 2
        if self.page:
            self.page.draw(self.top, self.tabs)
            return
        if self.listing:
            self.listing.draw(self.top, self.tabs)
            return
        draw_header(scr, [*self.tabs, self.header()])
        shown = self.layout(w)
        body_h = max(1, h - self.top - 1)
        for panel, _, _ in shown:
            self.scroll_panel(panel, body_h)
        draw_frame(scr, self.top - 1, [(x, self.title(p) + self.unseen(p, body_h), p is self.focus)
                                       for p, x, _ in shown])
        for panel, x, width in shown:
            self.draw_panel(panel, x, width, body_h)
        if self.message:
            bar = "  " + self.message
        else:
            words = self.focus is self.verbosity
            bar = "  Space on/off" + ("  d say nothing  s standard  e everything" if words else
                                      "  Enter app page  v verbosity") + \
                  ("  d all off  e all on" if self.focus is self.hooks else "") + \
                  ("  m move .taskrc's to included.rc" if self.focus is self.includes else "") + \
                  (f"  o overrides ({sum(self.beats.values())} of yours)" if self.beats else
                   "  o overrides" if self.focus is self.includes else "") + \
                  (f"  n new defaults ({len(self.new)})" if self.new else "") + \
                  (f"  u undo {self.undo[-1][0]}" if self.undo else "") + "  Tab panel  r reread  q quit"
        draw_status(scr, bar, keys=not self.message)
        scr.refresh()

    def layout(self, w):
        """[(list, x, width)]: all four side by side, or the three around the focused one, or that one alone."""
        last = self.focus is self.verbosity
        rest = w - HOOKS_W - SCRIPTS_W
        full = max([INCLUDES_MIN_W, *(cells(self.name(i)) + 5 for i in self.includes.items)])  # no row of it cut
        if rest >= full + VERBOSITY_MIN_W:
            full = max(full, rest - VERBOSITY_W)
            columns = [(self.hooks, HOOKS_W), (self.scripts, SCRIPTS_W), (self.includes, full),
                       (self.verbosity, rest - full)]
        elif w >= HOOKS_W + SCRIPTS_W + INCLUDES_MIN_W:
            columns = [(self.scripts, SCRIPTS_W), (self.includes, INCLUDES_MIN_W),
                       (self.verbosity, w - SCRIPTS_W - INCLUDES_MIN_W)] if last else \
                      [(self.hooks, HOOKS_W), (self.scripts, SCRIPTS_W), (self.includes, rest)]
        else:
            return [(self.focus, 0, w - 1)]
        x, shown = 0, []
        for panel, width in columns:
            shown.append((panel, x, width - 1))
            x += width
        return shown

    def title(self, panel):
        items = [i for i in panel.items if getattr(i, "event", None) != OTHER or panel is self.scripts]
        return f"{panel.title} {sum(i.on for i in items)}/{len(items)}"

    def unseen(self, panel, body_h):
        """How many of the selected item's relatives are scrolled out of view, and which way."""
        spots = [i for i, row in enumerate(panel.rows) if self.related(row)]
        above = sum(i < panel.scroll for i in spots)
        below = sum(i >= panel.scroll + body_h for i in spots)
        return (f" ↑{above}" if above else "") + (f" ↓{below}" if below else "")

    def scroll_panel(self, panel, body_h):
        panel.scroll = scroll_to(panel.cursor, panel.scroll, body_h)
        if panel.scroll == panel.cursor and panel.cursor and isinstance(panel.rows[panel.cursor - 1], str):
            panel.scroll -= body_h > 1      # keep the heading above the cursor in view

    def point(self, panel, row):
        self.focus = panel
        return panel.point(panel.scroll + row)

    def draw_panel(self, panel, x, width, body_h):
        area(self.top, x, body_h, width, lambda row, col: self.point(panel, row),
             lambda steps: self.roll(steps, panel))
        if not panel.items:
            put(self.scr, self.top, x + 1, "none", curses.color_pair(CP_DIM), width - 1)
            return
        for i, row in enumerate(panel.rows[panel.scroll:panel.scroll + body_h], panel.scroll):
            y = self.top + i - panel.scroll
            if isinstance(row, str):
                put(self.scr, y, x, f"── {row} ".ljust(width, "─"),
                    curses.color_pair(CP_TITLE) | curses.A_BOLD, width)
                continue
            broken = bool(row.shut) if isinstance(row, Word) else \
                row.missing if isinstance(row, Include) else row.mode is None
            mark = "●" if row.on else "○"
            text = clip(f" {'✗' if broken and not isinstance(row, Word) else mark} {self.name(row)}", width)
            if i == panel.cursor:
                attr = curses.color_pair(CP_SELECTED if panel is self.focus else CP_TITLE) | curses.A_BOLD
                if panel is not self.focus:
                    attr |= curses.A_REVERSE
                text = text.ljust(width)
            else:
                attr = curses.color_pair(CP_WARN if broken and (row.on or isinstance(row, Program)) else
                                         CP_WARN if isinstance(row, Include) and row.on and self.beats.get(row.target)
                                         else CP_ACTIVE if row.on else CP_DIM)
            put(self.scr, y, x, text, attr, width)
            if self.related(row):
                put(self.scr, y, x, "▌", curses.color_pair(CP_TITLE) | curses.A_BOLD, width)

    def name(self, row):
        if isinstance(row, Word):
            return f"{row.name:<9} {row.sample}"
        if isinstance(row, Include):
            beats = self.beats.get(row.target) if row.on else 0
            return rc_path(row.target) + (f"  ! over {beats} of yours" if beats else "") + ("  + new default" if any(n.target == row.target for n in self.new) else "")
        name = row.name
        if row.event != OTHER and name[len(row.event):len(row.event) + 1] in ("_", "-", "."):
            name = name[len(row.event) + 1:]        # the heading says the event
        return name + (" →" if row.path.is_symlink() else "")

    # ── actions ────────────────────────────────────────────────

    def do(self, what, action, *args):
        """Run a change, keep its undo, reread. False if it failed, with the reason shown."""
        try:
            self.undo.append((what, action(*args)))
        except (OSError, Changed) as e:
            self.message = str(e)
            return False
        finally:
            self.reload()
        return True

    def toggle(self, item=None):
        item = item or self.focus.item
        if item is None:
            return
        if isinstance(item, Word):
            self.toggle_word(item)
            return
        state = "off" if item.on else "on"
        if isinstance(item, Include):
            name = rc_path(item.target)
            if item.missing and not item.on:
                self.message = f"{name} doesn't exist: every task command would fail with it included"
            elif self.do(name, switch_include, item):
                self.message = f"{name} {state}"
            return
        if item.mode is None:
            self.message = f"{item.name} is a link to nothing"
            return
        around = [k for _, k in self.wrappers.get(item.name, []) if k != "command"]
        if item.on and item.path.parent == self.scripts_dir and around and \
                ask_key(self.scr, f"  tw runs {item.name} around every command; tw before 2.23.1 fails "
                                  "without it. Switch it off?   y yes · any other key no") != ord("y"):
            return
        same = [p.name for p in self.hooks.items + self.scripts.items
                if p.file == item.file and p.path != item.path]
        if self.do(item.name, switch, [item], not item.on):
            self.message = f"{item.name} {state}" + \
                (f", and {', '.join(same)}: they are the same file" if same else "")

    def toggle_word(self, word):
        if word.opened_by:                  # taking it out of the setting would change nothing
            self.message = f"{word.name} {word.note}: switch those off first"
            return
        if self.set_verbose(self.verbose.words ^ {word.name}, f"{word.name} {'off' if word.named else 'on'}"):
            now = next(row for row in self.verbosity.rows if row.name == word.name)
            if now.note:
                self.message += f", but it {now.note}"

    def set_verbose(self, words, what):
        """Write the verbose setting. False if it is that already, or the file has changed since it was read."""
        if words == self.verbose.words:
            self.message = f"verbosity is that already: {self.verbose.where}"
            return False
        local = (self.base / "local.rc").resolve()
        includes = [i for path, items in load_includes(self.taskrc, 0) for i in items]

        def write():
            changes = self.verbose.change(words, self.taskrc, next((i for i in includes if i.on and
                                                                    i.target.resolve() == local), None))
            if changes is None:
                raise Changed(f"{rc_path(self.verbose.path)} has changed: r rereads it")
            return rewrite(changes)

        if not self.do(what, write):
            return False
        self.message = f"{what}: {self.verbose.where}"
        return True

    def switch_all(self, on):
        """All of Taskwarrior's hooks; never the libraries beside them, nor the scripts (tw is one)."""
        hooks = [p for p in self.hooks.items if p.event != OTHER and p.mode is not None and p.on != on]
        state = "on" if on else "off"
        if not hooks:
            self.message = f"every hook is {state} already"
        elif ask_key(self.scr, f"  switch {len(hooks)} hooks {state}?   y yes · any other key no") == ord("y"):
            if self.do(f"all {state}", switch, hooks, on):
                self.message = f"{len(hooks)} hooks {state}: u puts them back as they were"

    def move_includes(self):
        items = plan_migration(self.taskrc, self.included)
        source, dest = rc_path(self.taskrc), rc_path(self.included)
        if not items:
            self.message = f"{source} has no includes to move"
            return
        key = popup(self.scr, f"Move {len(items)} includes to {dest}?",
                    [*(rc_path(i.target) for i in items), "",
                     f"Their lines in {source} are commented out.", "",
                     "y yes · any other key no"])
        self.scr.clear()
        if key == ord("y") and self.do("the move", migrate, self.taskrc, self.included, items):
            self.message = f"{len(items)} includes moved to {dest}"

    def undo_last(self):
        if not self.undo:
            self.message = "nothing to undo"
            return
        what, undo = self.undo.pop()
        try:
            undo()
            self.message = f"undone: {what}"
        except (OSError, Changed) as e:
            self.message = str(e)
        self.reload()

    def open_page(self):
        item = self.focus.item
        if isinstance(item, Word):
            self.message = "that is a setting, of no app: Space switches it"
        elif item:
            self.page = AppPage(self, self.path(item))

    def open_at(self, what):
        """From the Summary: overrides, new (defaults), a list by its name, or the path of a hook."""
        if self.page:
            self.page.close()
        self.page = self.listing = None
        if what == "overrides":
            self.listing = OverridesPage(self)
        elif what == "new":
            self.open_new()
        elif what in ("hooks", "includes", "verbosity"):
            self.focus = getattr(self, what)
        else:
            self.focus = self.hooks
            self.hooks.cursor = next((i for i, r in enumerate(self.hooks.rows) if getattr(r, "path", None) == what),
                                     self.hooks.cursor)

    def open_new(self):
        """The page of the next app with a new default waiting, on that file."""
        if not self.new:
            self.message = "no new defaults waiting"
            return
        targets = [n.target for n in self.new]
        target = next((t for t in targets if self.last_new and t > self.last_new), targets[0])
        self.last_new = target
        self.page = AppPage(self, target)
        self.page.select(tw_app.new_path(target))

    def edited(self, path, before, after):
        """After an rc file was edited from the overrides page: its undo, and whether task still reads it."""
        self.undo.append((f"edit of {path.name}", put_back(path, before, after)))
        self.reload()
        problem = tw_app.config_error()
        self.message = f"Taskwarrior can't read its config now: {problem}   u undoes the edit" if problem \
            else f"{path.name} saved"

    def handle(self, key):
        self.message = ""
        if self.listing:
            going = self.listing.handle(key)
            if going is None:
                self.listing = None
            return going is not False
        if self.page:
            going = self.page.handle(key)
            if going is None:
                self.page.close()
                self.page = None
            return going is not False
        page = max(1, self.scr.getmaxyx()[0] - self.top - 2)
        steps = {curses.KEY_UP: -1, ord("k"): -1, curses.KEY_DOWN: 1, ord("j"): 1,
                 curses.KEY_PPAGE: -page, curses.KEY_NPAGE: page,
                 curses.KEY_HOME: -10**6, ord("g"): -10**6, curses.KEY_END: 10**6, ord("G"): 10**6}
        if key in (ord("q"), ord("Q"), 27):
            return False
        elif key in steps:
            self.focus.move(steps[key])
        elif key in (ord("\t"), curses.KEY_RIGHT, curses.KEY_BTAB, curses.KEY_LEFT):
            step = 1 if key in (ord("\t"), curses.KEY_RIGHT) else -1
            self.focus = self.panels[(self.panels.index(self.focus) + step) % len(self.panels)]
        elif key == ord(" "):
            self.toggle()
        elif key in (10, 13):
            self.open_page()
        elif key == ord("n"):
            self.open_new()
        elif key == ord("o"):
            item = self.includes.item if self.focus is self.includes else None
            self.listing = OverridesPage(self, item and item.target)
        elif key == ord("v"):
            self.focus = self.verbosity
        elif key in map(ord, "dse") and self.focus is self.verbosity:
            words, what = {ord("d"): (set(), "saying nothing extra"), ord("s"): (STANDARD, "Taskwarrior's standard"),
                           ord("e"): (set(ORDER), "saying everything")}[key]
            self.set_verbose(set(words), what)
        elif key in (ord("d"), ord("e")) and self.focus is self.hooks:
            self.switch_all(key == ord("e"))
        elif key == ord("m") and self.focus is self.includes:
            self.move_includes()
        elif key == ord("u"):
            self.undo_last()
        elif key == ord("r"):
            self.reload()
            self.message = "reread"
        return True


def start(argv):
    parser = argparse.ArgumentParser(prog="tw-tweak hooks",
                                     description="Switch hooks, scripts, rc includes and what task says on and off, "
                                                 "and see each app's info, readme and config.")
    parser.add_argument("--dir", metavar="PATH", help="another hooks folder")
    parser.add_argument("--dev", action="store_true", help="use ~/.taskrc-dev and ~/.task-dev")
    args = parser.parse_args(argv)
    if args.dev:
        os.environ.setdefault("TASKRC", str(Path.home() / ".taskrc-dev"))
    hooks_dir = Path(args.dir).expanduser() if args.dir else get_hooks_dir(args.dev)
    if not hooks_dir.is_dir():
        raise Unavailable(f"no hooks folder: {hooks_dir}")
    base = task_dir(args.dev)
    return lambda scr: HooksScreen(scr, hooks_dir, base / "scripts", get_taskrc(),
                                   base / "config" / "included.rc")

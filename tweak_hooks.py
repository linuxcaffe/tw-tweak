"""The Hooks tab: which hooks and scripts are executable, and which rc files are included.

Hooks and scripts are switched with their executable bit, includes by commenting the line
out. Every change is made at once, and u takes it back.
"""

import argparse
import curses
import os
import re
import stat
import subprocess
from pathlib import Path

from tw_tui import (
    CP_ACTIVE, CP_BASE, CP_DIM, CP_HDR_DIM, CP_HDR_WARN, CP_HEADER, CP_SELECTED, CP_TITLE,
    CP_WARN, Tab, Unavailable, ask_key, draw_frame, draw_header, draw_status, get_taskrc,
    init_colors, popup, put, rc_path, scroll_to, task_lines, ui_mode)

# In the order Taskwarrior runs them
HOOK_EVENTS = ("on-launch", "on-add", "on-modify", "on-exit")
OTHER = "not a hook"            # Taskwarrior never runs it: a library, notes…
SKIP_EXTS = {".pyc", ".pyo", ".md", ".txt", ".rst"}
EXEC = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH

HOOKS_W, SCRIPTS_W, INCLUDES_MIN_W = 38, 34, 26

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


def read_manifest(base):
    """Resolved path → 'app version', for the files tw installed."""
    apps = {}
    try:
        lines = (base / "config" / ".tw_manifest").read_text().splitlines()
    except OSError:
        return apps
    for line in lines:
        app, version, path = (line.split("|") + ["", ""])[:3]
        if path:
            apps[str(Path(path).expanduser())] = f"{app} {version}"
    return apps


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


def plan_migration(taskrc, included):
    """The includes to move from .taskrc to included.rc. Not local.rc: it is this station's
    own, and has to stay last so that it wins."""
    local = included.parent.parent / "local.rc"
    return [item for path, items in load_includes(taskrc, 0) for item in items
            if item.on and item.target.resolve() not in (included.resolve(), local.resolve())]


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

    def move(self, step):
        """Move over step items, past headings; False if there is none that way."""
        spots = [i for i, r in enumerate(self.rows) if not isinstance(r, str)]
        ahead = [i for i in spots if i > self.cursor] if step > 0 else [i for i in reversed(spots) if i < self.cursor]
        if not ahead:
            return False
        self.cursor = ahead[min(abs(step), len(ahead)) - 1]
        return True


class HooksScreen(Tab):
    def __init__(self, scr, hooks_dir, scripts_dir, taskrc, included):
        self.scr = scr
        self.hooks_dir, self.scripts_dir = hooks_dir, scripts_dir
        self.taskrc, self.included = taskrc, included
        self.hooks, self.scripts, self.includes = Panel("Hooks"), Panel("Scripts"), Panel("Includes")
        self.panels = [self.hooks, self.scripts, self.includes]
        self.focus = self.hooks
        self.undo = []                      # [(what was done, function)]
        self.reload()

    def reload(self):
        self.apps = read_manifest(self.included.parent.parent)
        self.wrappers = read_wrappers(self.included.parent.parent)
        self.hooks_off = hooks_are_off()
        programs = load_programs(self.hooks_dir)
        rows = []
        for event in (*HOOK_EVENTS, OTHER):
            group = [p for p in programs if p.event == event]
            rows += [event, *group] if group else []
        self.hooks.set(rows)
        self.scripts.set(load_programs(self.scripts_dir))
        self.includes.set([row for path, items in load_includes(self.taskrc)
                           for row in (rc_path(path), *items)])

    # ── drawing ────────────────────────────────────────────────

    def enter(self):
        init_colors(ui_mode())
        self.scr.bkgd(" ", curses.color_pair(CP_BASE))
        self.reload()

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
            app = self.apps.get(str(item.path))
            if app:
                segs.append((f"  {app}", D))
            if self.focus is self.scripts:
                segs += [(f"  tw {keyword}" if kind == "command" else f"  tw runs it around every command ({kind})", D)
                         for keyword, kind in self.wrappers.get(item.name, [])]
        elif item:
            segs += [(rc_path(item.target), H | curses.A_BOLD),
                     (f"  line {item.line_no + 1} of {rc_path(item.source)}", D)]
            if item.missing:
                segs.append(("  no such file", WN))
        return segs

    def draw(self):
        scr = self.scr
        h, w = scr.getmaxyx()
        scr.erase()
        draw_header(scr, [*self.tabs, self.header()])
        self.top = len(self.tabs) + 2
        if w >= HOOKS_W + SCRIPTS_W + INCLUDES_MIN_W:
            x2 = HOOKS_W + SCRIPTS_W
            shown = [(self.hooks, 0, HOOKS_W - 1), (self.scripts, HOOKS_W, SCRIPTS_W - 1),
                     (self.includes, x2, w - x2 - 1)]
        else:                               # no room side by side: the focused one alone
            shown = [(self.focus, 0, w - 1)]
        draw_frame(scr, self.top - 1, [(x, self.title(p), p is self.focus) for p, x, _ in shown])
        for panel, x, width in shown:
            self.draw_panel(panel, x, width, max(1, h - self.top - 1))
        if self.message:
            bar = "  " + self.message
        else:
            bar = "  Space on/off" + \
                  ("  d all off  e all on" if self.focus is self.hooks else "") + \
                  ("  m move .taskrc's to included.rc" if self.focus is self.includes else "") + \
                  (f"  u undo {self.undo[-1][0]}" if self.undo else "") + "  Tab panel  r reread  q quit"
        draw_status(scr, bar)
        scr.refresh()

    def title(self, panel):
        items = [i for i in panel.items if getattr(i, "event", None) != OTHER or panel is self.scripts]
        return f"{panel.title} {sum(i.on for i in items)}/{len(items)}"

    def draw_panel(self, panel, x, width, body_h):
        if not panel.items:
            put(self.scr, self.top, x + 1, "none", curses.color_pair(CP_DIM), width - 1)
            return
        panel.scroll = scroll_to(panel.cursor, panel.scroll, body_h)
        if panel.scroll == panel.cursor and panel.cursor and isinstance(panel.rows[panel.cursor - 1], str):
            panel.scroll -= body_h > 1      # keep the heading above the cursor in view
        for i, row in enumerate(panel.rows[panel.scroll:panel.scroll + body_h], panel.scroll):
            y = self.top + i - panel.scroll
            if isinstance(row, str):
                put(self.scr, y, x, f"── {row} ".ljust(width, "─"),
                    curses.color_pair(CP_TITLE) | curses.A_BOLD, width)
                continue
            broken = row.missing if isinstance(row, Include) else row.mode is None
            text = f" {'✗' if broken else '●' if row.on else '○'} {self.name(row)}"
            if i == panel.cursor:
                attr = curses.color_pair(CP_SELECTED if panel is self.focus else CP_TITLE) | curses.A_BOLD
                if panel is not self.focus:
                    attr |= curses.A_REVERSE
                text = text.ljust(width)
            else:
                attr = curses.color_pair(CP_WARN if broken and (row.on or isinstance(row, Program)) else
                                         CP_ACTIVE if row.on else CP_DIM)
            put(self.scr, y, x, text, attr, width)

    def name(self, row):
        if isinstance(row, Include):
            return rc_path(row.target)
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

    def toggle(self):
        item = self.focus.item
        if item is None:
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
        if item.on and self.focus is self.scripts and around and \
                ask_key(self.scr, f"  tw runs {item.name} around every command; tw before 2.23.1 fails "
                                  "without it. Switch it off?   y yes · any other key no") != ord("y"):
            return
        same = [p.name for p in self.hooks.items + self.scripts.items
                if p.file == item.file and p.path != item.path]
        if self.do(item.name, switch, [item], not item.on):
            self.message = f"{item.name} {state}" + \
                (f", and {', '.join(same)}: they are the same file" if same else "")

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

    def handle(self, key):
        self.message = ""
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
            self.focus = self.panels[(self.panels.index(self.focus) + step) % 3]
        elif key in (ord(" "), 10, 13):
            self.toggle()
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
                                     description="Switch hooks, scripts and rc includes on and off.")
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

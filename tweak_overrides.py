"""Which rc file has the last word: the Hooks tab's overrides page (o).

Taskwarrior reads the files in order and the last value counts, so an app's file read after yours undoes what
you set, without a word. This finds each setting that two files give different values, and says who wins.
"""

import curses
import os
import re

import tw_app
from tw_tui import (
    CP_ACTIVE, CP_DIM, CP_HDR_DIM, CP_HDR_WARN, CP_HEADER, CP_SELECTED, CP_TITLE, CP_WARN, clip,
    draw_frame, draw_header, draw_status, pad, put, rc_path, run_editor, scroll_to)

# Yours, though tw's manifest may list one under an app (tw-tweak installs urgency.rc). tw 2.28.0 has the
# same list and the same line, and puts a new app's include above them.
YOUR_RCS = ("urgency.rc", "reports.rc", "indicators.rc", "local.rc")
_YOURS_RE = re.compile(r"^#\s*yours\b", re.I)


def below_yours(source, line_no):
    """Whether an include comes after a line starting `# Yours`: read last because you said so."""
    try:
        return any(map(_YOURS_RE.match, source.read_text().splitlines()[:line_no]))
    except (OSError, UnicodeDecodeError):
        return False


class Line:
    """One place that sets something. whose: the app the file belongs to, "theme", or "" for you."""

    def __init__(self, path, line_no, value, whose):
        self.path, self.line_no, self.value, self.whose = path, line_no, value, whose

    @property
    def where(self):
        return f"{rc_path(self.path)}:{self.line_no + 1}"


class Override:
    def __init__(self, name, lines):
        self.name, self.lines, self.wins = name, lines, lines[-1]
        self.loses = [l for l in lines if l.value != self.wins.value and l.path != self.wins.path][::-1]
        self.wrong = bool(self.wins.whose) and any(not l.whose for l in self.loses)


def from_difference(o, width):
    """{Line: its value}, starting where o's values part if one is too long to show whole."""
    values = [l.value for l in (o.wins, *o.loses)]
    if max(map(len, values)) <= width:
        return {l: l.value for l in (o.wins, *o.loses)}
    same = os.path.commonprefix(values)
    cut = same.rfind(",", 0, max(0, len(same) - 1)) + 1     # one item before, to see where it is
    return {l: ("…" if cut else "") + l.value[cut:] for l in (o.wins, *o.loses)}


def find_overrides(lines, apps, yours=()):
    """[Override], an app's over yours first. lines: rc_lines(); apps: tw_app.app_files(); yours: files that
    count as yours, whichever app they belong to."""
    whose, found = {}, {}
    for path, i, text in lines:
        name, eq, value = text[i].partition("#")[0].partition("=")
        if not eq or not name.strip():
            continue
        if path not in whose:
            mine = path in yours or path.name in YOUR_RCS
            whose[path] = "" if mine else "theme" if path.suffix == ".theme" else tw_app.find_app(path, apps) or ""
        found.setdefault(name.strip(), []).append(Line(path, i, value.strip(), whose[path]))
    result = [Override(name, at) for name, at in found.items() if len(at) > 1]
    return sorted((o for o in result if o.loses), key=lambda o: not o.wrong)


class OverridesPage:
    """The list, on the Hooks tab's screen. handle() returns None to go back, False to quit."""

    def __init__(self, host, path=None):
        self.host, self.scr = host, host.scr
        self.cursor = self.scroll = 0
        self.rows = []                          # headings, and (Override, Line)
        self.spots = []                         # the row of each Override
        self.reload()
        near = [i for i, o in enumerate(self.found) if path in [l.path for l in o.lines]]
        self.cursor = near[0] if near else 0

    def reload(self):
        self.found = self.host.overrides
        self.cursor = min(self.cursor, max(0, len(self.found) - 1))
        wrong = sum(o.wrong for o in self.found)
        self.rows, self.spots = [], []
        for i, o in enumerate(self.found):
            if i == 0 and wrong:
                self.rows.append(f"An app's file wins over yours: {wrong}")
            elif i == wrong:
                self.rows.append(f"As it should be: {len(self.found) - wrong}")
            self.spots.append(len(self.rows))
            self.rows += [(o, line) for line in (o.wins, *o.loses)]

    @property
    def item(self):
        return self.found[self.cursor] if self.found else None

    def header(self):
        H, D, W = (curses.color_pair(c) for c in (CP_HEADER, CP_HDR_DIM, CP_HDR_WARN))
        o = self.item
        if not o:
            return [(" No setting has two values: no file overrides another", H)]
        segs = [(f" {o.name}", H | curses.A_BOLD)]
        if o.wrong:
            return segs + [("  to win, yours has to be read later: in ~/.task/local.rc, or in a file included below "
                            "# Yours in included.rc", W)]
        return segs + [(f"  {o.wins.whose or 'yours'} wins: it is read last", D)]

    def draw(self, top, tabs):
        scr = self.scr
        h, w = scr.getmaxyx()
        draw_header(scr, [*tabs, self.header()])
        draw_frame(scr, top - 1, [(0, f"Overrides {len(self.found)}", True)])
        height = max(1, h - top - 1)
        if self.spots:
            at = self.spots[self.cursor]
            self.scroll = scroll_to(at + len(self.item.loses), self.scroll, height)
            above = at - 1 if at and isinstance(self.rows[at - 1], str) and height > 2 else at
            self.scroll = min(self.scroll, above)
        name_w = min(max((len(o.name) for o in self.found), default=0), max(12, w // 3)) + 2
        value_w = max(8, (w - name_w - 4) // 2)
        for y, row in enumerate(self.rows[self.scroll:self.scroll + height], top):
            if isinstance(row, str):
                put(scr, y, 0, f"── {row} ".ljust(w - 1, "─"), curses.color_pair(CP_TITLE) | curses.A_BOLD, w - 1)
                continue
            o, line = row
            first = line is o.wins
            whose = line.whose or "yours"
            value = from_difference(o, value_w - 2)[line]
            text = (" " + pad(clip(o.name if first else "", name_w - 1), name_w) + ("● " if first else "○ ") +
                    pad(clip(value or "(empty)", value_w - 2), value_w) + f"{line.where}  {whose}")
            color = CP_DIM if not first else CP_WARN if o.wrong else CP_ACTIVE
            attr = curses.color_pair(color)
            if o is self.item:
                attr = curses.color_pair(CP_SELECTED) | (curses.A_BOLD if first else 0)
                text = pad(clip(text, w - 1), w - 1)
            put(scr, y, 0, text, attr, w - 1)
        draw_status(scr, "  " + (self.host.message or
                                 "● counts  ○ doesn't   e edit yours   E edit the one that counts   "
                                 "r reread  Esc back  q quit"))
        scr.refresh()

    def edit(self, line):
        path = line.path
        before = path.read_bytes()
        name, error = run_editor(self.scr, path, line.line_no + 1)
        after = path.read_bytes()
        if error or before == after:
            self.host.message = error or f"{path.name} unchanged"
            return
        self.host.edited(path, before, after)

    def handle(self, key):
        page = max(1, (self.scr.getmaxyx()[0] - 4) // 2)
        steps = {curses.KEY_UP: -1, ord("k"): -1, curses.KEY_DOWN: 1, ord("j"): 1, curses.KEY_PPAGE: -page,
                 curses.KEY_NPAGE: page, curses.KEY_HOME: -10**6, ord("g"): -10**6, curses.KEY_END: 10**6,
                 ord("G"): 10**6}
        o = self.item
        if key in (27, ord("o"), curses.KEY_LEFT, curses.KEY_BACKSPACE, 127):
            return None
        if key in (ord("q"), ord("Q")):
            return False
        if key in steps:
            self.cursor = max(0, min(len(self.found) - 1, self.cursor + steps[key]))
        elif key in (ord("e"), ord("E"), 10, 13) and o:
            yours = next((l for l in (o.wins, *o.loses) if not l.whose), o.wins)
            try:
                self.edit(o.wins if key == ord("E") else yours)
            except OSError as e:
                self.host.message = str(e)
        elif key == ord("u"):
            self.host.undo_last()
        elif key == ord("r"):
            self.host.reload()
            self.host.message = "reread"
        return True

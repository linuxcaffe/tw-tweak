"""tweak_symbols: the symbols that columns such as user.indicator show, and picking one.

For the Reports tab: Symbols knows the settings (saved, changed, tried), SymbolPage lists a column's
values with their symbols in place of the tab's panels, and pick() is the emoji picker.
"""

import curses
import re
import unicodedata

from tw_tui import (
    CP_BASE, CP_DIM, CP_SELECTED, CP_TITLE, CP_WARN, TAPPED, area, cells, line_edit, pad, put, rc_path, read_char,
    read_key, scroll_to, task_lines)
from tweak_hooks import rc_lines, rewrite

# Taskwarrior's own columns: the setting, and what it is when no file sets it
BUILT_IN = {"start": ("active.indicator", "*"), "tags": ("tag.indicator", "+"),
            "depends": ("dependency.indicator", "D"), "recur": ("recurrence.indicator", "R")}
DEFAULTS = dict(BUILT_IN.values())
HEADER = ("# Symbols that columns such as user.indicator show, written by tw-tweak.\n"
          "# uda.NAME.indicator is for any value, uda.NAME.VALUE.indicator for that one;\n"
          "# tag.TAG.indicator is for one tag, tag.indicator for the others.\n\n")
SAFE = ("rc.gc=off", "rc.recurrence=no")

# ──────────────────────────────────────────────────────────────
# Which symbols there are
# ──────────────────────────────────────────────────────────────

# First in the picker, with words to find them by that Unicode's names don't have
HANDY = {
    "👤": "person user who", "👥": "people group team", "🧑": "person", "👶": "baby kid child", "👪": "family",
    "🤖": "bot ai claude", "🐱": "pet", "🐶": "pet", "🦫": "", "🏠": "home", "🏢": "work office", "🏫": "school",
    "🏥": "doctor health", "🏦": "money", "🛒": "shop buy groceries", "🚗": "car drive travel", "🚲": "bike",
    "🚌": "transit", "📅": "date due plan", "📆": "date", "⏰": "alarm time reminder", "⏳": "wait waiting", "⌛": "late",
    "🕘": "time", "🔁": "recur again", "🔔": "remind alert", "🔥": "urgent hot", "🚨": "urgent alert", "❗": "important",
    "❓": "question", "⭐": "favorite star", "🚩": "flag", "📌": "pin", "🔒": "private blocked", "🔗": "link depends",
    "🚧": "blocked wip", "🛑": "stop blocked", "✅": "done ok", "❌": "no cancel", "🟢": "go", "🟡": "maybe", "🔴": "stop",
    "🔵": "", "🟣": "", "🟠": "", "💰": "pay", "💵": "cash pay", "💳": "pay", "🧾": "bill invoice", "📞": "call phone",
    "📱": "phone", "📧": "email", "💬": "chat talk", "📝": "note write", "📄": "document", "📎": "attach", "📚": "read study",
    "💡": "idea", "🔧": "fix tool", "🔨": "build", "🧹": "clean chore", "💻": "code computer", "🐛": "issue", "🧪": "test",
    "🚀": "launch release", "🎯": "goal", "🏆": "win", "🎁": "present", "🎂": "party", "🎵": "music", "🎬": "film movie",
    "🍴": "food eat", "☕": "break", "🌱": "garden", "🌙": "night", "💤": "someday sleep", "💊": "health medicine",
    "🏃": "exercise run", "❤": "love", "★": "", "☆": "", "●": "", "○": "", "◆": "", "▲": "up high", "▼": "down low",
    "■": "", "✓": "done", "✗": "no", "⚑": "flag", "⚠": "warn", "♪": "music", "→": "", "↻": "again recur", "∞": "forever",
}


def all_symbols():
    """[(symbol, the words to find it by)], the handy ones first. The rest are the emoji that are one
    character two columns wide: joined ones put a report's columns out of line."""
    if not hasattr(all_symbols, "found"):
        rest = [chr(c) for block in (range(0x2300, 0x2C00), range(0x1F300, 0x1FB00)) for c in block
                if unicodedata.category(chr(c)) == "So" and unicodedata.east_asian_width(chr(c)) == "W"]
        order = list(HANDY) + [c for c in rest if c not in HANDY]
        all_symbols.found = [(c, f"{unicodedata.name(c, '')} {HANDY.get(c, '')}".lower().strip()) for c in order]
    return all_symbols.found


def problem(symbol):
    """Why a text can't be a symbol, or ''."""
    if not symbol.strip():
        return "empty"
    if set("#\\") & set(symbol):
        return "Taskwarrior reads # as a comment and \\ as an escape"
    return "" if cells(symbol) <= 4 else "a symbol is 4 columns at most"


def loosely(typed, name):
    """How far a word typed is from a word of the name with the same first letter and the others in
    order (hart, heart: 1), or None. Under three letters anything would match."""
    if len(typed) < 3:
        return None
    far = []
    for word in name.split():
        rest = iter(word)
        if word[0] == typed[0] and all(letter in rest for letter in typed):
            far.append(len(word) - len(typed))
    return min(far, default=None)


def search(query, used=()):
    """[(symbol, name)] for the words typed: each starts a word of the name, or if there's none, is
    loosely one (grn hart), the closest first. What was typed is offered itself too, last, so that a
    letter or a pasted emoji can be used."""
    words = query.lower().split()
    names = dict(all_symbols())
    if not words:
        first = list(dict.fromkeys(used))
        return [(c, names.get(c, "in use")) for c in first] + [e for e in all_symbols() if e[0] not in first]
    found = [e for e in all_symbols() if all(any(n.startswith(w) for n in e[1].split()) for w in words)]
    if not found:
        far = [([loosely(w, e[1]) for w in words], e) for e in all_symbols()]
        found = [e for _, e in sorted(((sum(f), e) for f, e in far if None not in f), key=lambda x: x[0])]
    typed = query.strip()
    if not problem(typed) and typed not in [c for c, _ in found]:
        found.append((typed, "as typed"))
    return found

# ──────────────────────────────────────────────────────────────
# The settings
# ──────────────────────────────────────────────────────────────

def setting_of(line):
    return line.split("#")[0].partition("=")[0].strip()


class Symbols:
    """The .indicator settings: as saved, and what isn't written yet ('' takes one out)."""

    def __init__(self, taskrc, path):
        self.taskrc, self.path = taskrc, path   # path: where new ones go
        self.changes, self.trial, self.undo = {}, {}, []
        self.read()

    def read(self):
        self.saved, self.udas, self.listed, self.where = {}, {}, {}, {}
        for line in task_lines("_show"):
            key, _, value = line.partition("=")
            if key.endswith(".indicator"):
                self.saved[key] = value
            elif key.startswith("uda.") and key.endswith(".type"):
                self.udas[key[4:-5]] = value
            elif key.startswith("uda.") and key.endswith(".values"):
                self.listed[key[4:-7]] = [v for v in value.split(",") if v]
        for path, i, lines in rc_lines(self.taskrc):
            key = setting_of(lines[i])
            if key.endswith(".indicator"):
                self.where[key] = path, i           # the last one read counts

    def key(self, name, value=""):
        """The setting for a column's value, '' being any; None when the column has no symbol."""
        if name == "tags" and value:
            return f"tag.{value}.indicator"
        if name in BUILT_IN:
            return BUILT_IN[name][0]
        if name in self.udas:
            return f"uda.{name}.{value}.indicator" if value else f"uda.{name}.indicator"
        return None

    def get(self, key):
        return self.changes.get(key, self.saved.get(key, "")) or DEFAULTS.get(key, "")

    def values(self, name):
        """The values of a UDA: with a symbol of their own, then what the tasks and the rc files have.
        For tags: those with a symbol, then those of open tasks."""
        if name != "tags" and (name in BUILT_IN or self.udas.get(name) is None):
            return []
        start, end = "tag." if name == "tags" else f"uda.{name}.", ".indicator"
        own = [k[len(start):-len(end)] for k in {**self.saved, **self.changes}
               if k.startswith(start) and len(k) > len(start) + len(end) - 1]
        if name == "tags":
            sets = task_lines(*SAFE, "rc.context=none", "(status:pending or status:waiting)", "_unique", "tags")
            there = sorted({tag for tags in sets for tag in tags.split(",")}, key=str.lower)
        else:
            there = [*self.listed.get(name, []), *sorted(task_lines(*SAFE, "_unique", name))] \
                if self.udas[name] == "string" else []
        return [v for v in dict.fromkeys([*own, *there]) if v and not set("=#") & set(v)]

    def put(self, key, symbol):
        self.undo.append(dict(self.changes))
        if symbol == self.saved.get(key, ""):
            self.changes.pop(key, None)
        else:
            self.changes[key] = symbol

    def overrides(self):
        """For a preview. Task takes a name with a - or a space for filter text, so those wait for w."""
        return [f"rc.{key}={value or DEFAULTS.get(key, '')}" for key, value in {**self.changes, **self.trial}.items()
                if re.fullmatch(r"[A-Za-z0-9_.]+", key)]

    def write(self, include):
        """Each symbol where it is set now, a new one in indicators.rc. include(path) → the changes
        that get a file read. Returns the settings that didn't take effect."""
        wanted, texts = dict(self.changes), {}
        for path, i, lines in rc_lines(self.taskrc):
            key = setting_of(lines[i])
            if key in wanted:
                now = texts.setdefault(path, list(lines))
                if not wanted[key]:
                    now[i] = None
                elif self.where.get(key) == (path, i):
                    now[i] = re.sub(r"=\s*[^#]*?(\s*(#.*)?)$", lambda m: f"={wanted[key]}{m.group(1)}", now[i], count=1)
        new = [f"{key}={value}" for key, value in wanted.items() if value and key not in self.where]
        if new:
            now = texts.get(self.path) or (self.path.read_text().splitlines() if self.path.exists()
                                           else HEADER.splitlines())
            texts[self.path] = now + new
        rewrite({path: "\n".join(line for line in lines if line is not None) + "\n" for path, lines in texts.items()})
        if new:
            rewrite(include(self.path))
        self.changes, self.undo = {}, []
        self.read()
        return [key for key, value in wanted.items()
                if self.saved.get(key, "") != (value or DEFAULTS.get(key, ""))]

# ──────────────────────────────────────────────────────────────
# The page: a column's values
# ──────────────────────────────────────────────────────────────

class SymbolPage:
    def __init__(self, host, name):
        self.host, self.symbols, self.name = host, host.symbols, name
        self.valued = name == "tags" or name not in BUILT_IN    # its values can have symbols
        self.at = self.scroll = 0
        self.picking = None                 # (what was typed, what was found, which one) while picking
        self.extra = []                     # values typed here
        self.old_task = "".join(task_lines("--version")).startswith("2.6")
        self.reload()

    def reload(self):
        values = [v for v in dict.fromkeys([*self.symbols.values(self.name), *self.extra])]
        self.rows = [""] + values
        self.at = min(self.at, len(self.rows) - 1)

    @property
    def key(self):
        return self.symbols.key(self.name, self.rows[self.at])

    @property
    def title(self):
        if self.picking:
            query, found, at = self.picking
            return f"{self.name}{' = ' + self.rows[self.at] if self.rows[self.at] else ''}: " + \
                (f"{found[at][0]}  {found[at][1]}" if found else "nothing by that name")
        return f"Symbols for {self.name}"

    def draw(self, y, rows, width):
        if self.picking:
            return self.draw_grid(y, rows, width)
        s, dim = self.symbols, curses.color_pair(CP_DIM)
        self.scroll = scroll_to(self.at, self.scroll, rows)
        area(y, 0, rows, width, lambda row, col: self.point(self.scroll + row), self.host.roll)
        name_w = min(30, max(map(cells, self.rows)) + 4) if len(self.rows) > 1 else 16
        name_w = max(name_w, 16)
        for i, value in enumerate(self.rows[self.scroll:self.scroll + rows], self.scroll):
            key = s.key(self.name, value)
            symbol, at = s.get(key), s.where.get(key)
            note = "✱ not written yet" if key in s.changes else f"{rc_path(at[0])}:{at[1] + 1}" if at else \
                "Taskwarrior's own" if key in DEFAULTS else "" if symbol else \
                "none: shows as a letter" if not value else "none of its own"
            if value and self.old_task and symbol:
                note += f"  (Taskwarrior 2.6 shows only the one for any {'tag' if self.name == 'tags' else 'value'})"
            label = value or ("any other tag" if self.name == "tags" else "any value" if self.valued else "its symbol")
            attr = curses.color_pair(CP_SELECTED) | curses.A_BOLD if i == self.at else curses.color_pair(CP_BASE)
            put(self.host.scr, y + i - self.scroll, 0, pad(f" {label}", name_w) + pad(symbol, 6), attr)
            put(self.host.scr, y + i - self.scroll, name_w + 8, note,
                curses.color_pair(CP_WARN) if key in s.changes else dim, width - name_w - 8)

    def draw_grid(self, y, rows, width):
        _, found, at = self.picking
        self.across = max(1, width // 4)
        self.grid_scroll = scroll_to(at // self.across, self.grid_scroll, max(1, rows))
        first = self.grid_scroll * self.across
        area(y, 0, rows, width, lambda row, col: self.touch(first + row * self.across + col // 4),
             lambda steps: self.touch(min(len(found) - 1, max(0, at + steps * self.across))))
        for i, (symbol, _) in enumerate(found[first:first + rows * self.across], first):
            row, col = divmod(i - first, self.across)
            attr = curses.color_pair(CP_SELECTED if i == at else CP_BASE) | (curses.A_BOLD if i == at else 0)
            put(self.host.scr, y + row, col * 4, pad(" " + symbol, 4), attr)

    def point(self, i):
        """Put the cursor on row i; False if there is none."""
        if i < len(self.rows):
            self.at = i
            return True
        return False

    def touch(self, i):
        """A tap on symbol i of the grid, for pick()."""
        self.touched = i if i < len(self.picking[1]) else None
        return self.touched is not None

    def keys(self):
        if self.picking:
            return f"type a name, or the symbol itself: {self.picking[0]}▏   arrows move  Enter use it  Esc back"
        return "Enter pick a symbol  x none" + (f"  a another {'tag' if self.name == 'tags' else 'value'}" if self.valued else "") + \
            "  u undo  w write  Esc back"

    # ── picking ──

    def pick(self):
        """The symbol chosen, or None. The preview shows the one under the cursor once the keys pause."""
        host, key = self.host, self.key
        used = [v for v in (self.symbols.get(key), *self.symbols.saved.values()) if v]
        query, at, self.grid_scroll, self.across = "", 0, 0, 1
        found = search(query, used)
        try:
            while True:
                self.picking = query, found, at
                host.draw()
                self.touched = None
                k = read_key(host.scr, 350)
                step = {curses.KEY_LEFT: -1, curses.KEY_RIGHT: 1, curses.KEY_UP: -self.across,
                        curses.KEY_DOWN: self.across, curses.KEY_PPAGE: -4 * self.across,
                        curses.KEY_NPAGE: 4 * self.across}.get(k)
                if k == -1:
                    self.symbols.trial = {key: found[at][0]} if found else {}
                    if host.idle_due():
                        host.idle()
                elif k == TAPPED:
                    at = at if self.touched is None else self.touched
                elif k == 27:
                    return None
                elif k in (10, 13, curses.KEY_ENTER):
                    if found:
                        return found[at][0]
                elif step:
                    at = max(0, min(at + step, len(found) - 1))
                else:
                    if k in (curses.KEY_BACKSPACE, 127, 8):
                        query = query[:-1]
                    elif k == 21:                       # Ctrl-U
                        query = ""
                    else:
                        query += read_char(host.scr, k)
                    found, at = search(query, used), 0
        finally:
            self.picking, self.symbols.trial = None, {}

    # ── keys ──

    def handle(self, key):
        """False to go back to the report."""
        host, s = self.host, self.symbols
        steps = {curses.KEY_UP: -1, ord("k"): -1, curses.KEY_DOWN: 1, ord("j"): 1,
                 curses.KEY_PPAGE: -10, curses.KEY_NPAGE: 10}
        if key in (27, ord("i"), curses.KEY_BACKSPACE, 127, 8):
            return False
        if key in steps:
            self.at = max(0, min(self.at + steps[key], len(self.rows) - 1))
        elif key in (10, 13, curses.KEY_ENTER, ord("=")):
            symbol = self.pick()
            if symbol:
                s.put(self.key, symbol)
                host.message = self.after(symbol)
        elif key in (ord("x"), curses.KEY_DC):
            if self.key in s.changes or self.key in s.where:
                s.put(self.key, "")
            else:
                host.message = "no symbol set here"
        elif key == ord("a") and self.valued:
            self.add_value()
        elif key == ord("u"):
            if s.undo:
                s.changes = s.undo.pop()
            else:
                host.message = "nothing to undo here"
        return True

    def add_value(self):
        tags = self.name == "tags"
        text = line_edit(self.host.scr, self.host.scr.getmaxyx()[0] - 1,
                         f" symbol for which {'tag' if tags else self.name}: ")
        text = (text or "").strip()
        if tags:
            text = text.lstrip("+")
            if " " in text:
                self.host.message = "one tag at a time"
                return
        if not text:
            return
        if set("=#") & set(text):
            self.host.message = "Taskwarrior can't have = or # in a setting's name"
            return
        if text not in self.rows:
            self.extra.append(text)
            self.reload()
        self.at = self.rows.index(text)

    def after(self, symbol):
        """What to know about a symbol just chosen."""
        host = self.host
        if cells(symbol) > 2 or set("\ufe0f\u200d") & set(symbol):
            return f"{symbol} is wide or joined: columns after it may not line up"
        if not re.fullmatch(r"[A-Za-z0-9_.]+", self.key):
            return "the preview shows this one only once it's written: w"
        shown = [c for c in host.report.columns if c.split(".")[0] == self.name]
        fmt = "active" if self.name == "start" else "indicator"
        if f"{self.name}.{fmt}" not in shown:
            return f"this report shows it with the format {self.name}.{fmt}: Esc, then ←→"
        return ""

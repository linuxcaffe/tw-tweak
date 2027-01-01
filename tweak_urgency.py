"""The Urgency tab: see and adjust Taskwarrior's urgency coefficients.

Pick a subset (factors, projects, tags, virtual tags, keywords, or a UDA such as
priority), then set a coefficient on any of its values. Values shown are the ones
Taskwarrior uses (`task _show`), whichever file sets them. Changes go to
~/.task/config/urgency.rc, and only when saved with w.
"""

import argparse
import curses
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tw_tui import (
    CP_ACTIVE, CP_BASE, CP_DIM, CP_HDR_DIM, CP_HDR_WARN, CP_HEADER, CP_SELECTED, CP_TITLE, TASK_DIR, Tab,
    _clean_pty, _run_in_pty, addstr_ansi, area, ask_key, draw_frame, draw_header, draw_status, init_colors,
    line_edit, put, reset_ansi_pairs, scroll_to, task_lines, ui_mode)

RC_PATH = TASK_DIR / "config" / "urgency.rc"

# ──────────────────────────────────────────────────────────────
# Coefficients
# ──────────────────────────────────────────────────────────────

SUFFIX = ".coefficient"
PROJECT = "urgency.user.project."

# Taskwarrior 2.6.2's own defaults (src/Context.cpp). Anything else defaults to 0.
DEFAULTS = {
    "urgency.user.tag.next.coefficient": 15.0,
    "urgency.due.coefficient": 12.0,
    "urgency.blocking.coefficient": 8.0,
    "urgency.uda.priority.H.coefficient": 6.0,
    "urgency.uda.priority.M.coefficient": 3.9,
    "urgency.uda.priority.L.coefficient": 1.8,
    "urgency.scheduled.coefficient": 5.0,
    "urgency.active.coefficient": 4.0,
    "urgency.age.coefficient": 2.0,
    "urgency.annotations.coefficient": 1.0,
    "urgency.tags.coefficient": 1.0,
    "urgency.project.coefficient": 1.0,
    "urgency.waiting.coefficient": -3.0,
    "urgency.blocked.coefficient": -5.0,
}

# urgency-tweaker 1.0 (this tab's ancestor) wrote names Taskwarrior doesn't read. These two never had
# a working equivalent, so they are commented out rather than translated.
OLD_NO_EQUIVALENT = {"urgency.overdue", "urgency.uda"}
OLD_DEFAULTS = {"urgency.next": 15.0}
NOT_COEFFICIENTS = {"urgency.age.max", "urgency.inherit"}


def default_for(key):
    return DEFAULTS.get(key, 0.0)


def project_key(project):
    return f"{PROJECT}{project}{SUFFIX}"


def short(key):
    """The key without the parts every setting shares."""
    return key[len("urgency."):-len(SUFFIX)]


def fmt(value):
    return f"{round(value, 4):g}"


def is_old_key(key):
    return (key.startswith("urgency.") and not key.endswith(SUFFIX)
            and key not in NOT_COEFFICIENTS)


def translate_old_key(key):
    """The working name for a key written by urgency-tweaker 1.0, or None if there is none."""
    if key in OLD_NO_EQUIVALENT:
        return None
    if key == "urgency.next":
        return "urgency.user.tag.next" + SUFFIX
    for old, new in (("urgency.project.", PROJECT),
                     ("urgency.tag.", "urgency.user.tag."),
                     ("urgency.priority.", "urgency.uda.priority.")):
        if key.startswith(old):
            return new + key[len(old):] + SUFFIX
    if key.startswith("urgency.uda.") or key + SUFFIX in DEFAULTS:
        return key + SUFFIX
    return None


def old_default(key):
    """What the old tool showed for an untouched key (it wrote those out too)."""
    if key.startswith(("urgency.project.", "urgency.tag.", "urgency.uda.")):
        return 1.0
    new = translate_old_key(key)
    return default_for(new) if new else None

# ──────────────────────────────────────────────────────────────
# urgency.rc
# ──────────────────────────────────────────────────────────────

_LINE_RE = re.compile(r"^\s*(urgency\.[^=#]*?)\s*=\s*([^#]*?)\s*(#.*)?$")
_OUR_COMMENT_RE = re.compile(r"^#\s*(default|base)=")


def parse_line(line):
    """(key, value, comment) for a numeric urgency setting, else None."""
    m = _LINE_RE.match(line)
    if not m:
        return None
    try:
        return m.group(1), float(m.group(2)), m.group(3) or ""
    except ValueError:
        return None


def read_rc():
    """(saved, converted): working settings, and old-style ones under their working names."""
    saved, old = {}, {}
    if RC_PATH.exists():
        for line in RC_PATH.read_text().splitlines():
            parsed = parse_line(line)
            if not parsed:
                continue
            key, value, _ = parsed
            if key.endswith(SUFFIX):
                saved[key] = value
            elif is_old_key(key):
                old[key] = value
    converted = {}
    for key, value in old.items():
        new = translate_old_key(key)
        if new and new not in saved and value != old_default(key):
            converted[new] = value
    return saved, converted


def setting_line(key, value, comment=""):
    if not comment or _OUR_COMMENT_RE.match(comment):
        default = default_for(key)
        comment = f"# default={fmt(default)}" + (" *" if value != default else "")
    return f"{key}={fmt(value)}".ljust(46) + "  " + comment


def write_rc(changes):
    """Write changes into urgency.rc. Every other line stays, except that old-style
    settings give way to the working ones in changes, or are commented out."""
    lines = RC_PATH.read_text().splitlines() if RC_PATH.exists() else [
        "# Taskwarrior urgency coefficients, written by tw-tweak.",
        "# * differs from Taskwarrior's default",
        "",
    ]
    out, written = [], set()
    for line in lines:
        parsed = parse_line(line)
        if parsed and parsed[0] in changes:
            key, _, comment = parsed
            line = setting_line(key, changes[key], comment)
            written.add(key)
        elif parsed and is_old_key(parsed[0]):
            key, value, _ = parsed
            if translate_old_key(key) is None:
                line = f"# not a Taskwarrior setting: {key}={fmt(value)}"
            else:
                continue
        out.append(line)
    out += [setting_line(k, v) for k, v in changes.items() if k not in written]

    RC_PATH.parent.mkdir(parents=True, exist_ok=True)
    RC_PATH.write_text("\n".join(out) + "\n")

# ──────────────────────────────────────────────────────────────
# Taskwarrior helpers
# ──────────────────────────────────────────────────────────────

def get_tasks():
    """Pending and waiting tasks, whatever the context; numbers stay as written."""
    out = "\n".join(task_lines("rc.gc=off", "rc.context=none", "rc.verbose=nothing",
                               "rc.json.array=on", "status:pending", "or", "status:waiting", "export"))
    return json.loads(out, parse_int=str, parse_float=str) if out else []


def get_udas():
    """UDA name → (type, configured values)."""
    settings = dict(line.partition("=")[::2] for line in task_lines("_show")
                    if line.startswith("uda."))
    udas = {}
    for key, value in settings.items():
        if key.endswith(".type"):
            name = key[len("uda."):-len(".type")]
            udas[name] = (value, [v for v in settings.get(f"uda.{name}.values", "").split(",") if v])
    return udas


def overrides(changes):
    """rc arguments that make task count with changes as if they were saved."""
    return [f"rc.{key}={fmt(value)}" for key, value in changes.items()]


def rank_tasks(changes):
    """UUIDs of the pending tasks, the most urgent first."""
    out = "\n".join(task_lines("rc.gc=off", "rc.context=none", "rc.verbose=nothing",
                               "rc.json.array=on", *overrides(changes), "status:pending", "export"))
    tasks = json.loads(out) if out else []
    return [t["uuid"] for t in sorted(tasks, key=lambda t: (-t["urgency"], t["id"]))]


def task_info(uuid, changes, width):
    """(attributes, urgency calculation): `task info` without its history, in color."""
    cmd = ["task", "rc.hooks=off", "rc.gc=off", "rc.context=none", "rc.verbose=nothing",
           "rc.journal.info=off", "rc.color=on", f"rc.defaultwidth={width}",
           *overrides(changes), uuid, "info"]
    text = _clean_pty(_run_in_pty(cmd, dict(os.environ, TERM="xterm-256color"), width, 100))
    return split_info(text.splitlines())


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_TERM_RE = re.compile(r"\s[-\d.e]+ \*\s+[-\d.e]+ =\s+[-\d.e]+\s*$")


def split_info(lines):
    plain = [_ANSI_RE.sub("", line).strip() for line in lines]
    while plain and not plain[-1]:
        plain.pop()
    lines = lines[:len(plain)]
    first = next((i for i, line in enumerate(plain) if _TERM_RE.search(line)), None)
    if first is None:               # nothing adds to this task's urgency
        return lines, []
    while first and plain[first - 1]:
        first -= 1                  # up over the table's heading
    attributes = lines[:first]
    while attributes and not plain[len(attributes) - 1]:
        attributes.pop()
    return attributes, lines[first:]


def count_virtual(tag):
    out = task_lines("rc.gc=off", "rc.context=none", "rc.verbose=nothing",
                     f"+{tag}", "(", "status:pending", "or", "status:waiting", ")", "count")
    return int(out[-1]) if out and out[-1].isdigit() else 0


def get_effective():
    """Every urgency coefficient as Taskwarrior has it, all rc files read."""
    result = {}
    for line in task_lines("_show"):
        key, _, value = line.partition("=")
        if key.startswith("urgency.") and key.endswith(SUFFIX):
            try:
                result[key] = float(value)
            except ValueError:
                pass
    return result

# ──────────────────────────────────────────────────────────────
# State
# ──────────────────────────────────────────────────────────────

class Coefficients:
    def __init__(self):
        self.reload()
        _, converted = read_rc()
        self.pending = converted            # key → value, not saved yet
        self.converted = len(converted)

    def reload(self):
        self.saved, _ = read_rc()
        self.effective = get_effective()

    def value(self, key):
        for source in (self.pending, self.saved, self.effective):
            if key in source:
                return source[key]
        return default_for(key)

    def adjust(self, key, delta):
        self.pending[key] = round(self.value(key) + delta, 4)

    def save(self):
        write_rc(self.pending)
        self.pending = {}
        self.reload()

    def ineffective(self):
        """Saved settings Taskwarrior doesn't use: another file wins, or urgency.rc isn't included."""
        return sorted(k for k, v in self.saved.items() if self.effective.get(k) != v)

    def reset(self, key):
        """Back to Taskwarrior's default, written out so that it beats an earlier file."""
        self.pending[key] = default_for(key)

    def keys(self):
        return set(DEFAULTS) | set(self.effective) | set(self.saved) | set(self.pending)

# ──────────────────────────────────────────────────────────────
# Subsets: a kind of value, and the coefficient each value takes
# ──────────────────────────────────────────────────────────────

# Taskwarrior 2.6's virtual tags (Task::hasTag), without COMPLETED and DELETED,
# whose tasks no urgency report shows.
VIRTUAL_TAGS = """ACTIVE ANNOTATED BLOCKED BLOCKING CHILD DUE DUETODAY INSTANCE LATEST MONTH
ORPHAN OVERDUE PARENT PENDING PRIORITY PROJECT QUARTER READY SCHEDULED TAGGED TEMPLATE TODAY
TOMORROW UDA UNBLOCKED UNTIL WAITING WEEK YEAR YESTERDAY""".split()

ANY = None      # a UDA's own row: the coefficient for having any value at all


def usable(value):
    """Whether value can be part of an rc key."""
    return bool(value) and value == value.strip() and not set(value) & set("=#\n")


class Subset:
    def __init__(self, name, title, prefix, addable=True):
        self.name, self.title, self.prefix, self.addable = name, title, prefix, addable

    def key(self, value):
        return (self.prefix[:-1] if value is ANY else self.prefix + value) + SUFFIX


FACTORS = Subset("factors", "Factors", "urgency.", addable=False)
PROJECTS = Subset("projects", "Projects", PROJECT)
TAGS = Subset("tags", "Tags", "urgency.user.tag.")
VIRTUAL = Subset("virtual", "Virtual tags", "urgency.user.tag.", addable=False)
KEYWORDS = Subset("keywords", "Keywords", "urgency.user.keyword.")
ALIASES = {"factor": "factors", "base": "factors", "project": "projects", "tag": "tags",
           "virtualtags": "virtual", "keyword": "keywords"}


class Model:
    """Which subsets there are, and the values in each."""

    def __init__(self):
        self.coeffs = Coefficients()
        self.virtual_counts = {}
        self.load()

    def load(self):
        self.tasks = get_tasks()
        self.udas = get_udas()
        self.virtual_counts.clear()

    def subsets(self):
        """The fixed ones, then each UDA that has a coefficient or is in use; weighted ones first."""
        weighted = {short(k).split(".")[1] for k in self.coeffs.keys() if k.startswith("urgency.uda.")}
        used = {name for name in self.udas if any(name in t for t in self.tasks)}
        names = sorted(weighted | used, key=lambda n: (n not in weighted, n))
        return [FACTORS, PROJECTS, TAGS, VIRTUAL, KEYWORDS] + \
               [Subset(n, n, f"urgency.uda.{n}.") for n in names]

    def configured(self, subset):
        """The values of subset that some file (or an unsaved change) gives a coefficient."""
        keys = self.coeffs.keys()
        if subset.name == "factors":
            return {short(k) for k in keys if not k.startswith(("urgency.user.", "urgency.uda."))}
        found = {k[len(subset.prefix):-len(SUFFIX)] for k in keys
                 if k.startswith(subset.prefix) and len(k) > len(subset.prefix) + len(SUFFIX)}
        if subset is TAGS:
            found -= set(VIRTUAL_TAGS)
        elif subset is VIRTUAL:
            found &= set(VIRTUAL_TAGS)
        return found

    def count(self, subset, value):
        """Tasks the coefficient applies to, or None where that isn't counted."""
        if subset is FACTORS:
            return None
        if subset is PROJECTS:              # a project's coefficient covers its subprojects
            return sum((t.get("project", "") + ".").startswith(value + ".") for t in self.tasks)
        if subset is TAGS:
            return sum(value in t.get("tags", ()) for t in self.tasks)
        if subset is VIRTUAL:
            return self.virtual_counts.get(value, 0)
        if subset is KEYWORDS:
            return sum(value in t["description"] for t in self.tasks)
        if value is ANY:
            return sum(subset.name in t for t in self.tasks)
        return sum(t.get(subset.name) == value for t in self.tasks)

    def values(self, subset):
        """[(value, task count)] in order()."""
        values = self.configured(subset)
        if subset is PROJECTS:
            for project in {t["project"] for t in self.tasks if "project" in t}:
                parts = project.split(".")
                values |= {".".join(parts[:i + 1]) for i in range(len(parts))}
        elif subset is TAGS:
            values |= {tag for t in self.tasks for tag in t.get("tags", ())}
        elif subset is VIRTUAL:
            if not self.virtual_counts:
                with ThreadPoolExecutor(4) as pool:
                    self.virtual_counts = dict(zip(VIRTUAL_TAGS, pool.map(count_virtual, VIRTUAL_TAGS)))
            values |= set(VIRTUAL_TAGS)
        elif subset not in (FACTORS, KEYWORDS):
            kind, listed = self.udas.get(subset.name, ("string", []))
            if kind != "date":              # every date is different: only "any value" is useful
                values |= set(listed) | {str(t[subset.name]) for t in self.tasks if subset.name in t}
        rows = [(v, self.count(subset, v)) for v in values if usable(v)]
        if subset.prefix.startswith("urgency.uda."):
            rows.append((ANY, self.count(subset, ANY)))
        return self.order(subset, rows)

    def order(self, subset, rows):
        """The heaviest coefficients first, then the most used."""
        return sorted(rows, key=lambda r: (-self.coeffs.value(subset.key(r[0])), -(r[1] or 0), r[0] or ""))

# ──────────────────────────────────────────────────────────────
# Screen
# ──────────────────────────────────────────────────────────────

BAR_CHAR = "▅"
AXIS_CHAR = "│"
LEFT_W = (14, 20)   # subsets panel, at least and at most
VALUES_MIN_W = 40   # the task panel leaves the values at least this
INFO_W = (50, 72)   # task panel, at least and at most; task info can't be narrower than 48, a UUID and its label
STEP = 1.0
FINE_STEP = 0.1


def render_bar(value, scale, half):
    """A bar around an axis, half columns to each side."""
    size = min(half, round(abs(value) / scale * half)) if scale else 0
    bar = BAR_CHAR * size
    return (bar.rjust(half) if value < 0 else " " * half) + AXIS_CHAR + \
           (bar.ljust(half) if value > 0 else " " * half)


class UrgencyScreen(Tab):
    def __init__(self, scr, model, start=FACTORS.name):
        self.scr = scr
        self.model = model
        self.coeffs = model.coeffs
        self.focus = "subsets" if start == FACTORS.name else "values"
        self.sub_scroll = self.scroll = self.cursor = 0
        self.show_info = True
        self.info_w = 0             # the task panel's width; 0 when it doesn't show
        self.info = ([], [])
        self.info_for = None        # what self.info was made from
        self.ranking = []
        self.ranking_for = None
        self.picked = None          # a task's uuid, or None to follow the most urgent
        if self.coeffs.converted:
            self.message = (f"{self.coeffs.converted} old settings Taskwarrior ignored are loaded, "
                            "unsaved: w makes them work")
        self.reload(start)

    def reload(self, name):
        self.subsets = self.model.subsets()
        names = [s.name for s in self.subsets]
        self.sub = names.index(name) if name in names else 0
        self.open()

    def open(self):
        self.rows = self.model.values(self.subset)
        self.cursor = self.scroll = 0

    def resort(self):
        """Put the rows back in order after a change; the cursor stays on its value."""
        value = self.rows[self.cursor][0]
        self.rows = self.model.order(self.subset, self.rows)
        self.cursor = [v for v, _ in self.rows].index(value)

    @property
    def subset(self):
        return self.subsets[self.sub]

    @property
    def left_w(self):
        return min(LEFT_W[1], max(LEFT_W[0], *(len(s.title) + 2 for s in self.subsets)))

    def key(self):
        return self.subset.key(self.rows[self.cursor][0]) if self.rows else None

    # ── the task panel ─────────────────────────────────────────

    def settings(self):
        """Everything the ranking depends on, to notice when it's out of date."""
        return sorted(self.coeffs.effective.items()), sorted(self.coeffs.pending.items())

    def idle_due(self):
        return bool(self.info_w) and self.info_for != (self.settings(), self.picked, self.info_w)

    def idle(self):
        settings = self.settings()
        if self.ranking_for != settings:
            self.ranking = rank_tasks(self.coeffs.pending)
            self.ranking_for = settings
        if self.picked not in self.ranking:
            self.picked = None
        uuid = self.picked or (self.ranking[0] if self.ranking else None)
        self.info = task_info(uuid, self.coeffs.pending, self.info_w - 2) if uuid else (["no pending tasks"], [])
        self.info_for = (settings, self.picked, self.info_w)

    def step_task(self, step):
        """Show the next task down or up the ranking; at the top, follow the most urgent again."""
        if not self.info_w or not self.ranking:
            self.message = "the task panel is hidden (i, or a wider terminal)"
            return
        rank = self.ranking.index(self.picked) if self.picked in self.ranking else 0
        rank = min(max(0, rank + step), len(self.ranking) - 1)
        self.picked = self.ranking[rank] if rank else None

    def draw_info(self, body_h, x, width):
        """The attributes on top; when room is short they give way to the urgency calculation,
        the description last."""
        attributes, calc = self.info
        room = body_h - len(calc) - 1 if calc else body_h
        if len(attributes) > room:
            start = next((i for i, line in enumerate(attributes)
                          if _ANSI_RE.sub("", line).startswith("Description")), 0)
            attributes = attributes[start:start + max(0, room)]
        lines = attributes + ([""] if attributes and calc else []) + calc
        for i, line in enumerate(lines[:body_h]):
            addstr_ansi(self.scr, self.top + i, x, line, width)

    # ── drawing ────────────────────────────────────────────────

    def draw(self):
        scr = self.scr
        h, w = scr.getmaxyx()
        scr.erase()
        reset_ansi_pairs()
        H, D, WN = (curses.color_pair(c) for c in (CP_HEADER, CP_HDR_DIM, CP_HDR_WARN))
        header = [(" ", D)]
        key = self.key()
        if key:
            header += [(key, H), (f"={fmt(self.coeffs.value(key))}", H | curses.A_BOLD),
                       (f"  default {fmt(default_for(key))}", D)]
        if self.coeffs.pending:
            header.append((f"  ✱ {len(self.coeffs.pending)} unsaved", WN | curses.A_BOLD))
        draw_header(scr, [*self.tabs, header])
        self.top = len(self.tabs) + 2               # first row of the panels
        room = w - self.left_w - 2 - VALUES_MIN_W
        least, most = INFO_W                        # the values get half of what's over, for their bars
        self.info_w = min(most, least + (room - least) // 2) if self.show_info and room >= least else 0
        panels = [(0, "Subsets", self.focus == "subsets"),
                  (self.left_w + 1, self.subset.title, self.focus == "values")]
        if self.info_w:
            rank = self.ranking.index(self.picked) + 1 if self.picked in self.ranking else 1
            title = "Most urgent task" if rank == 1 else f"Task {rank} of {len(self.ranking)} by urgency"
            panels.append((w - self.info_w, title, False))
        draw_frame(scr, self.top - 1, panels)
        body_h = max(1, h - self.top - 1)
        self.draw_subsets(body_h)
        self.draw_values(body_h, self.left_w + 1, w - self.left_w - 2 - (self.info_w + 1 if self.info_w else 0))
        if self.info_w:
            self.draw_info(body_h, w - self.info_w + 1, self.info_w - 2)
            area(self.top, w - self.info_w, body_h, self.info_w, None, lambda steps: self.step_task(1 if steps > 0 else -1))
        if self.message:
            bar = "  " + self.message
        elif self.focus == "subsets":
            bar = "  ↑↓ subset   Tab/Enter its values   [ ] task   i task panel   w write   q quit"
        else:
            bar = "  ←→ ±1  ⇧←→ ±0.1  = type  " + ("a add  " if self.subset.addable else "") + \
                  "x default  u undo  [ ] task  w write  Tab subsets  q quit"
        draw_status(scr, bar, keys=not self.message)
        scr.refresh()

    def cursor_attr(self, panel):
        if self.focus == panel:
            return curses.color_pair(CP_SELECTED) | curses.A_BOLD
        return curses.color_pair(CP_TITLE) | curses.A_BOLD | curses.A_REVERSE

    def draw_subsets(self, body_h):
        self.sub_scroll = scroll_to(self.sub, self.sub_scroll, body_h)
        area(self.top, 0, body_h, self.left_w, lambda row, col: self.point("subsets", self.sub_scroll + row),
             lambda steps: self.roll(steps, "subsets"))
        for i, subset in enumerate(self.subsets[self.sub_scroll:self.sub_scroll + body_h], self.sub_scroll):
            attr = self.cursor_attr("subsets") if i == self.sub else None
            put(self.scr, self.top + i - self.sub_scroll, 0, f" {subset.title}".ljust(self.left_w), attr, self.left_w)

    def draw_values(self, body_h, x, width):
        if not self.rows:
            hint = ": a adds one" if self.subset.addable else ""
            put(self.scr, self.top, x + 1, f"none yet{hint}", curses.color_pair(CP_DIM), width - 1)
            return
        self.scroll = scroll_to(self.cursor, self.scroll, body_h)
        area(self.top, x, body_h, width, lambda row, col: self.point("values", self.scroll + row),
             lambda steps: self.roll(steps, "values"))
        ignored = self.coeffs.ineffective()
        coeff = [self.coeffs.value(self.subset.key(v)) for v, _ in self.rows]
        scale = max(map(abs, coeff))
        name_w = min(30, max(12, width - 40))
        half = max(0, min(16, (width - name_w - 20) // 2))
        for i in range(self.scroll, min(len(self.rows), self.scroll + body_h)):
            value, count = self.rows[i]
            key, y = self.subset.key(value), self.top + i - self.scroll
            name = "(any value)" if value is ANY else value
            name = name if len(name) <= name_w else name[:name_w - 1] + "…"
            changed = coeff[i] != default_for(key)
            marks = ("*" if changed else " ") + \
                    ("✱" if key in self.coeffs.pending else "!" if key in ignored else " ")
            text = f" {name:<{name_w}} {'' if count is None else count:>4} {fmt(coeff[i]):>7} {marks} "
            attr = self.cursor_attr("values") if i == self.cursor else \
                curses.color_pair(CP_ACTIVE if changed else CP_BASE)
            put(self.scr, y, x, text, attr, width)
            put(self.scr, y, x + len(text), render_bar(coeff[i], scale, half),
                curses.color_pair(CP_ACTIVE if changed else CP_DIM), width - len(text))

    # ── actions ────────────────────────────────────────────────

    def ask(self, prompt, initial="", complete=None):
        return line_edit(self.scr, self.scr.getmaxyx()[0] - 1, prompt, initial, complete)

    def type_value(self):
        key = self.key()
        text = self.ask(f" {short(key)} = ", fmt(self.coeffs.value(key)))
        if text is None:
            return
        try:
            value = float(text)
            if abs(value) > 1e6 or value != value:
                raise ValueError
        except ValueError:
            self.message = f"not a coefficient: {text}"
            return
        self.coeffs.pending[key] = round(value, 4)
        self.resort()

    def add_value(self):
        text = (self.ask(f" add to {self.subset.title.lower()}: ") or "").strip()
        if not text:
            return
        if not usable(text):
            self.message = "a value can't contain = or #"
            return
        if self.subset is TAGS and text in VIRTUAL_TAGS:
            self.message = f"{text} is a virtual tag: it's in that subset"
            return
        if text not in [v for v, _ in self.rows]:
            self.rows.append((text, self.model.count(self.subset, text)))
        self.cursor = [v for v, _ in self.rows].index(text)
        self.resort()
        self.message = f"{text}: ←→ or = gives it a coefficient"

    def save(self):
        if not self.coeffs.pending:
            self.message = "nothing to write"
            return
        self.coeffs.save()
        ignored = self.coeffs.ineffective()
        self.message = "urgency.rc written" if not ignored else \
            "written, but not in effect (another file sets it, or urgency.rc isn't included): " + \
            ", ".join(short(k) for k in ignored)

    @property
    def pending(self):
        return self.coeffs.pending

    def may_quit(self):
        if not self.coeffs.pending:
            return True
        key = ask_key(self.scr, f"  {len(self.coeffs.pending)} unsaved   "
                                "w write · d discard · any other key stays")
        if key == ord("w"):
            self.coeffs.save()
        elif key == ord("d"):
            self.coeffs.pending.clear()
        return key in (ord("w"), ord("d"))

    # ── keys ───────────────────────────────────────────────────

    def enter(self):
        init_colors(ui_mode())
        self.scr.bkgd(" ", curses.color_pair(CP_BASE))
        self.coeffs.reload()                # another tab may have switched an include

    def point(self, panel, i):
        """Put the cursor on row i of a panel; False if it has none."""
        self.focus = panel
        if i >= len(self.subsets if panel == "subsets" else self.rows):
            return False
        self.move(i - (self.sub if panel == "subsets" else self.cursor))
        return True

    def move(self, step):
        if self.focus == "subsets":
            new = min(max(0, self.sub + step), len(self.subsets) - 1)
            if new != self.sub:
                self.sub = new
                self.open()
        elif self.rows:
            self.cursor = min(max(0, self.cursor + step), len(self.rows) - 1)

    def handle(self, ch):
        self.message = ""
        page = max(1, self.scr.getmaxyx()[0] - self.top - 2)
        steps = {curses.KEY_UP: -1, ord("k"): -1, curses.KEY_DOWN: 1, ord("j"): 1,
                 curses.KEY_PPAGE: -page, curses.KEY_NPAGE: page,
                 curses.KEY_HOME: -10**6, ord("g"): -10**6, curses.KEY_END: 10**6, ord("G"): 10**6}
        adjust = {curses.KEY_LEFT: -STEP, curses.KEY_RIGHT: STEP,
                  curses.KEY_SLEFT: -FINE_STEP, curses.KEY_SRIGHT: FINE_STEP}
        if ch in (ord("q"), 27):
            return False
        elif ch == ord("w"):
            self.save()
        elif ch == ord("r"):
            self.model.load()
            self.coeffs.reload()
            self.reload(self.subset.name)
            self.info_for = self.ranking_for = None
            self.message = "refreshed"
        elif ch == ord("]"):
            self.step_task(1)
        elif ch == ord("["):
            self.step_task(-1)
        elif ch == ord("i"):
            self.show_info = not self.show_info
        elif ch in steps:
            self.move(steps[ch])
        elif ch == ord("\t"):
            self.focus = "values" if self.focus == "subsets" else "subsets"
        elif self.focus == "subsets":
            if ch in (10, 13, curses.KEY_RIGHT):
                self.focus = "values"
        elif ch == ord("a") and self.subset.addable:
            self.add_value()
        elif self.rows and ch in adjust:
            self.coeffs.adjust(self.key(), adjust[ch])
            self.resort()
        elif self.rows and ch in (ord("="), 10, 13):
            self.type_value()
        elif self.rows and ch == ord("x"):
            self.coeffs.reset(self.key())
            self.resort()
        elif self.rows and ch == ord("u"):
            if self.coeffs.pending.pop(self.key(), None) is None:
                self.message = "nothing to undo here"
            self.resort()
        return True

# ──────────────────────────────────────────────────────────────

def start(argv):
    parser = argparse.ArgumentParser(prog="tw-tweak urgency",
                                     description="See and adjust Taskwarrior's urgency coefficients.")
    parser.add_argument("subset", nargs="?", default="factors",
                        help="projects, tags, virtual, keywords, or a UDA such as priority")
    name = parser.parse_args(argv).subset.lstrip("_")
    name = ALIASES.get(name, name)
    model = Model()
    names = [s.name for s in model.subsets()]
    if name not in names:
        parser.error(f"no subset '{name}'; there are: {', '.join(names)}")
    return lambda scr: UrgencyScreen(scr, model, name)

"""What Taskwarrior says besides your tasks: the words of its verbose setting, as the Hooks tab's last list.

Each word stands beside a line it prints. Two of them, footnote and header, are gates: what the words of
NEEDS print goes through one, and is lost without a word while it's closed; those of OPENS open it themselves.
The rules are Context::verbose's (Context.cpp); tests/test_verbosity.py holds them against the real task.
"""

import re

import tw_app
from tweak_overrides import YOUR_RCS
from tw_tui import rc_path, task_lines

# In the order they are listed: the word, and what it prints
SAMPLES = (
    ("label", "ID Project Description   (a report's headings)"),
    ("blank", "an empty line above and below a report"),
    ("affected", "Modified 1 task.   38 tasks"),
    ("new-id", "Created task 42."),
    ("new-uuid", "Created task 6a873753-8375-…   (instead of the ID)"),
    ("project", "Project 'home' is 50% complete (1 of 2 tasks remaining)."),
    ("special", "The 'next' special tag will boost the urgency…"),
    ("recur", "Creating recurring task instance 'rent'"),
    ("sync", "There are 3 local changes.  Sync required."),
    ("edit", "the help at the top of 'task 42 edit'"),
    ("context", "Context 'home' set. Use 'task context none' to remove."),
    ("filter", "Filter: ( status == pending ) and ( project == home )"),
    ("default", "[task next]   (what a bare 'task' ran)"),
    ("override", "Configuration override rc.color=off"),
    ("footnote", "the gate for the notes after the output"),
    ("header", "the gate for the notes before the output"),
)
ORDER = [name for name, _ in SAMPLES]
OPENS = {"footnote": ("affected", "new-id", "new-uuid", "project", "override", "recur"), "header": ("default",)}
NEEDS = {"context": "footnote", "filter": "footnote", "sync": "footnote"}
LEGACY = {"blank", "label", "new-id", "edit"}           # verbose=off, or a first word task doesn't know
STANDARD = {"affected", "blank", "context", "edit", "header", "footnote", "label", "new-id", "project", "special",
            "sync", "override", "recur"}                # task's own default

_LINE_RE = re.compile(r"^(\s*verbose\s*=\s*)([^#]*?)(\s*(?:#.*)?)$")


def read_words(value):
    """The words a verbose setting turns on by name, as task reads it: no spaces are trimmed around a comma."""
    if value.lower() in ("true", "1", "y", "yes", "on"):
        return set(ORDER)
    words = set(value.split(",")) if value else set()
    if words and min(words) not in (*ORDER, "nothing"):
        return set(LEGACY)
    return words & set(ORDER)


def write_words(words):
    if words >= set(ORDER):
        return "on"
    return ",".join(name for name in ORDER if name in words) or "nothing"


class Word:
    def __init__(self, name, sample, words):
        self.name, self.sample = name, sample
        self.named = name in words                      # in the setting itself
        self.opened_by = [w for w in OPENS.get(name, ()) if w in words]
        self.on = self.named or bool(self.opened_by)
        gate = NEEDS.get(name)
        self.shut = gate if self.on and gate not in words and not any(w in words for w in OPENS.get(gate, ())) else ""

    @property
    def note(self):
        """What there is to know about it, besides its sample."""
        if self.shut:
            return f"prints nothing while {self.shut} is off"
        if self.opened_by:
            return f"stays on for {', '.join(self.opened_by)}"
        return ""


class Verbosity:
    """The setting: what it is, and where. lines: rc_lines(); apps: tw_app.app_files()."""

    def __init__(self, lines=(), apps=None):
        self.path = self.line_no = self.text = None
        self.whose = ""
        for path, i, text in lines:
            m = _LINE_RE.match(text[i])
            if m:
                self.path, self.line_no, self.text, self.value = path, i, text[i], m.group(2).strip()
        if self.path is None:
            self.value = "".join(task_lines("_get", "rc.verbose"))
        elif self.path.suffix == ".theme":
            self.whose = "theme"
        elif self.path.name not in YOUR_RCS:
            self.whose = tw_app.find_app(self.path, apps or {}) or ""
        self.words = read_words(self.value)
        self.rows = [Word(name, sample, self.words) for name, sample in SAMPLES]

    @property
    def where(self):
        if self.path is None:
            return "Taskwarrior's default"
        return f"{rc_path(self.path)}:{self.line_no + 1}" + (f" ({self.whose})" if self.whose else "")

    def change(self, words, taskrc, local):
        """{file: text} that sets words, in the line that counts now if it is yours. Else a new line in .taskrc:
        before the include of local.rc, so this station's own keeps the last word, or after an app's or theme's line,
        at the end. None: that line isn't what it was. local: load_includes' item for local.rc, if there is one."""
        value = write_words(words)
        path = self.path if self.path is not None and not self.whose else taskrc
        lines = path.read_text().splitlines(keepends=True)
        if path is self.path:
            if self.line_no >= len(lines) or lines[self.line_no].rstrip("\r\n") != self.text:
                return None
            end = lines[self.line_no][len(self.text):]
            lines[self.line_no] = _LINE_RE.sub(lambda m: m.group(1) + value + m.group(3), self.text) + end
        else:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            at = local.line_no if local and not self.whose else len(lines)
            lines.insert(at, f"verbose={value}\n")
        return {path: "".join(lines)}

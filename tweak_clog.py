"""clog's rules for the Themes tab: the last coat of color, painted on a report after the theme.

They live in ~/.task/config/clog.rules, whatever the theme. tw-clog reads which reports get them,
and from which sections, from clog.rc and local.rc; report_sections says the same.
"""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ACTIONS = ("match", "line", "suppress", "blank")
SAYS = {"match": "", "line": "line", "suppress": "hides", "blank": "space"}
HEADER = "# clog.rules: color rules for Taskwarrior reports, on top of the theme's colors\n\n"

_RULE_RE = re.compile(r"""^(?P<off>\s*\#\s*|\s*)(?P<section>[^\s#]+)(?P<rule>\s+rule\s+)
                          (?P<pattern>/(?:\\.|[^/\\#])+/|"(?:\\.|[^"\\#])+")(?P<arrow>\s*-->\s*)
                          (?P<rest>[^#]*?)(?P<tail>\s*(?:\#.*)?)$""", re.X)
_SWITCH_RE = re.compile(r"^\s*(?:(clog)|report\.([^=\s]+)\.clog)\s*=\s*(.*?)\s*$")


class Rule:
    """A line of clog.rules, switched off when it starts with a #."""

    def __init__(self, line_no, match):
        self.line_no, self.part = line_no, match.groupdict()
        words = self.part["rest"].split()
        self.section, self.pattern = self.part["section"], self.part["pattern"]
        self.on = "#" not in self.part["off"]
        self.action = next((w for w in reversed(words) if w in ACTIONS), "")
        self.color = " ".join(w for w in words if w not in ACTIONS)

    def line(self, **changes):
        """The rule as a line, with on, section, pattern, color or action changed; the rest as it was."""
        new = {k: changes.get(k, getattr(self, k)) for k in ("on", "section", "pattern", "color", "action")}
        part = self.part
        off = part["off"] if new["on"] == self.on else "" if new["on"] else "#"
        rest = " ".join(w for w in (new["color"], new["action"]) if w)
        if "color" not in changes and "action" not in changes:
            rest = part["rest"]
        return off + new["section"] + part["rule"] + new["pattern"] + part["arrow"] + rest + part["tail"]


def new_line(section, pattern, color, action):
    return f"{section} rule {pattern} --> {' '.join(w for w in (color, action) if w)}"


def quoted(text):
    """What was typed as a clog pattern: /regex/ or "text"; anything else is text to find."""
    text = text.strip()
    if len(text) > 2 and text[0] == text[-1] and text[0] in '/"':
        return text
    return '"' + text + '"' if '"' not in text else "/" + re.sub(r"([][\\/.*+?(){}|^$])", r"\\\1", text) + "/"


def report_sections(base, report):
    """(the sections clog uses for a report, 'default' first; None when it's off there, the file that says so)."""
    everywhere, own, said = "on", "", {}
    for path in (base / "config" / "clog.rc", base / "local.rc"):
        try:
            lines = path.read_text().splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for line in lines:
            m = _SWITCH_RE.match(line.split("#")[0])
            if m and m.group(1):
                everywhere, said["all"] = m.group(3), path.name
            elif m and m.group(2) == report:
                own, said["own"] = m.group(3), path.name
    value, where = own or everywhere, said.get("own" if own else "all", "")
    if value in ("off", "no", "0", "false"):
        return None, where
    if value in ("on", "yes", "1", "true", ""):
        return ["default", report], where
    return ["default", *(s for s in re.split(r"[,\s]+", value) if s)], where


def find_clog():
    path = shutil.which("clog") or str(Path.home() / ".local" / "bin" / "clog")
    return path if os.access(path, os.X_OK) else None


def problem(line):
    """Why clog can't use a rule line, or ''. A line of the wrong shape clog skips without a word."""
    m = _RULE_RE.match(line)
    if not m:
        return "a pattern is text, \"text\" or /regex/; it can't have a # in it, and in a regex / is \\/"
    rule = Rule(0, m)
    if rule.action in ("match", "line") and not rule.color:
        return "a rule that colors needs a color"
    clog = find_clog()
    if not clog:
        return ""
    with tempfile.NamedTemporaryFile("w", suffix=".rules") as f:
        f.write(rule.line(on=True) + "\n")
        f.flush()
        try:
            said = subprocess.run([clog, "-f", f.name, rule.section], stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=5).stderr
        except (OSError, subprocess.TimeoutExpired):
            return ""
    return said.strip().splitlines()[0].replace(f"clog: {f.name}:1: ", "") if said.strip() else ""


class Rules:
    """clog.rules with changes that aren't written yet."""

    def __init__(self, base):
        self.base, self.path = base, base / "config" / "clog.rules"
        self.reread()

    def on_disk(self):
        try:
            return self.path.read_text()
        except (OSError, UnicodeDecodeError):
            return ""

    def reread(self):
        self.saved = self.text = self.on_disk()
        self.undo = []

    @property
    def changed(self):
        return self.text != self.saved

    def rules(self):
        return [Rule(i, m) for i, line in enumerate(self.text.splitlines()) if (m := _RULE_RE.match(line))]

    def at(self, line_no):
        return next((r for r in self.rules() if r.line_no == line_no), None)

    def includes(self):
        return [w[1] for w in (line.split("#")[0].split() for line in self.text.splitlines())
                if len(w) == 2 and w[0] == "include"]

    def change(self, edit):
        """Let edit change the list of lines; what was there is kept for undo."""
        lines = self.text.splitlines()
        edit(lines)
        self.undo.append(self.text)
        self.text = "\n".join(lines) + ("\n" if lines else "")

    def set(self, rule, **changes):
        self.change(lambda lines: lines.__setitem__(rule.line_no, rule.line(**changes)))

    def remove(self, rule):
        self.change(lambda lines: lines.__delitem__(rule.line_no))

    def swap(self, a, b):
        def edit(lines):
            lines[a.line_no], lines[b.line_no] = lines[b.line_no], lines[a.line_no]
        self.change(edit)

    def add(self, line, section):
        """Put a new rule after the section's last, else at the end; return its line number."""
        lines = self.text.splitlines() or HEADER.splitlines()
        same = [r.line_no for r in self.rules() if r.section == section]
        at = same[-1] + 1 if same else len(lines)

        def edit(old):
            old[:] = lines[:at] + [line] + lines[at:]
        self.change(edit)
        return at

    def undo_last(self):
        """Undo the last change; return the line it was on, or None when there's none."""
        if not self.undo:
            return None
        now, self.text = self.text.splitlines(), self.undo.pop()
        before = self.text.splitlines()
        return next((i for i, (a, b) in enumerate(zip(now, before)) if a != b), min(len(now), len(before)))

    def write(self):
        """'' or why it wasn't written."""
        if self.on_disk() != self.saved:
            return "clog.rules has changed since: not written. u undoes yours, then r rereads it"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(self.text)
        except OSError as e:
            return f"clog.rules not written: {e}"
        self.saved, self.undo = self.text, []
        return ""


def paint(script, base, text, rules_text, env):
    """text through tw-clog. rules_text: rules to use instead of the file's, in a folder made for it."""
    if rules_text is None:
        return subprocess.run([str(script)], input=text, capture_output=True, text=True, env=env, timeout=5).stdout
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "config"
        config.mkdir()
        (config / "clog.rules").write_text(rules_text)
        for name, to in (("config/clog.rc", config / "clog.rc"), ("local.rc", Path(tmp) / "local.rc")):
            if (base / name).exists():
                shutil.copyfile(base / name, to)
        return subprocess.run([str(script)], input=text, capture_output=True, text=True,
                              env=dict(env, TW_TASK_DIR=tmp), timeout=5).stdout

"""tw_app: what the Hooks tab's app page knows about an app: its files, tw's info, its texts.

No curses here except the attributes; tweak_hooks draws it.
"""

import difflib
import os
import re
import shutil
import subprocess
import time
import unicodedata
from pathlib import Path

INFO_TIMEOUT = 15           # seconds for tw -i, which may ask the registry online
MAX_BYTES = 300_000         # as much of a file as the page shows
FOLDERS = {"hook": "hooks", "script": "scripts", "config": "config"}

# ── Which app, which files ─────────────────────────────────────────────────────

def app_files(base):
    """{app: (version, [Path])} from tw's manifest."""
    apps = {}
    try:
        lines = (base / "config" / ".tw_manifest").read_text().splitlines()
    except OSError:
        return apps
    for line in lines:
        app, version, path = (line.split("|") + ["", ""])[:3]
        if app and path and "://" not in path:
            apps.setdefault(app, (version, []))[1].append(Path(path).expanduser())
    return apps


def find_app(path, apps):
    """The app a file belongs to, or None: as the manifest says, else the installed app of the
    same name (time-defaults.rc), as installs by older installers aren't fully listed."""
    for app, (_, files) in apps.items():
        if path in files:
            return app
    return next((app for app in (path.name, path.stem) if app in apps), None)


def is_secret(path):
    return ".creds" in (*path.suffixes, *path.resolve().suffixes)


class AppInfo:
    """tw -i for one app, run in the background: poll() until done."""

    def __init__(self, app, tw):
        self.fields, self.files, self.error = {}, [], ""
        self.done, self.proc = False, None
        self.until = time.monotonic() + INFO_TIMEOUT
        try:
            self.proc = subprocess.Popen([str(tw), "-i", app], stdin=subprocess.DEVNULL, text=True,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except OSError as e:
            self.done, self.error = True, f"tw -i can't run: {e.strerror}"

    def poll(self):
        """True once, when the answer (or the failure) is in."""
        if self.done:
            return False
        if self.proc.poll() is None:
            if time.monotonic() < self.until:
                return False
            self.close()
            self.error = "tw -i didn't answer"
        else:
            self.parse(self.proc.stdout.read())
            self.proc.stdout.close()
        self.done = True
        return True

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
            self.proc.stdout.close()

    def parse(self, text):
        for line in text.splitlines():
            line = line[4:] if line.startswith("[tw]") else line
            entry = re.match(r"^ {4,}(\S+) \((\w+)\)$", line)
            field = re.match(r"^ *([A-Z][\w ]*): (.*)$", line)
            if entry:
                self.files.append(entry.groups())
            elif field and field.group(2) != "N/A":
                self.fields[field.group(1)] = field.group(2)
        if "Name" not in self.fields:
            self.error = "tw -i: " + (text.strip().splitlines() or ["no answer"])[-1].replace("[tw]", "", 1).strip()


def find_tw(base):
    tw = base / "scripts" / "tw"
    return tw if os.access(tw, os.X_OK) else shutil.which("tw") or tw


def git_tracks(base, path):
    """Whether base is a git repo that tracks path."""
    try:
        return subprocess.run(["git", "-C", str(base), "ls-files", "--error-unmatch", str(path)],
                              stdin=subprocess.DEVNULL, capture_output=True).returncode == 0
    except OSError:
        return False


def config_error():
    """What Taskwarrior says when it can't read its configuration, or ''."""
    try:
        run = subprocess.run(["task", "rc.hooks=off", "_get", "rc.data.location"],
                             stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except OSError as e:
        return str(e)
    if run.returncode == 0:
        return ""
    lines = [l for l in run.stderr.splitlines() if l and not l.startswith(("TASKRC", "Configuration override"))]
    return lines[-1] if lines else f"task exits with {run.returncode}"


def read_text(path):
    """(text, '') or ('', why not)."""
    if is_secret(path):
        return "", "credentials: not shown"
    try:
        with path.open("rb") as f:
            data = f.read(MAX_BYTES + 1)
    except OSError as e:
        return "", e.strerror or str(e)
    if b"\0" in data:
        return "", "not a text file"
    text = data[:MAX_BYTES].decode("utf-8", "replace")
    return text + ("\n… (cut here: the file is longer)" if len(data) > MAX_BYTES else ""), ""

# ── New defaults: the <name>.rc.new an update leaves beside a config ──────────

_KEPT_RE = re.compile(r"auto-?maintained|maintained by|generated|do not edit", re.I)


def kept_by_hook(lines, i):
    """Whether the comment right above line i says a program writes it."""
    comment = []
    while i and lines[i - 1].lstrip().startswith("#"):
        i -= 1
        comment.append(lines[i])
    return bool(_KEPT_RE.search(" ".join(comment)))


def settings(lines):
    """{name: value} as Taskwarrior reads them."""
    out = {}
    for line in lines:
        name, eq, value = line.partition("#")[0].partition("=")
        if eq and name.strip():
            out[name.strip()] = value.strip()
    return out


class Change:
    """One place where the new default differs: yours[start:end] against its lines."""

    def __init__(self, yours, start, end, lines):
        self.start, self.end, self.old, self.lines = start, end, yours[start:end], lines
        self.result = yours[:start] + lines + yours[end:]
        self.before = before = settings(yours)
        after = settings(self.result)
        self.added = [n for n in after if n not in before]
        self.replaced = [(n, before[n], after[n]) for n in after if n in before and before[n] != after[n]]
        self.lost = [n for n in before if n not in after]

    def summary(self):
        parts = [f"{n}: {old or 'empty'} → {new or 'empty'}" for n, old, new in self.replaced]
        parts += [f"only in yours: {', '.join(self.lost)}"] if self.lost else []
        parts += [f"new: {', '.join(self.added)}"] if self.added else []
        return "; ".join(parts) or "no setting changes, only comments or layout"


class NewDefault:
    """<name>.rc.new against the config it was left beside. A line that a hook writes (a context's
    filter) counts as the same whatever its value."""

    def __init__(self, target):
        self.target, self.path = target, new_path(target)
        self.changes, self.error, self.data, self.yours = [], "", b"", []
        try:
            self.data, new = target.read_bytes(), self.path.read_bytes()
            self.date = time.strftime("%Y-%m-%d", time.localtime(self.path.stat().st_mtime))
        except OSError as e:
            self.error = e.strerror or str(e)
            return
        if b"\0" in self.data + new or max(len(self.data), len(new)) > MAX_BYTES:
            self.error = "not a config file that can be compared"
            return
        self.yours, theirs = self.split(self.data), self.split(new)
        match = difflib.SequenceMatcher(None, self.comparable(self.yours), self.comparable(theirs), autojunk=False)
        self.changes = [Change(self.yours, a, b, theirs[c:d])
                        for what, a, b, c, d in match.get_opcodes() if what != "equal"]

    @staticmethod
    def split(data):
        text = data.decode("utf-8", "surrogateescape")
        return [line + "\n" for line in text.removesuffix("\n").split("\n")] if text else []

    @staticmethod
    def comparable(lines):
        return [line.partition("=")[0].strip() + "= by a hook"
                if re.match(r"\s*context\.[^=]*=", line) and kept_by_hook(lines, i) else line.rstrip()
                for i, line in enumerate(lines)]

    def with_change(self, change):
        """The config's bytes with the new default's lines in that place."""
        return "".join(change.result).encode("utf-8", "surrogateescape")

    def lay_out(self, width, selected):
        """(lines, [the line each change starts on])."""
        out, starts = [], []
        for n, change in enumerate(self.changes):
            starts.append(len(out))
            head = f"{'▶' if n == selected else ' '} {n + 1}/{len(self.changes)}  line {change.start + 1}  "
            out += wrap([(head, "title"), (change.summary(), "bold" if n == selected else "")], width, 4)
            for sign, style, lines in ((" ", "dim", self.yours[max(0, change.start - 1):change.start]),
                                       ("-", "warn", change.old), ("+", "code", change.lines),
                                       (" ", "dim", self.yours[change.end:change.end + 1])):
                for line in lines:
                    out += wrap([(f"  {sign} {clean(line.rstrip())}", style)], width, 6)
            out.append([])
        return out, starts


def new_path(path):
    return path.with_name(path.name + ".new")


def new_defaults(base):
    """The new defaults waiting in config/ that say something the user's file doesn't."""
    found = (NewDefault(path.with_suffix("")) for path in sorted((base / "config").glob("*.new"))
             if path.with_suffix("").is_file() and not is_secret(path))
    return [new for new in found if new.changes or new.error]

# ── Laying text out ────────────────────────────────────────────────────────────
# A line is [(text, style)], style one of: '' title code dim bold on warn

def cells(text):
    return sum(0 if unicodedata.combining(c) or c in "\u200d\ufe0f"
               else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def clip(text, width):
    """text cut to width screen columns."""
    if text.isascii():
        return text[:max(0, width)]
    n = 0
    for i, c in enumerate(text):
        n += cells(c)
        if n > width:
            return text[:i]
    return text


def clean(text):
    """No tabs or control characters: a file must not be able to upset the screen."""
    return "".join(c for c in text.expandtabs(4) if c.isprintable() or c in "\u200d")


def wrap(segments, width, indent=0):
    """Break [(text, style)] between words; continuation lines start indent columns in."""
    width = max(width, 8)
    indent = min(indent, width // 2)
    lines, line, used = [], [], 0
    for text, style in segments:
        for word in re.findall(r"\s+|\S+", text):
            if used + cells(word) > width:
                if used > indent or not lines and used:
                    lines.append(line)
                    line, used = [(" " * indent, "")], indent
                if word.isspace():
                    continue
                while cells(word) > width - used:       # a URL longer than the line
                    part = clip(word, width - used)
                    lines.append(line + [(part, style)])
                    word = word[len(part):]
                    line, used = [(" " * indent, "")], indent
            if word.isspace() and lines and used == indent:
                continue
            line.append((word, style))
            used += cells(word)
    return lines + [line] if line or not lines else lines


_INLINE = re.compile(r"(`+)(.+?)\1|\*\*(.+?)\*\*|!?\[([^\]]*)\]\(([^)\s]+)[^)]*\)")


def inline(text, style=""):
    """Markdown's `code`, **bold** and [links](url) as segments."""
    out, pos = [], 0
    for m in _INLINE.finditer(text):
        out.append((text[pos:m.start()], style))
        if m.group(2):
            out.append((m.group(2), "code"))
        elif m.group(3):
            out.append((m.group(3).replace("`", ""), "bold"))
        else:
            out.append((m.group(4), style))
            if "://" in m.group(5) and m.group(5) != m.group(4):
                out.append((f" ({m.group(5)})", "dim"))
        pos = m.end()
    out.append((text[pos:], style))
    return [s for s in out if s[0]]


def markdown(text, width):
    """Light markdown: headings, lists, code and tables; everything else as it is written."""
    out, fence, para = [], None, []

    def flush():
        if para:
            out.extend(wrap(inline(" ".join(para)), width))
            para.clear()

    for raw in text.splitlines():
        line = clean(raw).rstrip()
        mark = re.match(r"^\s*(```+|~~~+)", line)
        if fence:
            if mark and mark.group(1).startswith(fence):
                fence = None
            else:
                out.append([("  " + line, "code")])
            continue
        heading = re.match(r"^#{1,6}\s+(.*?)\s*#*$", line)
        item = re.match(r"^(\s*(?:[-*+]|\d+[.)])\s+|\s*>\s?)(.*)$", line)
        if mark or heading or item or not line or line.startswith(("|", "    ")) or \
                re.match(r"^([-*_])(\s*\1){2,}$", line):
            flush()
            if mark:
                fence = mark.group(1)
            elif heading:
                out.append([(re.sub(r"[`]|\*\*", "", heading.group(1)), "title")])
            elif not line:
                if out and out[-1]:
                    out.append([])
            elif line.startswith("|"):
                if not re.match(r"^[|\s:-]+$", line):
                    out.append([(line, "")])
            elif line.startswith("    ") and not item:
                out.append([(line, "code")])
            elif item:
                lead = re.sub(r"[-*+](?=\s)", "•", item.group(1), count=1)
                out.extend(wrap([(lead, "dim"), *inline(item.group(2))], width, len(lead)))
            else:
                out.append([("─" * width, "dim")])
        elif re.match(r"^\s+\S", raw) and out and out[-1] and not para:     # a list item goes on
            pad = len(line) - len(line.lstrip())
            out.extend(wrap([(" " * pad, ""), *inline(line.lstrip())], width, pad))
        else:
            para.append(line.strip())
    flush()
    return out


def source(text, width):
    """A config file or program: comments dimmed, long lines wrapped so filters can be read."""
    out = []
    for raw in text.splitlines():
        line = clean(raw).rstrip()
        out.extend(wrap([(line, "dim" if line.lstrip().startswith("#") else "")], width, 4))
    return out

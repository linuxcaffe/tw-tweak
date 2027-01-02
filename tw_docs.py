"""What ? opens: the documentation of the tab on screen, at the right place: tw-tweak's
README and Taskwarrior's man pages, both local, in the pager."""

import curses
import os
import re
import subprocess
from pathlib import Path

from tw_tui import TASK_DIR, ask_key

FILTER = ("task", "FILTER")
# tab: (README heading, (man page, the line in it to start at), another such or None)
DOCS = {"summary": ("Summary", None, None),
        "urgency": ("Urgency", ("taskrc", "URGENCY"), None),
        "themes": ("Themes", ("task-color", "RULES"), None),
        "hooks": ("Hooks", ("taskrc", "NESTING CONFIGURATION FILES"), None),
        "reports": ("Reports", ("taskrc", "REPORTS"), FILTER),
        "contexts": ("Contexts", ("taskrc", "CONTEXT"), FILTER),
        "udas": ("UDAs", ("taskrc", "USER DEFINED ATTRIBUTES"), None),
        "aliases": ("Aliases", ("taskrc", "alias.rm=delete"), FILTER)}


def readme():
    """The README beside us in a clone, else where the installer puts it; None if neither."""
    places = (Path(__file__).resolve().parent / "README.md", TASK_DIR / "docs" / "tw-tweak_README.md")
    return next((p for p in places if p.exists() and p.read_text(errors="replace").startswith("# tw-tweak")), None)


def heading_line(path, heading):
    lines = path.read_text(errors="replace").splitlines()
    return next((i for i, line in enumerate(lines, 1) if line == f"## {heading}"), 1)


def run(scr, cmd, env=None):
    """Run cmd with the terminal to itself; '' or why it couldn't."""
    curses.endwin()
    error = ""
    try:
        if subprocess.run(cmd, env=env, stderr=subprocess.DEVNULL).returncode == 16:
            error = "there is no such man page here"       # what man exits with then
    except OSError as e:
        error = f"can't run {cmd[0]}: {e.strerror}"
    scr.refresh()
    scr.clear()
    return error


def show(scr, tab):
    """Ask which, and open it. Returns a message for the status row."""
    heading, *pages = DOCS[tab]
    man = dict(zip((ord("m"), ord("f")), filter(None, pages)))
    asked = "".join(f"   {chr(k)} man {page}: {place}" for k, (page, place) in man.items())
    key = ask_key(scr, f" Read about it:  ? this tab's guide{asked}   any other key: back")
    if key == ord("?"):
        path = readme()
        return run(scr, ["less", f"+{heading_line(path, heading)}", str(path)]) if path else "tw-tweak's README isn't here"
    if key in man:
        page, place = man[key]
        env = dict(os.environ, MANPAGER=f"less '+/^ *{re.escape(place)}$'".replace("\\ ", " "))
        return run(scr, ["man", page], env)
    return ""

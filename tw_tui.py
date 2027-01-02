"""tw_tui: the terminal UI that tw-tweak's tabs share.

A tab is a subclass of Tab. Its module has start(argv), which returns a function making the
tab from a curses window.

Keys come from read_key, which is also where the mouse and fingers come in: see Mouse below.
"""

import curses
import fcntl
import locale
import os
import pty
import re
import select
import shlex
import struct
import subprocess
import sys
import termios
import textwrap
import time
import unicodedata
from pathlib import Path
from typing import Callable, NamedTuple, Optional

TASK_DIR  = Path(os.environ.get('TW_TASK_DIR', str(Path.home() / '.task')))
THEMES_RC = TASK_DIR / 'config' / 'themes.rc'


class Unavailable(Exception):
    """A tab that can't be opened; the message says why."""


class Tab:
    tabs = ()           # header lines to draw first (the shell's tab row)
    message = ''        # shown on the status bar until the next key
    pending = ()        # what isn't saved yet
    jump = None         # (tab, what): set by handle() to have the shell show that tab, at what

    def enter(self):
        """Set the colors up; called whenever the tab is shown."""

    def open_at(self, what):
        """Show what another tab's jump named; None is just the tab."""

    def draw(self):
        """Paint everything."""

    def handle(self, key):
        """Act on a key; False means quit."""

    def roll(self, steps, focus=None):
        """Move that many rows down (up when negative), in the panel focus."""
        if focus is not None:
            self.focus = focus
        for _ in range(abs(steps)):
            self.handle(curses.KEY_DOWN if steps > 0 else curses.KEY_UP)

    def may_quit(self):
        """Deal with pending: ask, save or discard; False to stay."""
        return True

    def idle_due(self):
        """Whether idle() has work to do, once the keys pause."""
        return False

    def idle(self):
        """Work too slow to do on every key; draw() follows."""

# ── Files and task ─────────────────────────────────────────────────────────────

def get_taskrc():
    if 'TASKRC' in os.environ:
        return Path(os.environ['TASKRC'])
    return Path.home() / '.taskrc'


def rc_path(path):
    """How an include line names path: ~/… under the home folder, so the rc travels between stations."""
    path = Path(path).expanduser()
    try:
        return '~/' + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def task_lines(*args):
    try:
        out = subprocess.run(["task", "rc.hooks=off", *args], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    return [line for line in out.splitlines() if line]


# Static curses color pairs (re-initialised when the UI flips light/dark)
CP_BASE      = 1    # panel text
CP_DIM       = 2    # secondary text
CP_LINE      = 3    # panel borders
CP_TITLE     = 4    # panel titles
CP_TITLE_ON  = 5    # title of the focused panel
CP_HEADER    = 6    # header band
CP_HDR_DIM   = 7    # header band, secondary
CP_HDR_HL    = 8    # header band, highlighted token
CP_HDR_WARN  = 9    # header band, unsaved changes
CP_SELECTED  = 10   # cursor row
CP_ACTIVE    = 11   # applied theme
CP_WARN      = 12   # warnings in panels
CP_STATUS    = 13   # status bar
CP_GRABBED   = 14   # a precedence group just moved

# ANSI-rendered color pairs are allocated dynamically from here
_ANSI_BASE  = 20
_ansi_pairs = {}      # (fg, bg) → pair_number
_ansi_next  = [_ANSI_BASE]

_ANSI_RE = re.compile(r'\x1b\[([0-9;]*)m')
_OSC_RE  = re.compile(r'\x1b\].*?(?:\x1b\\|\x07)', re.DOTALL)   # title bars etc.


# ── Colors: the UI follows the selected theme, light or dark ───────────────────

# 256-color palettes. 'term' (a theme whose name says neither) keeps the
# terminal's own foreground and background.
_PALETTES_256 = {
    'dark':  dict(fg=252, bg=16,  dim=245, line=240, title=110, hdr_fg=254, hdr_bg=236,
                  hl_fg=16, hl_bg=110, warn=214, sel_fg=16, sel_bg=110, act=114,
                  st_fg=16, st_bg=108, grab_fg=16, grab_bg=220),
    'light': dict(fg=235, bg=231, dim=242, line=249, title=25,  hdr_fg=235, hdr_bg=254,
                  hl_fg=231, hl_bg=25, warn=166, sel_fg=231, sel_bg=25, act=28,
                  st_fg=235, st_bg=151, grab_fg=16, grab_bg=220),
    'term':  dict(fg=-1, bg=-1, dim=245, line=243, title=110, hdr_fg=254, hdr_bg=238,
                  hl_fg=16, hl_bg=110, warn=214, sel_fg=16, sel_bg=110, act=114,
                  st_fg=16, st_bg=108, grab_fg=16, grab_bg=220),
}
_PALETTES_8 = {
    'dark':  dict(fg=7, bg=0, dim=7, line=7, title=6, hdr_fg=7, hdr_bg=4, hl_fg=0, hl_bg=6,
                  warn=3, sel_fg=0, sel_bg=6, act=2, st_fg=0, st_bg=2, grab_fg=0, grab_bg=3),
    'light': dict(fg=0, bg=7, dim=0, line=0, title=4, hdr_fg=7, hdr_bg=4, hl_fg=0, hl_bg=6,
                  warn=1, sel_fg=7, sel_bg=4, act=2, st_fg=0, st_bg=2, grab_fg=0, grab_bg=3),
    'term':  dict(fg=-1, bg=-1, dim=-1, line=-1, title=6, hdr_fg=7, hdr_bg=4, hl_fg=0, hl_bg=6,
                  warn=3, sel_fg=0, sel_bg=6, act=2, st_fg=0, st_bg=2, grab_fg=0, grab_bg=3),
}
UI = dict(_PALETTES_256['term'], mode='term')


def ui_mode_for(theme_path):
    """'light' or 'dark' as the theme's name says, else 'term' (the terminal's own colors)."""
    stem = theme_path.stem.lower() if theme_path else ''
    if 'light' in stem:
        return 'light'
    if 'dark' in stem:
        return 'dark'
    return 'term'


def ui_mode():
    """light or dark, as the name of the theme in themes.rc says."""
    try:
        m = re.search(r"^\s*include\s+(\S+\.theme)", THEMES_RC.read_text(), re.M)
    except OSError:
        m = None
    return ui_mode_for(Path(m.group(1)) if m else None)


def init_colors(mode='term'):
    """(Re)initialise the static pairs for mode; ANSI pairs resolve against UI as they're made."""
    if not getattr(init_colors, 'started', False):
        curses.start_color()
        curses.use_default_colors()
        init_colors.started = True
    palettes = _PALETTES_256 if curses.COLORS >= 256 else _PALETTES_8
    UI.clear()
    UI.update(palettes[mode], mode=mode)
    p = UI
    for pair, fg, bg in (
        (CP_BASE,     p['fg'],      p['bg']),
        (CP_DIM,      p['dim'],     p['bg']),
        (CP_LINE,     p['line'],    p['bg']),
        (CP_TITLE,    p['title'],   p['bg']),
        (CP_TITLE_ON, p['sel_fg'],  p['sel_bg']),
        (CP_HEADER,   p['hdr_fg'],  p['hdr_bg']),
        (CP_HDR_DIM,  p['dim'],     p['hdr_bg']),
        (CP_HDR_HL,   p['hl_fg'],   p['hl_bg']),
        (CP_HDR_WARN, p['warn'],    p['hdr_bg']),
        (CP_SELECTED, p['sel_fg'],  p['sel_bg']),
        (CP_ACTIVE,   p['act'],     p['bg']),
        (CP_WARN,     p['warn'],    p['bg']),
        (CP_STATUS,   p['st_fg'],   p['st_bg']),
        (CP_GRABBED,  p['grab_fg'], p['grab_bg']),
    ):
        try:
            curses.init_pair(pair, fg, bg)
        except curses.error:
            pass


def _ansi_pair(fg, bg):
    """Pair for an ANSI fg/bg; 'default' (-1) means the UI's own fg/bg, so light themes read right."""
    if fg == -1:
        fg = UI['fg']
    if bg == -1:
        bg = UI['bg']
    if (fg, bg) == (UI['fg'], UI['bg']):
        return CP_BASE
    key = (fg, bg)
    if key not in _ansi_pairs:
        n = _ansi_next[0]
        if n >= min(curses.COLOR_PAIRS, 256):
            return CP_BASE
        try:
            curses.init_pair(n, fg, bg)
        except curses.error:
            return CP_BASE
        _ansi_next[0] += 1
        _ansi_pairs[key] = n
    return _ansi_pairs[key]


def reset_ansi_pairs():
    """Start the dynamic pairs over. Call before a frame that redraws every cell: a pair
    number above 255 can't be expressed in a curses attribute (color_pair(300) is pair 44),
    so the pool is small and gets reused frame by frame."""
    _ansi_pairs.clear()
    _ansi_next[0] = _ANSI_BASE


def ui_sgr():
    """The SGR sequence for the UI's own fg/bg, as raw ANSI ('' in 'term' mode)."""
    parts = ['0']
    for val, base8, ext in ((UI['fg'], 30, 38), (UI['bg'], 40, 48)):
        if val == -1:
            continue
        parts.append(f'{base8 + val}' if val < 8 else f'{ext};5;{val}')
    return '\x1b[' + ';'.join(parts) + 'm'


_RAW_TOKEN = re.compile(r'\x1b\[[0-9;]*m|.', re.DOTALL)

def raw_line(line, width):
    """An ANSI line clipped/padded to width visible columns, resets mapped to the UI colors."""
    base = ui_sgr()
    out, n = [base], 0
    for tok in _RAW_TOKEN.findall(line):
        if tok.startswith('\x1b['):
            out.append(base if tok in ('\x1b[0m', '\x1b[m') else tok)
        elif n < width:
            out.append(tok)
            n += 1
    out.append(base + ' ' * (width - n) + '\x1b[0m')
    return ''.join(out)


def write_raw(y, x, text):
    """Write raw ANSI at screen (y, x), behind curses' back; the cursor is saved and restored.
    For what curses can't draw (256 different backgrounds at once); the caller repaints after."""
    sys.stdout.write(f'\x1b7\x1b[{y + 1};{x + 1}H{text}\x1b8')
    sys.stdout.flush()


# ── ANSI → curses ──────────────────────────────────────────────────────────────

def _parse_segments(text):
    """Split ANSI-coded text into [(str, fg, bg, curses_attrs)] segments."""
    fg, bg, attrs = -1, -1, 0
    segments = []
    pos = 0
    A_ITALIC = getattr(curses, 'A_ITALIC', 0)

    for m in _ANSI_RE.finditer(text):
        s, e = m.span()
        if s > pos:
            segments.append((text[pos:s], fg, bg, attrs))
        pos = e
        raw = m.group(1)
        codes = [int(x) for x in raw.split(';') if x] if raw else [0]
        i = 0
        while i < len(codes):
            c = codes[i]
            if   c == 0:                                            fg, bg, attrs = -1, -1, 0
            elif c == 1:                                            attrs |= curses.A_BOLD
            elif c == 2:                                            attrs |= curses.A_DIM
            elif c == 3:                                            attrs |= A_ITALIC
            elif c == 4:                                            attrs |= curses.A_UNDERLINE
            elif c == 7:                                            attrs |= curses.A_REVERSE
            elif 30 <= c <= 37:                                     fg = c - 30
            elif c == 39:                                           fg = -1
            elif 40 <= c <= 47:                                     bg = c - 40
            elif c == 49:                                           bg = -1
            elif 90 <= c <= 97:                                     fg = (c - 90) + 8
            elif 100 <= c <= 107:                                   bg = (c - 100) + 8
            elif c == 38 and i + 2 < len(codes) and codes[i+1] == 5:
                fg = codes[i + 2]; i += 2
            elif c == 48 and i + 2 < len(codes) and codes[i+1] == 5:
                bg = codes[i + 2]; i += 2
            i += 1

    if pos < len(text):
        segments.append((text[pos:], fg, bg, attrs))
    return segments


def cells(text):
    """How many columns text takes on screen: an emoji takes two, a combining mark none."""
    if text.isascii():
        return len(text)
    return sum(0 if unicodedata.combining(c) or c in '\ufe0e\ufe0f\u200d' else
               2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in text)


def clip(text, width):
    """As much of text as fits in width columns."""
    if cells(text) <= width:
        return text
    used = 0
    for i, c in enumerate(text):
        used += cells(c)
        if used > width:
            return text[:i]
    return text


def pad(text, width):
    """text clipped or filled out to exactly width columns."""
    text = clip(text, width)
    return text + ' ' * (width - cells(text))


def addstr_ansi(win, y, x, text, max_w):
    """Write ANSI-colored text to a curses window, clipped to max_w columns."""
    col   = x
    limit = x + max_w
    for chunk, fg, bg, attrs in _parse_segments(text):
        if col >= limit:
            break
        chunk = clip(chunk, limit - col)
        if not chunk:
            continue
        pair = _ansi_pair(fg, bg)
        try:
            win.addstr(y, col, chunk, attrs | curses.color_pair(pair))
        except curses.error:
            pass
        col += cells(chunk)


# ── Running task in a pty ──────────────────────────────────────────────────────

def _run_in_pty(cmd, env, cols, rows):
    """Run cmd in a pseudo-tty sized (cols × rows), return decoded output."""
    master_fd, slave_fd = pty.openpty()
    winsize = struct.pack('HHHH', rows, cols, 0, 0)
    fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, winsize)

    proc = subprocess.Popen(
        cmd, env=env,
        stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
        close_fds=True,
    )
    os.close(slave_fd)

    buf = b''
    while True:
        try:
            r, _, _ = select.select([master_fd], [], [], 0.2)
            if r:
                buf += os.read(master_fd, 4096)
            elif proc.poll() is not None:
                # Drain any remaining bytes
                try:
                    while True:
                        r2, _, _ = select.select([master_fd], [], [], 0.05)
                        if r2:
                            buf += os.read(master_fd, 4096)
                        else:
                            break
                except OSError:
                    pass
                break
        except OSError:
            break

    try:
        os.close(master_fd)
    except OSError:
        pass
    proc.wait()
    return buf.decode('utf-8', errors='replace')


def _clean_pty(text):
    """Strip OSC sequences (title bars) and carriage returns left by pty."""
    text = _OSC_RE.sub('', text)
    return text.replace('\r\n', '\n').replace('\r', '')


# ── Mouse and fingers ──────────────────────────────────────────────────────────
#
# While drawing, a tab says with area() what a tap or the wheel does where; read_key acts on it.
# A tap selects, a second one right after is Enter, and a key named in the status bar is a
# button for that key. So nothing here does what the keyboard can't.
#
# A tap counts when it's let go: ncurses' own clicks must be over within 1/6 s, too quick for a
# finger. What came while we were drawing arrives under one KEY_MOUSE, and getmouse gives the
# newest first: read them all. A swipe in Termux is the wheel, a row at a time.

TOUCH    = 'TERMUX_VERSION' in os.environ
TAPPED   = -2       # from read_key: a tap or the wheel did its work, or hit nothing; draw again
TAP_TIME = 0.5      # seconds between the two taps of a double one
WHEEL    = 1 if TOUCH else 3


class Area(NamedTuple):
    y: int
    x: int
    h: int
    w: int
    tap: Optional[Callable]     # (row, column) in the area → a key to act on, or True: an item is selected
    wheel: Optional[Callable]   # (rows down, up when negative)


_areas = []                     # of what's on screen now; the last one wins
_held  = []                     # mouse events read but not acted on yet, in order
_tap   = {'last': None, 'waited': 0.0}     # the last tap that selected, and how long we've waited since


def area(y, x, h, w, tap=None, wheel=None):
    _areas.append(Area(y, x, h, w, tap, wheel))


def new_areas():
    """What was drawn until now takes no more taps."""
    _areas.clear()


def mouse_on():
    curses.mouseinterval(0)
    curses.mousemask(curses.BUTTON1_PRESSED | curses.BUTTON1_RELEASED | curses.BUTTON4_PRESSED | _button5())


def mouse_off():
    """For typing: in Termux a tap brings the keyboard up only while no app listens to the mouse."""
    curses.mousemask(0)


def _button5():
    # Python before 3.10 has no BUTTON5_PRESSED: it is one button's bits on from button 4's
    return curses.BUTTON4_PRESSED * (curses.BUTTON2_PRESSED // curses.BUTTON1_PRESSED)


def _next_event(win, timeout):
    """A key, or for the mouse (y, x, 0 for a tap, else rows down or up); None if that was nothing to act on."""
    if _held:                           # a key too, when it came after a swipe
        return _held.pop(0)
    win.timeout(timeout)
    began = time.monotonic()
    key = win.getch()
    _tap['waited'] += time.monotonic() - began
    win.timeout(-1)
    if key != curses.KEY_MOUSE:
        return key
    while True:
        try:
            _, x, y, _, buttons = curses.getmouse()
        except curses.error:
            return None                 # what there was is in _held
        if buttons & curses.BUTTON4_PRESSED:
            _held.insert(0, (y, x, -WHEEL))
        elif buttons & _button5():
            _held.insert(0, (y, x, WHEEL))
        elif buttons & curses.BUTTON1_RELEASED:
            _held.insert(0, (y, x, 0))


def read_key(win, timeout=-1):
    """getch, with taps and the wheel turned into keys or acted on (TAPPED). -1 after timeout ms."""
    event = None
    while event is None:
        event = _next_event(win, timeout)
    if isinstance(event, int):
        if event != -1:
            _tap['last'] = None
        return event
    y, x, steps = event
    if steps:
        while True:                     # a swipe is many steps: take those that wait, draw once
            event = _next_event(win, 0)
            if isinstance(event, tuple) and event[2]:
                steps += event[2]
            elif event is not None:
                if event != -1:
                    _held.insert(0, event)
                break
    here = next((a for a in reversed(_areas) if a.y <= y < a.y + a.h and a.x <= x < a.x + a.w
                 and (a.wheel if steps else a.tap)), None)
    last, _tap['last'] = _tap['last'], None
    if not here:
        return TAPPED
    if steps:
        here.wheel(steps)
        return TAPPED
    # Only time spent waiting counts: a slow preview mustn't turn a double tap into two.
    # A finger's second tap may be a row off; it means the first one's item
    if last and last[0] == here.x and abs(last[1] - y) <= TOUCH and _tap['waited'] <= TAP_TIME:
        return 10
    done = here.tap(y - here.y, x - here.x)
    if done is True:
        _tap.update(last=(here.x, y), waited=0.0)
    return TAPPED if done is None or isinstance(done, bool) else done


# Keys by the names the hints have for them
_KEY_NAMES = {'Enter': 10, 'Tab': 9, 'Esc': 27, 'Space': 32, 'PgUp': curses.KEY_PPAGE, 'PgDn': curses.KEY_NPAGE,
              '↑': curses.KEY_UP, '↓': curses.KEY_DOWN, '←': curses.KEY_LEFT, '→': curses.KEY_RIGHT,
              '⇧↑': curses.KEY_SR, '⇧↓': curses.KEY_SF, '⇧←': curses.KEY_SLEFT, '⇧→': curses.KEY_SRIGHT}


def _word_keys(word):
    """[(offset, name, key)] when word is made of key names only (J/K, ⇧↑↓, Tab/Enter), else []."""
    found, at = [], 0
    for part in word.split('/') if len(word) > 1 else [word]:
        if part in _KEY_NAMES:
            found.append((at, part, _KEY_NAMES[part]))
        elif len(part) == 1 and '!' <= part <= '~' and not part.isdigit():
            found.append((at, part, ord(part)))
        else:
            shift = part[:1] == '⇧'
            names = [('⇧' if shift else '') + c for c in part[shift:]]
            if not names or any(c not in '↑↓←→' for c in part[shift:]):
                return []
            found += [(at + shift + i, name, _KEY_NAMES[name]) for i, name in enumerate(names)]
        at += len(part) + 1
    return found


class Hint(NamedTuple):
    start: int          # its columns in the text
    end: int
    name: str           # '' for a part that is no key's
    key: int
    label: str


def hints(text):
    """The parts of a line such as 'Enter change  J/K move · q quit', a Hint for every key."""
    out = []
    for m in re.finditer(r'(?!·\s)\S+(?: (?!·\s)\S+)*', text):
        keys, label_at = [], m.start()
        for word in re.finditer(r'\S+', m.group()):
            found = _word_keys(word.group())
            if not found:
                label_at = m.start() + word.start()
                break
            keys += [(m.start() + word.start() + at, name, key) for at, name, key in found]
            label_at = m.end()
        label = text[label_at:m.end()]
        if not keys:
            out.append(Hint(m.start(), m.end(), '', TAPPED, m.group()))
            continue
        # bind/unbind: a name each; else the keys share the label
        first, _, rest = label.partition(' ')
        names = first.split('/')
        each = len(keys) > 1 and len(names) == len(keys)
        cut = label_at
        for i, (at, name, key) in enumerate(keys):
            end = keys[i + 1][0] if i + 1 < len(keys) else label_at
            out.append(Hint(at, end, name, key, f'{names[i]} {rest}'.strip() if each else label))
            if label:
                to = cut + len(names[i]) + 1 if each else label_at + len(label) * (i + 1) // len(keys)
                to = m.end() if i + 1 == len(keys) else to
                out.append(Hint(cut, to, name, key, ''))
                cut = to
    return out


def hint_areas(y, x, text, width):
    """Make the keys named in text, drawn at (y, x), buttons."""
    for hint in hints(text):
        start, end = cells(text[:hint.start]), min(width, cells(text[:hint.end]))
        if hint.name and start < end:
            area(y, x + start, 1, end - start, lambda row, col, key=hint.key: key)


# ── Small drawing helpers ──────────────────────────────────────────────────────

def put(win, y, x, text, attr=None, max_w=None):
    """addstr that never raises, clipped to max_w; default attr = panel text."""
    if attr is None:
        attr = curses.color_pair(CP_BASE)
    if max_w is not None:
        text = text[:max(0, max_w)]
    if not text:
        return
    try:
        win.addstr(y, x, text, attr)
    except curses.error:
        pass


def put_segments(win, y, x, segments, max_w):
    """Write [(text, attr)] left to right, clipped to max_w columns."""
    col = x
    for text, attr in segments:
        room = x + max_w - col
        if room <= 0:
            break
        put(win, y, col, text, attr, room)
        col += min(len(text), room)
    return col


def wrap_segments(segments, width, indent=0):
    """Lay [(text, attr)] out over lines of width, breaking only between segments;
    continuation lines start indent columns in."""
    lines, cur, used = [], [], 0
    for text, attr in segments:
        if used + len(text) > width and cur:
            lines.append(cur)
            cur, used = [(' ' * indent, attr)], indent
            text = text.lstrip()
        cur.append((text, attr))
        used += len(text)
    if cur:
        lines.append(cur)
    return lines


def read_char(scr, key):
    """The character that starts with key: the rest of a UTF-8 one is read; '' for a special key."""
    if 32 <= key < 127:
        return chr(key)
    if 0xc2 <= key <= 0xf4:
        more = 1 if key < 0xe0 else 2 if key < 0xf0 else 3
        return bytes([key] + [scr.getch() & 0xff for _ in range(more)]).decode(errors='ignore')
    return ''


# ── Line editor (readline keys) ────────────────────────────────────────────────

def line_edit(scr, y, prompt, initial='', complete=None, seps=' ', on_idle=None, idle_ms=350):
    """Edit one line at row y; return the text, or None on Esc.

    Keys as in readline: ←→ Ctrl-B/F, Home/End Ctrl-A/E, Backspace, Del Ctrl-D, Ctrl-K (kill to
    end), Ctrl-U (kill to start), Ctrl-W (kill word), Ctrl-Y (yank). Tab completes the word at the
    cursor (words end at any of seps) from complete(prefix) -> [candidates]; Tab again cycles.
    on_idle(text) runs when typing pauses for idle_ms and the text has changed, e.g. to redraw
    a preview; the line is drawn again on top afterwards. A prompt too long to leave room goes above.
    """
    above = []
    buf, pos, kill = initial, len(initial), ''
    cycle = None             # (start, matches, index) while Tab is cycling
    last_idle = initial
    curses.curs_set(1)
    mouse_off()
    if on_idle:
        scr.timeout(idle_ms)
    try:
        while True:
            h, w = scr.getmaxyx()
            if len(prompt) > w // 2 and w < 80:
                above, prompt = textwrap.wrap(prompt.strip(), max(1, w - 3)), ' › '
            for i, line in enumerate(above, y - len(above)):
                put(scr, i, 0, f' {line}'.ljust(w - 1), curses.color_pair(CP_STATUS), w - 1)
            avail = max(1, w - 1 - len(prompt))
            off = max(0, pos - avail + 1)
            text = prompt + buf[off:off + avail]
            put(scr, y, 0, text.ljust(w - 1), curses.color_pair(CP_STATUS) | curses.A_BOLD, w - 1)
            if cycle and len(cycle[1]) > 1:
                opts = '  '.join(('[' + m + ']') if i == cycle[2] else m
                                 for i, m in enumerate(cycle[1]))
                put(scr, y - 1 - len(above), 0, (' ' + opts).ljust(w - 1), curses.color_pair(CP_HEADER), w - 1)
            try:
                scr.move(y, len(prompt) + cells(buf[off:pos]))
            except curses.error:
                pass
            scr.refresh()

            key = scr.getch()
            if key == -1:                                   # typing paused
                if on_idle and buf != last_idle:
                    last_idle = buf
                    on_idle(buf)
                continue
            if key != 9:
                cycle = None
            if key == 27:
                return None
            elif key in (10, 13):
                return buf
            elif key in (curses.KEY_LEFT, 2):
                pos = max(0, pos - 1)
            elif key in (curses.KEY_RIGHT, 6):
                pos = min(len(buf), pos + 1)
            elif key in (curses.KEY_HOME, 1):
                pos = 0
            elif key in (curses.KEY_END, 5):
                pos = len(buf)
            elif key in (curses.KEY_BACKSPACE, 127, 8):
                if pos:
                    buf, pos = buf[:pos - 1] + buf[pos:], pos - 1
            elif key in (curses.KEY_DC, 4):
                buf = buf[:pos] + buf[pos + 1:]
            elif key == 11:                                 # Ctrl-K
                kill, buf = buf[pos:], buf[:pos]
            elif key == 21:                                 # Ctrl-U
                kill, buf, pos = buf[:pos], buf[pos:], 0
            elif key == 23:                                 # Ctrl-W
                start = pos
                while start and buf[start - 1] in seps:
                    start -= 1
                while start and buf[start - 1] not in seps:
                    start -= 1
                kill, buf, pos = buf[start:pos], buf[:start] + buf[pos:], start
            elif key == 25:                                 # Ctrl-Y
                buf, pos = buf[:pos] + kill + buf[pos:], pos + len(kill)
            elif key == 9 and complete:                     # Tab
                if cycle:
                    start, matches, i = cycle
                    i = (i + 1) % len(matches)
                    cycle = (start, matches, i)
                    end = pos
                    buf = buf[:start] + matches[i] + buf[end:]
                    pos = start + len(matches[i])
                    continue
                start = pos
                while start and buf[start - 1] not in seps:
                    start -= 1
                prefix = buf[start:pos]
                matches = complete(prefix)
                if not matches:
                    curses.beep()
                    continue
                common = os.path.commonprefix(matches)
                if len(matches) == 1 or len(common) > len(prefix):
                    buf, pos = buf[:start] + common + buf[pos:], start + len(common)
                    if len(matches) > 1:
                        cycle = (start, matches, -1)
                else:
                    cycle = (start, matches, 0)
                    buf, pos = buf[:start] + matches[0] + buf[pos:], start + len(matches[0])
            else:
                char = read_char(scr, key)
                buf, pos = buf[:pos] + char + buf[pos:], pos + len(char)
    finally:
        curses.curs_set(0)
        scr.timeout(-1)
        mouse_on()


# ── Frame: header band, panel titles, status bar ───────────────────────────────

def draw_header(scr, lines):
    """The header band: one [(text, attr)] list per row, from row 0. Every
    frame starts here, so the last one's areas go."""
    new_areas()
    w = scr.getmaxyx()[1]
    for y, segs in enumerate(lines):
        put(scr, y, 0, ' ' * w, curses.color_pair(CP_HEADER))
        put_segments(scr, y, 0, segs, w - 1)


def draw_frame(scr, top, panels, bottom=None):
    """The title row at top and the lines between panels, down to the status bar or row bottom.
    panels: [(x, title, focused)], left to right."""
    h, w = scr.getmaxyx()
    bottom = h - 1 if bottom is None else bottom
    line = curses.color_pair(CP_LINE)
    put(scr, top, 0, '─' * (w - 1), line)
    for x, _, _ in panels[1:]:
        put(scr, top, x - 1, '┬', line)
        for y in range(top + 1, bottom):
            put(scr, y, x - 1, '│', line)
    for x, title, focused in panels:
        attr = curses.color_pair(CP_TITLE_ON if focused else CP_TITLE) | curses.A_BOLD
        put(scr, top, x + 1, f' {title} ', attr)


MORE = ' ⋯ more '


def draw_status(scr, text, attr=None, keys=True):
    """The bottom row. keys: text names keys, which become buttons; else it is a message, and a
    tap puts it away. What doesn't fit is a tap on MORE away."""
    h, w = scr.getmaxyx()
    put(scr, h - 1, 0, pad(text, w - 1), curses.color_pair(CP_STATUS) if attr is None else attr)
    cut = cells(text.rstrip()) > w - 1
    if keys:
        hint_areas(h - 1, 0, text, w - 1)
    if cut and w > 2 * len(MORE):
        put(scr, h - 1, w - 1 - len(MORE), MORE, curses.color_pair(CP_HDR_HL) | curses.A_BOLD)
        area(h - 1, w - 1 - len(MORE), 1, len(MORE), lambda row, col: more(scr, text, keys))


def more(scr, text, keys=True):
    """All of a status text that didn't fit: its key when one is chosen, else TAPPED."""
    key = choose(scr, 'Keys' if keys else 'Message', text, keys)
    return TAPPED if key == 27 else key


def choose(scr, title, text, keys=True):
    """A box with text, wrapped, and a row to tap for each key it names. Returns the key pressed;
    TAPPED for a tap on anything else."""
    _, w = scr.getmaxyx()
    lines, buttons = [], {}
    for hint in hints(text) if keys else [Hint(0, 0, '', TAPPED, text.strip())]:
        if hint.name in '↑↓' and hint.name:
            continue                    # a tap on the row itself does that
        if hint.name and hint.label:
            buttons[len(lines)] = hint.key
            lines.append(f'{hint.name:<6}{hint.label}')
        elif not hint.name:
            lines += textwrap.wrap(hint.label, max(8, w - 7))
    key = popup(scr, title, lines, buttons)
    scr.touchwin()
    return key


def ask_key(scr, text):
    """Show text on the status row, highlighted, and return the key pressed. In a box if it doesn't fit."""
    if cells(text) > scr.getmaxyx()[1] - 1:
        return choose(scr, 'Choose', text)
    new_areas()
    draw_status(scr, text, curses.color_pair(CP_GRABBED) | curses.A_BOLD)
    scr.refresh()
    return read_key(scr)


def run_editor(scr, path, line=None):
    """Open path in $VISUAL or $EDITOR, at line if the editor is known to take +N. Returns
    (the editor's name, '' or why it couldn't run)."""
    cmd = shlex.split(os.environ.get('VISUAL') or os.environ.get('EDITOR') or 'vi') or ['vi']
    name = os.path.basename(cmd[0])
    if line and name in ('vi', 'vim', 'nvim', 'view', 'nano', 'emacs', 'micro', 'joe', 'ne', 'mcedit', 'kak'):
        cmd.append(f'+{line}')
    error = ''
    curses.endwin()
    try:
        subprocess.run([*cmd, str(path)])
    except OSError as e:
        error = f"can't run {name}: {e.strerror}"
    scr.refresh()
    scr.clear()
    return name, error


def scroll_to(cursor, scroll, height):
    """The scroll offset that keeps cursor within height rows."""
    if cursor < scroll:
        return cursor
    if cursor >= scroll + height:
        return cursor - height + 1
    return scroll


def run_curses(func, *args):
    """curses.wrapper with the locale set, Esc acting at once, the mouse on, and a quiet Ctrl-C."""
    locale.setlocale(locale.LC_ALL, '')
    os.environ.setdefault('ESCDELAY', '25')     # not after curses' 1 s wait

    def run(scr):
        mouse_on()
        func(scr, *args)
    try:
        curses.wrapper(run)
    except KeyboardInterrupt:
        pass


def popup(scr, title, lines, buttons=None):
    """Show lines in a box over the screen and return the key pressed. A tap gives the key of
    its line in buttons ({line number: key}), or by default a key the last line names; the wheel scrolls."""
    h, w = scr.getmaxyx()
    box_w = min(w, max(map(cells, [title, *lines])) + 6)
    box_h = min(h, len(lines) + 4)
    if box_w < 4 or box_h < 3:
        return ask_key(scr, title) if box_w >= 4 and cells(title) < w else read_key(scr)
    top, left = (h - box_h) // 2, (w - box_w) // 2
    win = curses.newwin(box_h, box_w, top, left)
    win.keypad(True)
    win.bkgd(' ', curses.color_pair(CP_BASE))
    line, room, first = curses.color_pair(CP_LINE), box_h - 3, 0

    def scroll(steps):
        nonlocal first
        first = max(0, min(first + steps, len(lines) - room))
    while True:
        win.erase()
        new_areas()
        for y in range(box_h):
            a, fill, b = '┌─┐' if y == 0 else '└─┘' if y == box_h - 1 else '│ │'
            put(win, y, 0, a + fill * (box_w - 2) + b, line)
        put(win, 0, 2, f' {title} ', curses.color_pair(CP_TITLE) | curses.A_BOLD, box_w - 3)
        area(0, 0, h, w, None, scroll)
        for y, text in enumerate(lines[first:first + room], 2):
            put(win, y, 3, clip(text, box_w - 4))
            if buttons is None and text is lines[-1]:
                hint_areas(top + y, left + 3, text, box_w - 4)
            elif buttons and first + y - 2 in buttons:
                area(top + y, left, 1, box_w, lambda row, col, key=buttons[first + y - 2]: key)
        win.refresh()
        before = first
        key = read_key(win)
        if key != TAPPED or first == before:
            return key

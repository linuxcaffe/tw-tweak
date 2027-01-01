"""The Themes tab: preview and select color themes, edit their colors and rule precedence,
and give a report a theme of its own (theme-wrap.py switches those around each tw call)."""

import argparse
import curses
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import tweak_clog
from tw_tui import (
    CP_ACTIVE, CP_BASE, CP_DIM, CP_GRABBED, CP_HDR_DIM, CP_HDR_HL, CP_HDR_WARN, CP_HEADER, CP_LINE, CP_SELECTED,
    CP_STATUS, CP_TITLE, CP_WARN, THEMES_RC, UI, Tab, Unavailable, _clean_pty, _parse_segments, _run_in_pty,
    addstr_ansi, area, ask_key, cells, draw_frame, draw_header, draw_status, get_taskrc, hint_areas, init_colors,
    line_edit, new_areas, pad, put, raw_line, rc_path, read_key, reset_ansi_pairs, run_editor, scroll_to,
    ui_mode_for, wrap_segments, write_raw)

THEME_SEARCH_PATHS = [
    Path.home() / '.task' / 'themes',
    Path('/usr/share/taskwarrior'),
    Path('/usr/local/share/taskwarrior'),
]


LEFT_W   = 32   # theme-list panel width
LEGEND_W = 44   # colors panel width, at most; it narrows to 32 before it hides
NAME_W   = 20   # colors panel: name column (without the "color." prefix)
MIN_PREVIEW_W = 36

USER_THEMES = Path.home() / '.task' / 'themes'
TASK_DIR    = Path.home() / '.task'
TW_CLOG     = TASK_DIR / 'scripts' / 'tw-clog'

_preview_cache = {}   # (str(theme_path), report, width, …) → [lines]


# ── Theme discovery ────────────────────────────────────────────────────────────

def find_themes(extra_dir=None):
    """Return sorted list of Path objects for all unique .theme files found."""
    search = list(THEME_SEARCH_PATHS)
    if extra_dir:
        search.insert(0, Path(extra_dir).expanduser())
    seen, result = set(), []
    for d in search:
        if not d.exists():
            continue
        for f in sorted(d.glob('*.theme')):
            if f.stem.endswith('.old'):
                continue
            if f.name not in seen:
                seen.add(f.name)
                result.append(f)
    return result


def get_valid_reports():
    """Return set of recognized task report names."""
    try:
        result = subprocess.run(
            ['task', 'rc.hooks=off', '_show'], capture_output=True, text=True, timeout=5
        )
        reports = set()
        for line in result.stdout.splitlines():
            m = re.match(r'^report\.([^.]+)\.', line)
            if m:
                reports.add(m.group(1))
        # calendar, ghistory.monthly… aren't report.* but take a theme too
        commands = subprocess.run(['task', 'rc.hooks=off', '_commands'],
                                  capture_output=True, text=True, timeout=5).stdout.split()
        aliases = subprocess.run(['task', 'rc.hooks=off', '_aliases'],
                                 capture_output=True, text=True, timeout=5).stdout.split()
        return reports | set(aliases) | {c for c in commands if not c.startswith('_')}
    except Exception:
        return set()


def get_active_theme(themes_rc, taskrc=None):
    """Return Path of the active (uncommented) theme include.

    Reads themes.rc if it exists, otherwise falls back to taskrc (legacy).
    """
    for src in filter(None, [themes_rc, taskrc]):
        try:
            for line in src.read_text().splitlines():
                m = re.match(r'^\s*include\s+(.+\.theme)\s*$', line)
                if m:
                    p = Path(m.group(1).strip()).expanduser()
                    if p.exists():
                        return p
        except Exception:
            pass
    return None


_rule_prec_cache = {}   # str(theme_path) → str

def get_rule_precedence(taskrc, theme_path):
    """Return rule.precedence.color for the given theme via task _show (cached)."""
    key = str(theme_path)
    if key in _rule_prec_cache:
        return _rule_prec_cache[key]
    tmp_rc = _make_preview_rc(taskrc, theme_path)
    try:
        env = os.environ.copy()
        env['TASKRC'] = tmp_rc
        result = subprocess.run(
            ['task', 'rc.hooks=off', '_show'],
            capture_output=True, text=True, env=env, timeout=5,
        )
        for line in result.stdout.splitlines():
            m = re.match(r'^rule\.precedence\.color=(.+)$', line)
            if m:
                val = m.group(1).strip()
                _rule_prec_cache[key] = val
                return val
    except Exception:
        pass
    finally:
        try:
            os.unlink(tmp_rc)
        except Exception:
            pass
    _rule_prec_cache[key] = ''
    return ''


def get_color_legend(taskrc, theme_path, cols):
    """Run 'task colors legend' via PTY with the theme loaded; return ANSI-coded lines (cached)."""
    key = ('legend', str(theme_path), cols)
    if key in _preview_cache:
        return _preview_cache[key]
    tmp_rc = _make_preview_rc(taskrc, theme_path)
    try:
        env = os.environ.copy()
        env['TASKRC'] = tmp_rc
        env['TERM']   = 'xterm-256color'
        raw = _run_in_pty(
            ['task', f'rc.defaultwidth={cols}', 'rc.color=on',
             'rc.hooks=off', 'colors', 'legend'],
            env=env, cols=cols, rows=80,
        )
        lines = _clean_pty(raw).splitlines()
        # drop the TASKRC override warning lines task emits
        lines = [l for l in lines if not re.match(r'^\x1b\[.*?TASKRC override', l)
                                  and not re.match(r'^\x1b\[.*?Configuration override', l)]
    except Exception as e:
        lines = [f'Error: {e}']
    finally:
        try:
            os.unlink(tmp_rc)
        except Exception:
            pass
    _preview_cache[key] = lines
    return lines


def ensure_themes_rc(themes_rc, taskrc, all_themes, active_theme):
    """Create themes.rc if it doesn't exist, and wire it into taskrc once.

    On first run:
      1. Write themes.rc listing all discovered themes (active one uncommented).
      2. In taskrc: comment out any bare theme includes, add `include themes.rc`.
    Subsequent runs: themes.rc already exists, nothing to do.
    """
    if themes_rc.exists():
        return

    themes_rc.parent.mkdir(parents=True, exist_ok=True)
    lines = ['# themes.rc — managed by tw-tweak\n',
             '# Uncomment exactly one line to activate that theme.\n']
    for path in all_themes:
        is_active = bool(active_theme and path.resolve() == active_theme.resolve())
        prefix = '' if is_active else '#'
        lines.append(f'{prefix}include {rc_path(path)}\n')
    themes_rc.write_text(''.join(lines))

    # Patch taskrc: comment out bare theme includes, inject themes.rc include
    try:
        rc_lines = taskrc.read_text().splitlines(keepends=True)
        new_rc = []
        injected = False
        for line in rc_lines:
            if re.match(r'\s*#?\s*include\s+\S+\.theme', line):
                stripped = line.rstrip('\n')
                if not stripped.lstrip().startswith('#'):
                    new_rc.append(f'#{stripped}\n')
                else:
                    new_rc.append(line)
                if not injected:
                    new_rc.append(f'include {rc_path(themes_rc)}\n')
                    injected = True
            else:
                new_rc.append(line)
        if not injected:
            new_rc.append(f'include {rc_path(themes_rc)}\n')
        taskrc.write_text(''.join(new_rc))
    except Exception:
        pass  # taskrc patch is best-effort; themes.rc still works if included manually


# ── Preview via pseudo-tty ─────────────────────────────────────────────────────

_THEME_LINE_RE = re.compile(
    r'\s*#?\s*include\s+\S+\.theme'       # direct .theme include (active or commented)
    r'|\s*include\s+\S+themes\.rc'        # themes.rc delegation line
)

_spec = importlib.util.spec_from_file_location('theme_wrap', Path(__file__).resolve().parent / 'theme-wrap.py')
theme_wrap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(theme_wrap)


def _make_preview_rc(taskrc, theme_path):
    """Write a temp TASKRC with theme_path as the only theme, wherever themes.rc is included from: any other
    left in would show through where theme_path sets nothing."""
    theme_wrap.THEMES_RC = THEMES_RC
    active = get_active_theme(THEMES_RC)
    text = theme_wrap.themed_taskrc(taskrc, theme_path)
    if text is None and active and active.resolve() == theme_path.resolve() \
            and theme_wrap.themed_taskrc(taskrc, Path('no.theme')):
        text = f'include {taskrc}\n'            # it is the default theme already
    if text is None:
        text = _swap_in_taskrc(taskrc, theme_path)
    tmp = tempfile.NamedTemporaryFile(mode='w', suffix='.taskrc', delete=False)
    tmp.write(text)
    tmp.close()
    return tmp.name


def _swap_in_taskrc(taskrc, theme_path):
    """The text of a taskrc that doesn't lead to themes.rc, its own theme includes replaced by theme_path."""
    lines = taskrc.read_text().splitlines(keepends=True)
    new_lines = []
    injected = False
    for line in lines:
        if _THEME_LINE_RE.match(line):
            if not injected:
                new_lines.append(f'include {theme_path}\n')
                injected = True
            # suppress all other theme-related includes
        else:
            new_lines.append(line)
    if not injected:
        new_lines.append(f'include {theme_path}\n')
    return ''.join(new_lines)


def get_preview(taskrc, theme_path, report, cols, rows=40, prec_override=None,
                clog=False, is_report=True, overrides=(), clog_rules=None):
    """Return list of output lines for the given theme/report (cached).

    prec_override: if set, passed as rc.rule.precedence.color= so a reorder shows
    without writing the file. clog: run the output through tw-clog, as tw would,
    with clog_rules (unsaved ones) instead of the file's.
    is_report: a report takes limit:page (task sizes it to the pty); a view like
    calendar takes no filter. overrides: more rc.<name>=<value> arguments, such as a
    report's unsaved settings.
    """
    key = (str(theme_path), report, cols, rows, prec_override or '', clog, tuple(overrides), clog_rules)
    if key in _preview_cache:
        return _preview_cache[key]

    tmp_rc = _make_preview_rc(taskrc, theme_path)
    try:
        env = os.environ.copy()
        env['TASKRC'] = tmp_rc
        env['TERM']   = 'xterm-256color'
        cmd = ['task']
        if prec_override:
            cmd.append(f'rc.rule.precedence.color={prec_override}')
        cmd += [f'rc.defaultwidth={cols}', 'rc.color=on', 'rc.hooks=off',
                'rc.verbose=label,blank', *overrides]
        if is_report:
            cmd.append('limit:page')
        cmd.append(report)
        raw = _run_in_pty(cmd, env=env, cols=cols, rows=max(5, rows))
        text = _clean_pty(raw)
        if clog and tw_clog_available():
            import json
            cenv = dict(os.environ, TW_REPORT=report, TW_TASK_ARGS=json.dumps([report]))
            try:
                text = tweak_clog.paint(TW_CLOG, TASK_DIR, text, clog_rules, cenv) or text
            except Exception:
                pass
        lines = text.splitlines()
    except Exception as e:
        lines = [f'Error: {e}']
    finally:
        try:
            os.unlink(tmp_rc)
        except Exception:
            pass

    _preview_cache[key] = lines
    return lines


# ── Per-report theme helpers ──────────────────────────────────────────────────

def _resolve_theme_stem(stem):
    """Resolve a theme stem (e.g. 'dark-256') to a Path, or None."""
    for d in THEME_SEARCH_PATHS:
        p = d / f'{stem}.theme'
        if p.exists():
            return p
    return None


def get_report_themes(themes_rc):
    """{report: theme stem} from the report.<name>.theme= lines of themes.rc."""
    result = {}
    try:
        for line in themes_rc.read_text().splitlines():
            m = re.match(r'^\s*report\.([^\s.=]+)\.theme\s*=\s*(\S+)', line)
            if m:
                result[m.group(1)] = m.group(2)
    except Exception:
        pass
    return result


def get_report_theme_path(themes_rc, report):
    """Return Path of the theme configured for report, or None."""
    try:
        for line in themes_rc.read_text().splitlines():
            m = re.match(rf'^\s*report\.{re.escape(report)}\.theme\s*=\s*(\S+)', line)
            if m:
                return _resolve_theme_stem(m.group(1))
    except Exception:
        pass
    return None


def set_report_theme(themes_rc, report, theme_path):
    """Write report.<report>.theme=<stem> into themes.rc preamble.

    Updates an existing line (active or commented), or inserts after
    the last report.*.theme= line, or before the first include line.
    """
    stem = theme_path.stem
    new_line = f'report.{report}.theme={stem}\n'
    key_re        = re.compile(rf'^\s*#?\s*report\.{re.escape(report)}\.theme\s*=', re.IGNORECASE)
    any_report_re = re.compile(r'^\s*#?\s*report\.[^\s.=]+\.theme\s*=')
    include_re    = re.compile(r'^\s*#?\s*include\s+\S+\.theme')

    try:
        lines = themes_rc.read_text().splitlines(keepends=True)
    except FileNotFoundError:
        lines = []

    # Replace existing line for this report (active or commented)
    for i, line in enumerate(lines):
        if key_re.match(line):
            lines[i] = new_line
            themes_rc.write_text(''.join(lines))
            return

    # Insert: after last report.*.theme= line, or before first include, or append
    last_report_idx   = None
    first_include_idx = None
    for i, line in enumerate(lines):
        if any_report_re.match(line):
            last_report_idx = i
        elif first_include_idx is None and include_re.match(line):
            first_include_idx = i

    if last_report_idx is not None:
        lines.insert(last_report_idx + 1, new_line)
    elif first_include_idx is not None:
        lines.insert(first_include_idx, new_line)
    else:
        lines.append(new_line)

    themes_rc.write_text(''.join(lines))


def unset_report_theme(themes_rc, report):
    """Remove the report.<report>.theme= line(s) from themes.rc (commented ones stay)."""
    key_re = re.compile(rf'^\s*report\.{re.escape(report)}\.theme\s*=')
    try:
        lines = themes_rc.read_text().splitlines(keepends=True)
    except FileNotFoundError:
        return
    themes_rc.write_text(''.join(l for l in lines if not key_re.match(l)))


# ── Apply theme (writes only to themes.rc) ────────────────────────────────────

def apply_theme(themes_rc, theme_path, all_themes):
    """Rewrite themes.rc with theme_path as the sole active include.

    Non-include lines (comments, report.*.theme= config) are preserved in place.
    The include block is rebuilt from all_themes at the position of the first
    include line found; if no include lines exist yet, appended at the end.
    """
    try:
        existing = themes_rc.read_text().splitlines(keepends=True)
    except FileNotFoundError:
        existing = []

    # Collect non-include lines to preserve, track where include block starts
    preamble = []
    first_include_idx = None
    for i, line in enumerate(existing):
        if re.match(r'\s*#?\s*include\s+\S+\.theme', line):
            if first_include_idx is None:
                first_include_idx = i
        else:
            if first_include_idx is None:
                preamble.append(line)
            # lines after the include block (trailing comments etc.) are dropped
            # to keep the file clean — only preamble is preserved

    include_lines = []
    for path in all_themes:
        is_active = path.resolve() == theme_path.resolve()
        prefix = '' if is_active else '#'
        include_lines.append(f'{prefix}include {rc_path(path)}\n')

    themes_rc.write_text(''.join(preamble + include_lines))



# ── Color picker helpers ───────────────────────────────────────────────────────

def _strip_ansi(text):
    return re.sub(r'\x1b\[[0-9;]*[mK]', '', text)


def _parse_color_value(value):
    """Split 'bold white on red' → ('bold white', 'red'). Handles on-only and fg-only."""
    m = re.match(r'^on\s+(.+)$', value.strip())
    if m:
        return '', m.group(1).strip()
    parts = re.split(r'\s+on\s+', value.strip(), maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return value.strip(), ''


def _rebuild_color_value(fg, bg):
    fg, bg = fg.strip(), bg.strip()
    if fg and bg:
        return f"{fg} on {bg}"
    return fg or (f"on {bg}" if bg else '')


def edit_theme_color(theme_path, color_name, new_value):
    """Rewrite color_name=new_value in the theme file. Returns (ok, message)."""
    if not os.access(theme_path, os.W_OK):
        return False, f"Read-only: {theme_path.name} — copy to ~/.task/themes/ to edit"
    try:
        lines = theme_path.read_text().splitlines(keepends=True)
    except Exception as e:
        return False, f"Cannot read: {e}"
    pat = re.compile(rf'^\s*#?\s*{re.escape(color_name)}\s*=')
    found = False
    new_lines = []
    for line in lines:
        if pat.match(line) and not found:
            new_lines.append(f"{color_name}={new_value}\n")
            found = True
        else:
            new_lines.append(line)
    if not found:
        new_lines.append(f"{color_name}={new_value}\n")
    try:
        theme_path.write_text(''.join(new_lines))
        return True, f"Updated: {color_name}={new_value}"
    except Exception as e:
        return False, f"Write failed: {e}"


_swatch_cache = {}   # cols → lines

def get_color_swatches(taskrc, theme_path, cols):
    """Run 'task colors' (full swatch table) via PTY. Cached by width."""
    if cols in _swatch_cache:
        return _swatch_cache[cols]
    tmp_rc = _make_preview_rc(taskrc, theme_path)
    try:
        env = os.environ.copy()
        env['TASKRC'] = tmp_rc
        env['TERM']   = 'xterm-256color'
        raw = _run_in_pty(
            ['task', f'rc.defaultwidth={cols}', 'rc.color=on', 'rc.hooks=off', 'colors'],
            env=env, cols=cols, rows=80,
        )
        lines = _clean_pty(raw).splitlines()
        lines = [l for l in lines
                 if not re.match(r'^\x1b\[.*?(?:TASKRC override|Configuration override)', l)]
    except Exception as e:
        lines = [f'Error: {e}']
    finally:
        try:
            os.unlink(tmp_rc)
        except Exception:
            pass
    _swatch_cache[cols] = lines
    return lines


_sample_cache = {}   # color value → (ansi sample line, error)

def color_sample(value):
    """How task draws value, from 'task color <value>': (ansi line, None) or (None, error)."""
    if value in _sample_cache:
        return _sample_cache[value]
    result = (None, '')
    if value.strip():
        try:
            env = dict(os.environ, TERM='xterm-256color')
            raw = _run_in_pty(['task', 'rc.color=on', 'rc.hooks=off', 'rc.verbose=nothing',
                               'color'] + value.split(), env=env, cols=100, rows=40)
            lines = _clean_pty(raw).splitlines()
            if 'Your sample:' in [_strip_ansi(l).strip() for l in lines]:
                i = [_strip_ansi(l).strip() for l in lines].index('Your sample:')
                sample = next((l for l in lines[i + 1:] if _strip_ansi(l).strip()), '')
                result = (sample.strip(' '), None)
            else:
                err = next((_strip_ansi(l).strip() for l in lines
                            if _strip_ansi(l).strip() and 'override' not in l), 'not a color')
                result = (None, err)
        except Exception as e:
            result = (None, str(e))
    _sample_cache[value] = result
    return result


def color_at(line, col):
    """The number of the background color at a column of an ANSI line, or None."""
    for text, _, bg, _ in _parse_segments(line):
        if col < cells(text):
            return bg if bg >= 0 else None
        col -= cells(text)
    return None


def color_picker_popup(stdscr, taskrc, theme_path, color_name, current_value):
    """
    Popup editor for a single theme color entry.
    Shows 'task colors' swatch as scrollable reference, and the value as task draws it.
    Two input fields: fg / bg (Tab to switch).
    Returns new value string, or None if cancelled.

    The swatch and the sample are written as raw ANSI over the window: the swatch has
    256 backgrounds, more color pairs than curses attributes can name.
    """
    h, w = stdscr.getmaxyx()
    inner_w = min(w - 4, 82)
    swatch_lines = get_color_swatches(taskrc, theme_path, inner_w)
    # rows: border, swatch, blank, fg, bg, blank, sample, blank, hint, border
    pop_h = min(h - 2, len(swatch_lines) + 9)
    pop_w = inner_w + 2
    pop_y = max(0, (h - pop_h) // 2)
    pop_x = max(0, (w - pop_w) // 2)
    swatch_h = max(1, pop_h - 9)

    fg_input, bg_input = _parse_color_value(current_value)
    swatch_scroll = 0
    focus = 0   # 0=fg, 1=bg

    def scroll(steps):
        nonlocal swatch_scroll
        swatch_scroll = max(0, min(max(0, len(swatch_lines) - swatch_h), swatch_scroll + steps))

    def swatch_color(row, col):
        """Put the color that was tapped in the field being edited."""
        nonlocal fg_input, bg_input
        i = row + swatch_scroll
        number = color_at(swatch_lines[i], col) if i < len(swatch_lines) else None
        if number is not None:
            fg_input, bg_input = (fg_input, f'color{number}') if focus else (f'color{number}', bg_input)

    def set_focus(row, col):
        nonlocal focus
        focus = row

    win = curses.newwin(pop_h, pop_w, pop_y, pop_x)
    win.keypad(True)
    win.bkgd(' ', curses.color_pair(CP_BASE))
    dim = curses.color_pair(CP_DIM)

    while True:
        win.erase()
        line = curses.color_pair(CP_LINE)
        put(win, 0, 0, '┌' + '─' * inner_w + '┐', line)
        for y in range(1, pop_h - 1):
            put(win, y, 0, '│', line)
            put(win, y, pop_w - 1, '│', line)
        try:
            win.addstr(pop_h - 1, 0, '└' + '─' * inner_w + '┘', line)
        except curses.error:
            pass    # the bottom-right cell raises, but is written
        title = f' {color_name} '
        put(win, 0, max(1, (pop_w - len(title)) // 2), title,
            curses.A_BOLD | curses.color_pair(CP_TITLE))

        base = 1 + swatch_h + 1
        for row, label, text, on in ((base, 'fg ', fg_input, focus == 0),
                                     (base + 1, 'bg ', bg_input, focus == 1)):
            put(win, row, 2, label, dim)
            attr = curses.color_pair(CP_SELECTED) if on else curses.color_pair(CP_BASE) | curses.A_UNDERLINE
            put(win, row, 5, (text + ' ').ljust(inner_w - 6), attr, inner_w - 6)
        value = _rebuild_color_value(fg_input, bg_input)
        sample, err = color_sample(value)
        put(win, base + 3, 2, 'as task draws it ', dim)
        if err:
            put(win, base + 3, 19, err, curses.color_pair(CP_WARN), inner_w - 19)
        elif not value:
            put(win, base + 3, 19, '(no color)', dim)
        hint = ' Tab fg/bg   ↑↓ scroll   Enter apply   Esc cancel'
        put(win, pop_h - 2, 1, hint.ljust(inner_w), curses.color_pair(CP_STATUS), inner_w)
        new_areas()
        area(pop_y + 1, pop_x + 1, swatch_h, inner_w, swatch_color, scroll)
        area(pop_y + base, pop_x + 1, 2, inner_w, set_focus)
        hint_areas(pop_y + pop_h - 2, pop_x + 1, hint, inner_w)
        win.refresh()

        # raw ANSI over the window: the swatch, then the sample
        for i in range(swatch_h):
            src_i = i + swatch_scroll
            line = swatch_lines[src_i] if src_i < len(swatch_lines) else ''
            write_raw(pop_y + 1 + i, pop_x + 1, raw_line(line, inner_w))
        if sample:
            write_raw(pop_y + base + 3, pop_x + 19, raw_line(f' {sample} ', inner_w - 19))

        key = read_key(win)
        if key == 27:
            return None
        elif key in (10, 13):
            return value
        elif key == ord('\t'):
            focus = 1 - focus
        elif key == curses.KEY_UP:
            scroll(-1)
        elif key == curses.KEY_DOWN:
            scroll(1)
        elif key in (curses.KEY_BACKSPACE, 127, 8):
            if focus == 0:
                fg_input = fg_input[:-1]
            else:
                bg_input = bg_input[:-1]
        elif 32 <= key <= 126:
            if focus == 0:
                fg_input += chr(key)
            else:
                bg_input += chr(key)


# ── Colors model: the legend, grouped by rule.precedence.color ─────────────────
#
# How Taskwarrior 2.6 colors a task (src/rules.cpp): every color.* key is a
# candidate; each name in rule.precedence.color becomes "color.<name>" and picks
# up the exact key if there is one, else every key that starts with it (so "tag."
# is all color.tag.*). Rules are applied from the bottom of that list up, so the
# first name wins: with rule.color.merge on, the lower ones blend in underneath
# (fg/bg replaced, bold/underline/inverse added); off, the top match alone shows.
# Only the names below color a task at all; anything else in the list does nothing.

RULE_EXACT = {'color.' + n for n in (
    'blocked', 'blocking', 'tagged', 'active', 'scheduled', 'until', 'project.none',
    'tag.none', 'due', 'due.today', 'overdue', 'recurring', 'completed', 'deleted')}
RULE_FAMILIES = ('color.tag.', 'color.project.', 'color.keyword.', 'color.uda.')


def is_rule_color(name):
    """True if Taskwarrior 2.6 colors tasks with this color.* key (when it's in precedence)."""
    return name in RULE_EXACT or name.startswith(RULE_FAMILIES)


def get_color_entries(taskrc, theme_path):
    """{color.name: (ansi_prefix, value)} from 'task colors legend' (cached)."""
    key = ('entries', str(theme_path))
    if key in _preview_cache:
        return _preview_cache[key]
    entries, cur = {}, None
    for line in get_color_legend(taskrc, theme_path, 120):
        text = _strip_ansi(line)
        m = re.match(r'^(color\.\S+)\s*(.*?)\s*$', text)
        if m:
            cur = m.group(1)
            prefix = re.match(r'^((?:\x1b\[[0-9;]*m)*)', line).group(1)
            entries[cur] = [prefix, m.group(2)]
        elif cur and text.strip():
            # task wraps the definition column: "rgb341 on" / "gray3"
            entries[cur][1] = (entries[cur][1] + ' ' + text.strip()).strip()
    entries = {k: tuple(v) for k, v in entries.items()}
    _preview_cache[key] = entries
    return entries


def get_color_merge(taskrc, theme_path):
    """rule.color.merge as the theme leaves it (True/False)."""
    key = ('merge', str(theme_path))
    if key in _preview_cache:
        return _preview_cache[key]
    val = True
    tmp_rc = _make_preview_rc(taskrc, theme_path)
    try:
        env = dict(os.environ, TASKRC=tmp_rc)
        out = subprocess.run(['task', 'rc.hooks=off', '_get', 'rc.rule.color.merge'],
                             capture_output=True, text=True, env=env, timeout=5).stdout.strip()
        val = out.lower() not in ('0', 'no', 'off', 'false')
    except Exception:
        pass
    finally:
        try:
            os.unlink(tmp_rc)
        except Exception:
            pass
    _preview_cache[key] = val
    return val


def build_color_rows(entries, tokens):
    """Rows for the colors panel.

    ('section', None, title, False)          a heading, not selectable
    ('member', group, name, first)           a color in precedence group <group>
    ('empty', group, token, True)            a precedence name that matches no color
    ('unranked', None, name, True)           a task color not in precedence: no effect
    ('other', None, name, True)              report and interface colors (not rules)
    """
    names = sorted(entries)
    rows, covered = [('section', None, 'precedence: the first match wins', False)], set()
    for gi, tok in enumerate(tokens):
        full = 'color.' + tok
        members = [full] if full in entries else [n for n in names if n.startswith(full)]
        if not members:
            rows.append(('empty', gi, tok, True))
        for k, n in enumerate(members):
            rows.append(('member', gi, n, k == 0))
            covered.add(n)
    unranked = [n for n in names if n not in covered and is_rule_color(n)]
    others   = [n for n in names if n not in covered and not is_rule_color(n)]
    if unranked:
        rows.append(('section', None, 'not in precedence: no effect', False))
        rows += [('unranked', None, n, True) for n in unranked]
    if others:
        rows.append(('section', None, 'reports and interface', False))
        rows += [('other', None, n, True) for n in others]
    return rows


def tw_clog_available():
    return TW_CLOG.exists() and os.access(TW_CLOG, os.X_OK)


def get_report_names():
    """(report names, colored built-in views that take no filter, every name task knows).
    The first two are what [ and ] cycle through; the last checks report.<name>.theme lines."""
    reports, commands, aliases = set(), set(), set()
    try:
        def ask(*args):
            return subprocess.run(['task', 'rc.hooks=off'] + list(args),
                                  capture_output=True, text=True, timeout=5).stdout
        reports = {m.group(1) for m in re.finditer(r'^report\.([^.\s]+)\.columns=', ask('_show'), re.M)}
        commands = set(ask('_commands').split())
        aliases = set(ask('_aliases').split())
    except Exception:
        pass
    views = [v for v in ('calendar', 'summary', 'projects', 'tags', 'ghistory.monthly',
                         'history.monthly', 'burndown.daily', 'timesheet') if v in commands]
    return sorted(reports), views, reports | commands | aliases


# ── The app ────────────────────────────────────────────────────────────────────

KEY_SHIFT_UP   = {curses.KEY_SR, ord('K')}
KEY_SHIFT_DOWN = {curses.KEY_SF, ord('J')}


class App(Tab):
    def __init__(self, stdscr, themes, themes_rc, taskrc, report):
        self.scr        = stdscr
        self.themes     = themes
        self.themes_rc  = themes_rc
        self.taskrc     = taskrc
        self.report     = report
        self.reports, self.views, self.known = get_report_names()
        self.focus      = 'themes'            # or 'colors'
        self.show_colors = True
        self.clog       = tw_clog_available()
        self.clogs = tweak_clog.Rules(TASK_DIR)   # clog.rules, unsaved changes and all
        self.unsaved    = {}                  # str(theme path) → [precedence tokens], unsaved
        self.cursor     = 0
        self.scroll     = 0
        self.crow       = 1                   # colors panel cursor (row index)
        self.cscroll    = 0
        self.moved      = False               # the group under the cursor just moved
        self.message    = ''
        self.mode       = None
        self.tabs       = []
        self.reload()
        self.follow_report()

    # ── state ──────────────────────────────────────────────────────────────────

    @property
    def pending(self):
        return [*self.unsaved, *(['clog.rules'] if self.clogs.changed else [])]

    def theme(self):
        return self.themes[self.cursor]

    def reload(self):
        """Reread themes.rc: the default theme and the report.<name>.theme bindings."""
        self.default = get_active_theme(self.themes_rc, self.taskrc)
        self.bound   = get_report_themes(self.themes_rc)

    @staticmethod
    def same(a, b):
        return bool(a and b and a.resolve() == b.resolve())

    def is_default(self, path):
        return self.same(path, self.default)

    def report_theme(self, report=None):
        """(path, bound): the theme tw shows report in, and whether report.<name>.theme says so."""
        stem = self.bound.get(report or self.report)
        if stem:
            return _resolve_theme_stem(stem), True
        return self.default, False

    def follow_report(self):
        """Put the cursor on the theme tw shows the current report in."""
        path, _ = self.report_theme()
        for i, p in enumerate(self.themes):
            if self.same(p, path):
                self.cursor = i
                return

    def saved_tokens(self, path=None):
        prec = get_rule_precedence(self.taskrc, path or self.theme())
        return [t.strip() for t in prec.split(',') if t.strip()]

    def tokens(self):
        return self.unsaved.get(str(self.theme()), self.saved_tokens())

    def set_tokens(self, tokens):
        key = str(self.theme())
        if tokens == self.saved_tokens():
            self.unsaved.pop(key, None)
        else:
            self.unsaved[key] = tokens

    def entries(self):
        return get_color_entries(self.taskrc, self.theme())

    def rows(self):
        return build_color_rows(self.entries(), self.tokens()) + self.clog_rows()

    def clog_rows(self):
        """clog's rules for this report, below the theme's colors as they go on top of them:
        ('clog', None, Rule, True), and ('noclog', None, text, True) when there are none."""
        if not tw_clog_available():
            return []
        sections, where = tweak_clog.report_sections(TASK_DIR, self.report)
        if sections is None:
            return [('section', None, f'clog: off for {self.report} ({where})', False)]
        rows, rules = [('section', None, 'clog, on top of any theme', False)], self.clogs.rules()
        for section in dict.fromkeys(sections):
            mine = [r for r in rules if r.section == section]
            if mine and section != 'default':
                rows.append(('section', None, f'clog: only {section}', False))
            rows += [('clog', None, r, True) for r in mine]
        if not any(r[0] == 'clog' for r in rows):
            rows.append(('noclog', None, 'no rules: a adds one', True))
        rows += [('section', None, f'clog also reads {name}', False) for name in self.clogs.includes()]
        return rows

    def clog_rule(self):
        """The clog rule under the cursor in the colors panel, or None."""
        rows = self.rows()
        row = rows[min(self.crow, len(rows) - 1)]
        return row[2] if self.focus == 'colors' and row[0] == 'clog' else None

    def prec_override(self):
        toks = self.unsaved.get(str(self.theme()))
        return ','.join(toks) if toks is not None else None

    def clear_caches(self):
        _preview_cache.clear()
        _rule_prec_cache.clear()
        _swatch_cache.clear()

    # ── layout ─────────────────────────────────────────────────────────────────

    def layout(self, h, w, header_h):
        top     = header_h                    # panel title row
        body_y  = top + 1
        body_h  = max(1, h - body_y - 1)
        col_w   = min(LEGEND_W, max(32, w - LEFT_W - 2 - 60))
        fits    = w - LEFT_W - 2 - col_w >= MIN_PREVIEW_W
        colors  = self.show_colors and fits
        prev_x  = LEFT_W + 1
        prev_w  = w - prev_x - (col_w + 1 if colors else 0)
        col_x   = w - col_w if colors else None
        return dict(top=top, body_y=body_y, body_h=body_h, prev_x=prev_x,
                    prev_w=max(1, prev_w), colors=colors, col_x=col_x, col_w=col_w,
                    fits=fits)

    # ── header panel ───────────────────────────────────────────────────────────

    def header_lines(self, w):
        H, D, HL, WN = (curses.color_pair(c) for c in (CP_HEADER, CP_HDR_DIM, CP_HDR_HL, CP_HDR_WARN))
        B = curses.A_BOLD
        theme = self.theme()
        lines = list(self.tabs)

        # 1: where you are: the report, the theme tw shows it in, the theme you're on
        shown, bound = self.report_theme()
        left = [(' tw ', D), (self.report, H | B),
                (' → ', D), (shown.stem if shown else '(none)', H),
                (' ◆ report theme' if bound else ' ● default theme', D),
                ('  │ ', D), (theme.stem, H | B),
                (' in use' if self.same(theme, shown) else ' preview', D),
                (f'  {self.cursor + 1}/{len(self.themes)}', D)]
        merge = get_color_merge(self.taskrc, theme)
        right = [(f'ui {UI["mode"]}', D),
                 ('  merge ', D), ('on' if merge else 'off', H),
                 ('  clog ', D), (('on' if self.clog else 'off') if tw_clog_available() else 'n/a', H), (' ', D)]
        rlen = sum(len(t) for t, _ in right)
        llen = sum(len(t) for t, _ in left)
        lines.append(left + [(' ' * max(1, w - llen - rlen), H)] + right
                     if llen + rlen < w else left)

        # 2–3: rule.precedence.color, the selected group highlighted
        toks = self.tokens()
        rows = self.rows()
        sel_group = None
        if 0 <= self.crow < len(rows) and rows[self.crow][0] in ('member', 'empty'):
            sel_group = rows[self.crow][1]
        segs = [(' rule.precedence.color=', D)]
        for i, t in enumerate(toks):
            attr = (HL | B) if i == sel_group else H
            segs.append((t, attr))
            if i < len(toks) - 1:
                segs.append((',', D))
        if str(theme) in self.unsaved:
            segs.append(('  ✱ unsaved: w write, u undo', WN | B))
        if self.clogs.changed:
            segs.append(('  ✱ clog.rules unsaved', WN | B))
        lines += wrap_segments(segs, w - 1, indent=len(segs[0][0]))[:3]

        # 4: the report themes, this report's first; ✗ a theme not found, ? a name task doesn't know
        rt = self.bound
        if rt:
            segs = [(' report themes ', D)]
            problems = set()
            for name in sorted(rt, key=lambda r: (r != self.report, r)):
                attr = (H | B) if name == self.report else H
                if self.known and name not in self.known:
                    segs.append((f' {name}?', WN | B))
                    problems.add('? task has no report or command of that name')
                else:
                    segs.append((f' {name}', attr))
                if _resolve_theme_stem(rt[name]) is None:
                    segs.append((f'={rt[name]}✗', WN | B))
                    problems.add('✗ theme not found')
                else:
                    segs.append((f'={rt[name]}', D))
            for p in sorted(problems):
                segs.append((f'   {p}', WN))
            lines += wrap_segments(segs, w - 1, indent=len(segs[0][0]))[:2]
        return lines

    # ── drawing ────────────────────────────────────────────────────────────────

    def apply_mode(self):
        mode = ui_mode_for(self.theme())
        if mode != self.mode:
            init_colors(mode)
            self.mode = mode
            self.scr.bkgd(' ', curses.color_pair(CP_BASE))
            self.scr.clear()

    def draw(self):
        self.apply_mode()
        scr = self.scr
        h, w = scr.getmaxyx()
        scr.erase()
        reset_ansi_pairs()
        hdr = self.header_lines(w)
        L = self.layout(h, w, len(hdr))

        draw_header(scr, hdr)

        # panel title row: ─ Themes ─┬─ Preview ─┬─ Colors ─
        clog = ' · clog' if self.clog and tw_clog_available() else ''
        hidden = '' if L['colors'] or not self.show_colors else \
            f' · colors need {LEFT_W + 2 + 32 + MIN_PREVIEW_W} columns'
        panels = [(0, 'Themes', self.focus == 'themes'),
                  (L['prev_x'], f'Preview · {self.report}{clog}{hidden}', False)]
        if L['colors']:
            panels.append((L['col_x'], 'Colors by precedence', self.focus == 'colors'))
        draw_frame(scr, L['top'], panels)

        self.draw_themes(L)
        self.draw_preview(L)
        if L['colors']:
            self.draw_colors(L)
        self.draw_status(h, w, L)
        scr.refresh()

    def draw_themes(self, L):
        body_y, body_h = L['body_y'], L['body_h']
        self.scroll = scroll_to(self.cursor, self.scroll, body_h)
        area(body_y, 0, body_h, LEFT_W, lambda row, col: self.point('themes', self.scroll + row),
             lambda steps: self.roll(steps, 'themes'))
        shown, _ = self.report_theme()
        users = {}                                  # theme stem → reports bound to it
        for rep, stem in self.bound.items():
            users.setdefault(stem, []).append(rep)
        for i in range(self.scroll, min(len(self.themes), self.scroll + body_h)):
            path = self.themes[i]
            y = body_y + i - self.scroll
            d = '●' if self.is_default(path) else ' '
            r = '◆' if self.bound.get(self.report) == path.stem else ' '
            p = '✱' if str(path) in self.unsaved else ' '
            label = f'{d}{r}{p}{path.stem}'
            note = ','.join(sorted(users.get(path.stem, [])))
            room = LEFT_W - len(label) - 2
            if note and room >= 3:
                note = note if len(note) <= room else note[:room - 1] + '…'
            else:
                note = ''
            if i == self.cursor:
                attr = curses.color_pair(CP_SELECTED if self.focus == 'themes' else CP_TITLE) | curses.A_BOLD
                if self.focus != 'themes':
                    attr |= curses.A_REVERSE
                note_attr = attr
            else:
                if self.same(path, shown):
                    attr = curses.color_pair(CP_ACTIVE) | curses.A_BOLD
                elif self.is_default(path) or r == '◆':
                    attr = curses.color_pair(CP_ACTIVE)
                else:
                    attr = None
                note_attr = curses.color_pair(CP_DIM)
            put(self.scr, y, 0, label.ljust(LEFT_W), attr, LEFT_W)
            if note:
                put(self.scr, y, LEFT_W - len(note) - 1, note, note_attr)

    def preview_lines(self, L):
        return get_preview(self.taskrc, self.theme(), self.report, L['prev_w'] - 1,
                           rows=L['body_h'], prec_override=self.prec_override(),
                           clog=self.clog, is_report=self.report not in self.views,
                           clog_rules=self.clogs.text if self.clogs.changed else None)

    def draw_preview(self, L):
        for i, line in enumerate(self.preview_lines(L)[:L['body_h']]):
            addstr_ansi(self.scr, L['body_y'] + i, L['prev_x'], line, L['prev_w'] - 1)

    def draw_colors(self, L):
        scr, x0, W = self.scr, L['col_x'], L['col_w']
        body_y, body_h = L['body_y'], L['body_h']
        rows, entries = self.rows(), self.entries()
        self.crow = min(max(self.crow, 0), len(rows) - 1)
        if rows[self.crow][0] == 'section':
            self.crow = self._next_row(rows, self.crow, +1)
        if self.crow < self.cscroll + 1:
            self.cscroll = max(0, self.crow - 1)     # keep a heading above the cursor in view
        elif self.crow >= self.cscroll + body_h:
            self.cscroll = self.crow - body_h + 1
        area(body_y, x0, body_h, W, lambda row, col: self.point('colors', self.cscroll + row),
             lambda steps: self.roll(steps, 'colors'))
        cur = rows[self.crow]
        sel_group = cur[1] if cur[0] in ('member', 'empty') else None
        focused = self.focus == 'colors'
        dim  = curses.color_pair(CP_DIM)
        warn = curses.color_pair(CP_WARN)

        for i in range(self.cscroll, min(len(rows), self.cscroll + body_h)):
            row = rows[i]
            y = body_y + i - self.cscroll
            kind = row[0]
            if kind == 'section':
                text = f'── {row[2]} '
                put(scr, y, x0, text.ljust(W, '─'), curses.color_pair(CP_TITLE) | curses.A_BOLD, W)
                continue
            # column 0: cursor / group marker
            in_group = sel_group is not None and row[1] == sel_group
            if i == self.crow:
                put(scr, y, x0, '▶', curses.color_pair(CP_GRABBED if self.moved else CP_SELECTED)
                    | curses.A_BOLD if focused else curses.color_pair(CP_TITLE))
            elif in_group:
                put(scr, y, x0, '┃', curses.color_pair(CP_GRABBED if self.moved else CP_TITLE))
            # columns 1-3: rank
            if kind in ('member', 'empty') and row[3]:
                rattr = curses.color_pair(CP_TITLE) | curses.A_BOLD if in_group else dim
                put(scr, y, x0 + 1, f'{row[1] + 1:>2}', rattr)
            nx = x0 + 4
            if kind == 'empty':
                put(scr, y, nx, row[2].ljust(NAME_W)[:NAME_W], dim)
                put(scr, y, nx + NAME_W + 1, 'matches no color', warn, W - NAME_W - 5)
                continue
            if kind == 'noclog':
                put(scr, y, nx, row[2], dim, W - 4)
                continue
            if kind == 'clog':
                self.draw_clog_rule(row[2], y, x0, W)
                continue
            name = row[2]
            prefix, value = entries.get(name, ('', ''))
            short = name[len('color.'):]
            if prefix and value:
                addstr_ansi(scr, y, nx, prefix + short.ljust(NAME_W)[:NAME_W] + '\x1b[0m', NAME_W)
            else:
                put(scr, y, nx, short.ljust(NAME_W)[:NAME_W], dim)
            vx, vw = nx + NAME_W + 1, W - NAME_W - 5
            if kind == 'member' and not is_rule_color(name):
                put(scr, y, vx, '✗ not a rule', warn, vw)
            elif not value:
                put(scr, y, vx, '–', dim, vw)
            else:
                put(scr, y, vx, value, dim, vw)

    def draw_clog_rule(self, rule, y, x0, W):
        """● or ○, the pattern in its color, the color, and what it does when not just the match."""
        scr, dim, nx = self.scr, curses.color_pair(CP_DIM), x0 + 4
        put(scr, y, x0 + 2, '●' if rule.on else '○', curses.color_pair(CP_ACTIVE) if rule.on else dim)
        text = pad(rule.pattern, NAME_W)
        sample, _ = color_sample(rule.color) if rule.on and rule.color else ('', '')
        prefix = re.match(r'(?:\x1b\[[0-9;]*m)*', sample or '').group()
        if prefix:
            addstr_ansi(scr, y, nx, prefix + text + '\x1b[0m', NAME_W)
        else:
            put(scr, y, nx, text, dim if not rule.on else None)
        says = ' '.join(t for t in (tweak_clog.SAYS.get(rule.action, 'no action'), rule.color) if t)
        put(scr, y, nx + NAME_W + 1, says, dim, W - NAME_W - 5)

    def draw_status(self, h, w, L):
        if self.message:
            bar = '  ' + self.message
        elif self.clog_rule() and L['colors']:
            bar = ('  Enter color  = pattern  m match/line/hide  Space on/off  s every report/this one  '
                   'a add  x remove  J/K order: the last wins  E in $EDITOR  w write  u undo')
        elif self.focus == 'colors' and L['colors']:
            bar = ('  ↑↓ colors  J/K move rank  x drop  p edit precedence  E in $EDITOR  '
                   'Enter edit color  w write  u undo  Tab themes  q quit')
        else:
            bar = (f'  ↑↓ jk themes  Enter default theme  b/B bind/unbind {self.report}  '
                   f': type a report  [ ] report  p precedence  Tab colors  a clog rule  '
                   'l show/hide colors  c clog on/off  e edit theme  E edit its precedence  r refresh  q quit')
        draw_status(self.scr, bar, keys=not self.message)

    # ── colors panel navigation and precedence moves ───────────────────────────

    @staticmethod
    def _next_row(rows, i, step):
        j = i + step
        while 0 <= j < len(rows):
            if rows[j][0] != 'section':
                return j
            j += step
        return i

    def point(self, panel, i):
        """Put the cursor on row i of a panel; False if that is a heading, or nothing."""
        self.focus, self.moved = panel, False
        if panel == 'themes':
            if i >= len(self.themes):
                return False
            self.cursor = i
            return True
        rows = self.rows()
        if i >= len(rows) or rows[i][0] == 'section':
            return False
        self.crow = i
        return True

    def roll(self, steps, focus=None):
        """In one go: on the way, every theme would be read."""
        if focus == 'themes':
            self.point('themes', max(0, min(len(self.themes) - 1, self.cursor + steps)))
        else:
            super().roll(steps, focus)

    def _goto(self, pred):
        for i, r in enumerate(self.rows()):
            if pred(r):
                self.crow = i
                return

    def move_group(self, delta):
        rows = self.rows()
        row = rows[self.crow]
        if row[0] == 'clog':
            self.move_clog_rule(rows, delta)
            return
        toks = list(self.tokens())
        if row[0] in ('member', 'empty'):
            gi, ni = row[1], row[1] + delta
            if ni < 0:
                self.message = f"{toks[gi]} is already first: it wins over every other rule"
                return
            if ni >= len(toks):
                self.message = f"{toks[gi]} is already last; x drops it from precedence"
                return
            toks[gi], toks[ni] = toks[ni], toks[gi]
            self.set_tokens(toks)
            self._goto(lambda r: r[0] in ('member', 'empty') and r[1] == ni)
            self.moved = True
            self.message = f"{toks[ni]} now {ni + 1} of {len(toks)}" + \
                           (f", above {toks[ni + 1]}" if ni + 1 < len(toks) else ', last')
        elif row[0] == 'unranked' and delta < 0:
            tok = row[2][len('color.'):]
            toks.append(tok)
            self.set_tokens(toks)
            self._goto(lambda r: r[0] in ('member', 'empty') and r[1] == len(toks) - 1)
            self.moved = True
            self.message = f"added {tok} at the bottom of precedence: its color now applies"
        elif row[0] == 'noclog':
            self.message = "no clog rule to move: a adds one"
        elif row[0] == 'other':
            self.message = f"{row[2]} colors reports and the interface, not tasks: it has no rank"
        else:
            self.message = "⇧↑ on a color not in precedence adds it at the bottom"

    def drop_group(self):
        row = self.rows()[self.crow]
        if row[0] not in ('member', 'empty'):
            self.message = "x drops a precedence name; this one isn't in the list"
            return
        toks = list(self.tokens())
        tok = toks.pop(row[1])
        self.set_tokens(toks)
        if row[0] == 'member':
            self._goto(lambda r: r[2] == row[2])
        self.message = f"dropped {tok}: its colors no longer apply (u undo)"

    # ── clog's rules ───────────────────────────────────────────────────────────

    def to_clog_rule(self, line_no):
        self._goto(lambda r: r[0] == 'clog' and r[2].line_no == line_no)

    def move_clog_rule(self, rows, delta):
        rule, to = rows[self.crow][2], self.crow + delta
        other = rows[to] if 0 <= to < len(rows) else ('', None, None)
        if other[0] != 'clog' or other[2].section != rule.section:
            self.message = f"{rule.pattern} is already {'first' if delta < 0 else 'last'} in {rule.section}"
            return
        self.clogs.swap(rule, other[2])
        self.crow, self.moved = to, True
        self.message = "later rules go on top of earlier ones"

    def change_clog_rule(self, rule, **changes):
        why = tweak_clog.problem(rule.line(**changes))
        if why:
            self.message = f"not changed: {why}"
        else:
            self.clogs.set(rule, **changes)
            self.to_clog_rule(rule.line_no)

    def color_clog_rule(self, rule):
        if rule.action in ('suppress', 'blank'):
            self.message = "this rule has no color: m makes it color the match or the line"
            return
        color = color_picker_popup(self.scr, self.taskrc, self.theme(), rule.pattern, rule.color)
        self.scr.clear()
        if color is not None and color != rule.color:
            self.change_clog_rule(rule, color=color)

    def cycle_clog_action(self, rule):
        actions = ('match', 'line', 'suppress')
        action = actions[(actions.index(rule.action) + 1) % 3] if rule.action in actions else 'match'
        self.change_clog_rule(rule, action=action, color=rule.color or 'bold')
        if not self.message:
            self.message = {'match': 'colors the text that matches', 'line': 'colors the whole line',
                            'suppress': "hides the line; task still counts it"}[action]

    def move_clog_section(self, rule):
        """s: from every report to this one's own section, and back."""
        sections = list(dict.fromkeys(tweak_clog.report_sections(TASK_DIR, self.report)[0]))
        section = sections[(sections.index(rule.section) + 1) % len(sections)]
        self.change_clog_rule(rule, section=section)
        self.message = self.message or ("for every report" if section == 'default' else f"only for section {section}")

    def ask_pattern(self, prompt, initial, line_for):
        """A clog pattern typed on the status row, or None; the preview shows line_for(rules, pattern)
        while typing."""
        rules, before = self.clogs, (self.clogs.text, list(self.clogs.undo))

        def back():
            rules.text, rules.undo = before[0], list(before[1])

        def idle(text):
            back()
            if text.strip() and not tweak_clog.problem(tweak_clog.new_line('x', tweak_clog.quoted(text), 'red', 'match')):
                line_for(tweak_clog.quoted(text))
            self.draw()
        text = line_edit(self.scr, self.scr.getmaxyx()[0] - 1, prompt, initial, on_idle=idle)
        back()
        if not (text or '').strip():
            self.message = "not changed"
            return None
        pattern = tweak_clog.quoted(text)
        why = tweak_clog.problem(tweak_clog.new_line('x', pattern, 'red', 'match'))
        if why:
            self.message = f"not changed: {why}"
            return None
        return pattern

    def edit_clog_pattern(self, rule):
        pattern = self.ask_pattern(' text, or /regex/: ', rule.pattern, lambda p: self.clogs.set(rule, pattern=p))
        if pattern and pattern != rule.pattern:
            self.change_clog_rule(rule, pattern=pattern)

    def add_clog_rule(self):
        if not tw_clog_available():
            self.message = "clog isn't installed (tw -I clog)"
            return
        sections, where = tweak_clog.report_sections(TASK_DIR, self.report)
        if sections is None:
            self.message = f"clog is off for {self.report}: {where} says so"
            return
        rule = self.clog_rule()
        section, color = rule.section if rule else 'default', 'bold red'

        def add(pattern):
            return self.clogs.add(tweak_clog.new_line(section, pattern, color, 'match'), section)
        pattern = self.ask_pattern(' new clog rule: color this text, or /regex/: ', '', add)
        if pattern:
            self.clog = self.show_colors = True
            self.focus = 'colors'
            self.to_clog_rule(add(pattern))
            where = 's for this report only' if section == 'default' else f'only for {section}: s for every report'
            self.message = f"{pattern} in {color}: Enter for another color, {where}, w writes it"

    # ── writes ─────────────────────────────────────────────────────────────────

    def write(self):
        """w: this theme's precedence and clog's rules, whichever have changed."""
        clog = self.clogs.changed
        if str(self.theme()) in self.unsaved or not clog:
            self.write_precedence()
        if clog:
            why = self.clogs.write()
            self.message = '; '.join(m for m in (self.message, why or "clog.rules written") if m)
            _preview_cache.clear()

    def writable_theme(self):
        """The selected theme as a file we can write: a system theme is copied to ~/.task/themes first."""
        path = self.theme()
        if os.access(path, os.W_OK):
            return path, ''
        dest = USER_THEMES / path.name
        if dest.exists():
            return None, f"Read-only: {path}; {rc_path(dest)} already exists"
        import shutil
        try:
            USER_THEMES.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        except Exception as e:
            return None, f"Read-only: {path}; copy failed: {e}"
        was_active = get_active_theme(self.themes_rc, self.taskrc)
        self.themes[self.cursor] = dest
        if str(path) in self.unsaved:
            self.unsaved[str(dest)] = self.unsaved.pop(str(path))
        if self.same(was_active, path):
            apply_theme(self.themes_rc, dest, self.themes)
        self.reload()
        return dest, f"copied to {rc_path(dest)} (system themes are read-only); "

    def write_precedence(self):
        """Write the pending precedence of the selected theme. Returns True if written."""
        key = str(self.theme())
        if key not in self.unsaved:
            self.message = "precedence unchanged: nothing to write"
            return False
        dest, note = self.writable_theme()
        if dest is None:
            self.message = note
            return False
        toks = self.unsaved.pop(str(dest))
        ok, msg = edit_theme_color(dest, 'rule.precedence.color', ','.join(toks))
        if not ok:
            self.unsaved[str(dest)] = toks
        self.clear_caches()
        self.message = note + msg
        return ok

    def edit_color(self):
        row = self.rows()[self.crow]
        if row[0] == 'clog':
            self.color_clog_rule(row[2])
            return
        if row[0] in ('empty', 'section', 'noclog'):
            return
        name = row[2]
        value = self.entries().get(name, ('', ''))[1]
        new_val = color_picker_popup(self.scr, self.taskrc, self.theme(), name, value)
        self.scr.clear()
        if new_val is None:
            return
        dest, note = self.writable_theme()
        if dest is None:
            self.message = note
            return
        ok, msg = edit_theme_color(dest, name, new_val)
        self.clear_caches()
        self.message = note + msg

    def set_report(self, name):
        self.report = name
        self.follow_report()
        shown, bound = self.report_theme()
        where = f"its own theme, {shown.stem}" if bound else \
                f"the default theme, {shown.stem if shown else '(none)'}"
        self.message = f"tw {name} shows {where}"
        if self.known and name not in self.known:
            self.message += f"   (task knows no report or command '{name}')"

    def bind(self):
        path = self.theme()
        if self.bound.get(self.report) == path.stem:
            self.message = f"tw {self.report} already uses {path.stem}"
            return
        set_report_theme(self.themes_rc, self.report, path)
        self.reload()
        self.message = f"tw {self.report} now shows {path.stem}   (report.{self.report}.theme in themes.rc)"

    def unbind(self):
        if self.report not in self.bound:
            self.message = f"{self.report} has no theme of its own: it shows the default theme"
            return
        unset_report_theme(self.themes_rc, self.report)
        self.reload()
        self.follow_report()
        self.message = f"tw {self.report} back to the default theme, " \
                       f"{self.default.stem if self.default else '(none)'}"

    def precedence_candidates(self, prefix, taken=()):
        """Names worth typing in rule.precedence.color: every task-coloring rule and family."""
        names = {n[len('color.'):] for n in RULE_EXACT}
        names |= {f[len('color.'):] for f in RULE_FAMILIES}
        names |= {n[len('color.'):] for n in self.entries() if is_rule_color(n)}
        return sorted(n for n in names if n.startswith(prefix) and n not in taken)

    def edit_precedence(self):
        """p: edit rule.precedence.color as a line; the preview follows when typing pauses."""
        h, w = self.scr.getmaxyx()
        key = str(self.theme())
        before = self.unsaved.get(key)
        parse = lambda text: [t.strip() for t in text.split(',') if t.strip()]

        def idle(text):                     # the preview and colors follow as you type
            self.set_tokens(parse(text))
            self.draw()

        text = line_edit(self.scr, h - 1, ' rule.precedence.color=', ','.join(self.tokens()),
                         complete=lambda pre: self.precedence_candidates(pre.strip(), set()),
                         seps=',', on_idle=idle)
        if text is None:
            if before is None:
                self.unsaved.pop(key, None)
            else:
                self.unsaved[key] = before
            self.message = "precedence edit cancelled"
            return
        toks = parse(text)
        self.set_tokens(toks)
        rows = build_color_rows(self.entries(), toks)
        empty = [toks[r[1]] for r in rows if r[0] == 'empty']
        dead = sorted({toks[r[1]] for r in rows if r[0] == 'member' and not is_rule_color(r[2])})
        notes = []
        if empty:
            notes.append(f"match no color: {', '.join(empty)}")
        if dead:
            notes.append(f"color no task: {', '.join(dead)}")
        state = 'unsaved: w write, u undo' if key in self.unsaved else 'unchanged'
        self.message = f"precedence {state}" + (f"   ({'; '.join(notes)})" if notes else '')

    def open_in_editor(self, at_precedence=False):
        """e: the theme file in $EDITOR; E: the same, at its rule.precedence.color line. On a clog
        rule both open clog.rules, at the rule."""
        rule = self.clog_rule()
        if rule:
            if self.clogs.changed:
                self.message = "clog.rules is unsaved: w writes it, u undoes it, then E"
                return
            name, error = run_editor(self.scr, self.clogs.path, rule.line_no + 1)
            self.clogs.reread()
            self.clear_caches()
            self.message = error or f"back from {name}"
            return
        if at_precedence and str(self.theme()) in self.unsaved:
            self.message = "this theme's precedence is unsaved: w writes it, u undoes it, then E"
            return
        dest, note = self.writable_theme()
        if dest is None:
            self.message = note
            return
        n = None
        if at_precedence:
            lines = dest.read_text().splitlines()
            n = next((i + 1 for i, l in enumerate(lines)
                      if re.match(r'^\s*rule\.precedence\.color\s*=', l)), len(lines))
        name, error = run_editor(self.scr, dest, n)
        self.clear_caches()
        self.reload()
        self.message = note + (error or f"back from {name}")

    def cycle_report(self, step):
        names = self.reports + self.views
        if not names:
            return
        i = names.index(self.report) if self.report in names else -1
        self.set_report(names[(i + step) % len(names)])

    def may_quit(self):
        if not self.pending:
            return True
        names = ', '.join(['precedence of ' + Path(k).stem for k in self.unsaved]
                          + (['clog.rules'] if self.clogs.changed else []))
        key = ask_key(self.scr, f"  unsaved: {names}   "
                                "w write all · d discard · any other key stays")
        if key == ord('d'):
            self.unsaved.clear()
            self.clogs.reread()
            return True
        if key == ord('w'):
            here = self.cursor
            for k in list(self.unsaved):
                self.cursor = next(i for i, p in enumerate(self.themes) if str(p) == k)
                self.write_precedence()
            self.cursor = here
            if self.clogs.changed:
                self.message = self.clogs.write()
            return not self.pending
        return False

    # ── main loop ──────────────────────────────────────────────────────────────

    def enter(self):
        self.mode = None                    # set the colors up again
        _preview_cache.clear()              # another tab may have changed the settings

    def handle(self, key):
        self.message = ''
        rows_before = self.crow
        go_on = self.handle_key(key)
        if self.crow != rows_before and key not in KEY_SHIFT_UP | KEY_SHIFT_DOWN:
            self.moved = False
        return go_on

    def handle_key(self, key):
        h, w = self.scr.getmaxyx()
        L = self.layout(h, w, len(self.header_lines(w)))
        if not L['colors']:
            self.focus = 'themes'
        colors = self.focus == 'colors'
        page = max(1, L['body_h'] - 1)
        rule = self.clog_rule()

        if key in (ord('q'), ord('Q'), 27):
            return False

        elif key == ord('\t'):
            if L['colors']:
                self.focus = 'colors' if self.focus == 'themes' else 'themes'
        elif key == ord('l'):
            self.show_colors = not self.show_colors
            if not self.show_colors:
                self.focus = 'themes'

        elif key in KEY_SHIFT_UP | KEY_SHIFT_DOWN:
            if not L['colors']:
                self.message = "the colors panel is hidden (l, or a wider terminal)"
            else:
                self.focus = 'colors'
                self.move_group(-1 if key in KEY_SHIFT_UP else +1)
        elif rule and key in (ord(' '), ord('x'), curses.KEY_DC, ord('='), ord('m'), ord('s')):
            if key == ord(' '):
                self.change_clog_rule(rule, on=not rule.on)
            elif key == ord('='):
                self.edit_clog_pattern(rule)
            elif key == ord('m'):
                self.cycle_clog_action(rule)
            elif key == ord('s'):
                self.move_clog_section(rule)
            else:
                self.clogs.remove(rule)
                self.message = f"{rule.pattern} is out: w writes it, u brings it back"
        elif key == ord('a'):
            self.add_clog_rule()
        elif key == ord('x') and colors:
            self.drop_group()
        elif key == ord('u'):
            on_clog = colors and self.rows()[min(self.crow, len(self.rows()) - 1)][0] in ('clog', 'noclog')
            if self.clogs.undo and (on_clog or str(self.theme()) not in self.unsaved):
                self.to_clog_rule(self.clogs.undo_last())
                self.message = "last change to clog's rules undone"
            elif self.unsaved.pop(str(self.theme()), None) is not None:
                self.message = "precedence back to the theme file's"
        elif key == ord('w'):
            self.write()

        elif key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_PPAGE, curses.KEY_NPAGE,
                     ord('g'), ord('G'), curses.KEY_HOME, curses.KEY_END):
            step = {curses.KEY_UP: -1, curses.KEY_DOWN: 1,
                    curses.KEY_PPAGE: -page, curses.KEY_NPAGE: page}.get(key)
            if colors:
                rows = self.rows()
                if step is None:
                    self.crow = 0 if key in (ord('g'), curses.KEY_HOME) else len(rows) - 1
                    self.crow = self._next_row(rows, self.crow - (1 if self.crow == 0 else -1),
                                               1 if self.crow == 0 else -1)
                else:
                    for _ in range(abs(step)):
                        self.crow = self._next_row(rows, self.crow, 1 if step > 0 else -1)
            else:
                if step is None:
                    self.cursor = 0 if key in (ord('g'), curses.KEY_HOME) else len(self.themes) - 1
                else:
                    self.cursor = min(max(0, self.cursor + step), len(self.themes) - 1)
        elif key == ord('k'):
            self.cursor = max(0, self.cursor - 1)
        elif key == ord('j'):
            self.cursor = min(len(self.themes) - 1, self.cursor + 1)

        elif key in (10, 13) and colors:
            self.edit_color()
        elif key in (ord(' '), 10, 13):
            path = self.theme()
            apply_theme(self.themes_rc, path, self.themes)
            self.reload()
            _preview_cache.clear()
            self.message = f"default theme: {path.stem}"
            shown, bound = self.report_theme()
            if bound and not self.same(shown, path):
                self.message += f"   (tw {self.report} keeps its own, {shown.stem}: B unbinds it)"
        elif key == ord('b'):
            self.bind()
        elif key == ord('B'):
            self.unbind()
        elif key == ord('p'):
            self.edit_precedence()

        elif key == ord('c'):
            if tw_clog_available():
                self.clog = not self.clog
                self.message = f"clog {'on' if self.clog else 'off'} in the preview"
            else:
                self.message = "clog isn't installed (tw -I clog)"
        elif key == ord(':'):
            names = sorted(set(self.reports + self.views) | set(self.bound))
            cmd = line_edit(self.scr, h - 1, ' report: ', '',
                            complete=lambda pre: [n for n in names if n.startswith(pre)])
            cmd = (cmd or '').strip()
            if cmd in ('q', 'Q'):
                return False
            elif cmd:
                self.set_report(cmd)
        elif key == ord(']'):
            self.cycle_report(+1)
        elif key == ord('['):
            self.cycle_report(-1)

        elif key == ord('e'):
            self.open_in_editor()
        elif key == ord('E'):
            self.open_in_editor(at_precedence=True)
        elif key == ord('r'):
            self.clear_caches()
            self.reload()
            self.reports, self.views, self.known = get_report_names()
            self.message = "refreshed"
            if self.clogs.changed:
                self.message += "; your unsaved clog rules are kept"
            else:
                self.clogs.reread()
        elif key == curses.KEY_RESIZE:
            self.scr.clear()
        return True


# ── Entry point ────────────────────────────────────────────────────────────────

def cmd_list_themes(themes):
    """Non-TUI mode: print a numbered list of all discovered themes."""
    for i, path in enumerate(themes, 1):
        print(f"  {i:3d}.  {path.stem}")


def cmd_oneshot(themes, theme_num_1based, task_args):
    """Non-TUI mode: run task with theme N active, then restore themes.rc."""
    idx = theme_num_1based - 1
    if idx < 0 or idx >= len(themes):
        print(f"tw-tweak: theme #{theme_num_1based} not found (have {len(themes)} themes)", file=sys.stderr)
        sys.exit(1)

    theme_path = themes[idx]
    themes_rc  = THEMES_RC

    try:
        original = themes_rc.read_text()
    except FileNotFoundError:
        original = None

    apply_theme(themes_rc, theme_path, themes)

    import shutil
    task_bin = shutil.which('task') or 'task'
    try:
        result = subprocess.run(['task'] + task_args, executable=task_bin, check=False)
    finally:
        if original is not None:
            themes_rc.write_text(original)

    sys.exit(result.returncode)


def start(argv):
    parser = argparse.ArgumentParser(prog='tw-tweak themes',
                                     description='Preview and select Taskwarrior color themes')
    parser.add_argument('positional', nargs='*', metavar='report | N task-args',
                        help="the report to preview (default: next), or a theme's number and a "
                             "task command to run once with it")
    parser.add_argument('--dir', metavar='PATH',
                        help='additional directory to scan for .theme files')
    parser.add_argument('--dev', action='store_true',
                        help='use ~/.taskrc-dev / ~/.task-dev (dev environment)')
    parser.add_argument('-l', '--list', dest='list_themes', action='store_true',
                        help='list all discovered themes with numbers and exit')
    args = parser.parse_args(argv)

    if args.dev:
        os.environ.setdefault('TASKRC',      str(Path.home() / '.taskrc-dev'))
        os.environ.setdefault('TW_TASK_DIR', str(Path.home() / '.task-dev'))

    themes = find_themes(args.dir)
    if not themes:
        raise Unavailable('no .theme files found')
    if args.list_themes:
        cmd_list_themes(themes)
        sys.exit(0)
    if args.positional and args.positional[0].isdigit():
        cmd_oneshot(themes, int(args.positional[0]), args.positional[1:])   # exits

    report = args.positional[0] if args.positional else None
    taskrc = get_taskrc()
    if not taskrc.exists():
        raise Unavailable(f'TASKRC not found: {taskrc}')
    if report is not None:
        valid = get_valid_reports()
        if valid and report not in valid:
            raise Unavailable(f"'{report}' is not a report or command task knows")
    ensure_themes_rc(THEMES_RC, taskrc, themes, get_active_theme(THEMES_RC, taskrc))
    return lambda scr: App(scr, themes, THEMES_RC, taskrc, report or 'next')

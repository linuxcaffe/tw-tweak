# tw-tweak

Adjust Taskwarrior from the terminal: one app, a tab for each subject.

- **Summary**: what is in force, whether anything needs you, and the way to each
- **Urgency**: see every urgency coefficient and set it, for a project, tag, keyword or UDA value
- **Themes**: preview color themes on your own reports, edit colors and rule precedence, and give a
  report a theme of its own; clog's color rules too, when clog is installed
- **Hooks**: switch hooks, scripts and rc includes on and off, and what Taskwarrior says besides your
  tasks; see which belong together, and open a page for any installed app: its info, readme, code and
  config, all in one place
- **Reports**: change a report's columns, formats, labels, sort and filter, or make a new one, with a
  live preview on your own tasks
- **Contexts**: make and change contexts, see which file each is defined in and which tasks it
  shows, and switch them on and off, several at once with `tw`
- **UDAs**: every setting a UDA has or could have, the file and line it comes from, and what overrides
  what; make a new one
- **Aliases**: every alias, what it comes to and where it is set, with what's wrong with it; make and change
  them with a live preview

It replaces `urgency-tweaker`, `theme-select` and `hook-ctrl`.
Requires Taskwarrior 2.6.x and Python 3.8+.

## Usage

```bash
tw-tweak                      # the tab you used last (at first, Summary)
tw-tweak urgency projects     # start at a subset: projects, tags, virtual, keywords, or a UDA
tw-tweak themes list          # start at the theme tw shows the list report in
tw-tweak themes -l            # list the themes, numbered
tw-tweak themes 3 next        # run 'task next' once with theme 3
tw-tweak reports list         # change the list report
tw-tweak contexts home        # change the context home
tw-tweak udas state           # every setting of the UDA state
tw-tweak aliases agw          # what the alias agw comes to, and shows
tw-tweak hooks                # hooks, scripts and includes; --dir PATH for another hooks folder
```

From `tw`, all of these work as `tw tweak …`: `tw tweak`, `tw tweak hooks`, `tw tweak themes list`.

`0` to `7` switch tabs; unsaved changes (`✱`) stay where they are. `q` or `Esc` quits, and asks
about anything unsaved in any tab (on an app page, `Esc` goes back to the lists). `tweak-urgency`, `tweak-themes`, `tweak-hooks`
and `tweak-reports` open one tab: they are for the `tw` keywords (`tw urgency`, `tw theme`, `tw hooks`, `tw report`) to run.

`?` opens what there is to read about the tab you are on, all of it on your own machine: its section of this guide
(`?` again) or its place in Taskwarrior's man pages (`m`), and where you write filters, `man task` on those (`f`).

### Mouse and touch

A tap or click selects, a second one right after is `Enter`, and the wheel, or a swipe in Termux, moves through the
list under it. The tabs and the keys named in the bottom row are buttons; when they don't all fit, `⋯ more` lists
them, one to a row. In the color editor a tap on the swatch picks that color, and in a question a tap anywhere else
is "no". While you type, the mouse is the terminal's again, so that in Termux a tap brings up the keyboard.

To select text with the mouse, hold `Shift`, in most terminals.

## Install

With [awesome-taskwarrior](https://github.com/linuxcaffe/awesome-taskwarrior)'s `tw`:

```bash
tw -I tw-tweak
```

It also gives `tw` the keyword `tw tweak`, and one for each tab: `tw urgency`, `tw theme`, `tw hooks` and `tw report`.
(`tw reports` is still Taskwarrior's own list of reports. To find tasks with such a word in them, put the report first:
`tw list tweak`.) Without `tw`, run `tw-tweak` from a clone.

**Coming from `urgency-tweaker`, `theme-select` or `hook-ctrl`?** Install tw-tweak first, then remove them
(`tw -r urgency-tweaker`, and so on, one at a time). In that order, your `urgency.rc`, `themes.rc` and per-report
themes stay as they are, and tw-tweak uses them.

`tw -r tw-tweak` removes the program and keeps your settings: `urgency.rc`, `themes.rc` and `reports.rc` in
`~/.task/config/` stay, and stay in effect.

## Summary

Tab `0`, and where tw-tweak opens the first time. Three groups, each row one `Enter` (or double tap) from the place
it is about:

- **Needs you**, only when something does: a setting of yours undone by an app's file, new defaults waiting, a hook that
  is a link to nothing, `hooks=off`, an alias or UDA with something wrong, a config Taskwarrior can't read
- **In force**: the context, the theme, how many hooks run, the verbosity
- **Yours**: how many coefficients, reports, contexts, aliases and UDAs you have set

Nothing is changed here. `r` rereads; so does coming back to it.

## Urgency

![The Urgency tab: due dates count for less and started tasks for more, then each tag gets its own weight, and the most urgent task changes from the plumber to the guitar strings](images/tw-tweak-urgency.webp)

Pick a subset on the left, then give its values a coefficient. The number beside a value is how
many pending or waiting tasks it touches. Changes go to `~/.task/config/urgency.rc`, which must be
included from `.taskrc` (`tw -I` sees to that).

| Key | |
|---|---|
| `Tab` | between the subsets and their values |
| `←` `→` | coefficient down or up by 1 (with Shift, by 0.1) |
| `=` | type a coefficient |
| `a` | add a value that isn't listed (a keyword, a new tag) |
| `x`, `u` | back to the default; undo an unsaved change |
| `[` `]` | the task panel: a more urgent task, a less urgent one |
| `i` | show or hide the task panel |
| `w`, `r`, `q` | write, reread, quit (asks if something is unsaved) |

`*` differs from the default, `✱` isn't written yet, `!` is in urgency.rc but another file
overrides it. A project's coefficient also covers its subprojects, and coefficients add up.

The heaviest values come first, and the list re-sorts as you change one: keep pressing `→` and it
climbs, with the cursor on it.

The panel on the right is `task info` for your most urgent task, without its history: each part of
its urgency, counting your unsaved changes. If a change puts another task on top, the panel shows
that one. It needs a terminal at least 106 columns wide.

Only the settings you change are written; other lines in the file stay as they are.

**From urgency-tweaker 1.0:** it wrote names Taskwarrior doesn't read (`urgency.due=…` instead of
`urgency.due.coefficient=…`), so those settings had no effect. They load as unsaved changes; `w`
converts them, and they start to count.

## Themes

![The Themes tab: a blocked task is hard to read until its color rule moves above due; then the other themes flash by, one is kept, and the active task gets a color of its own](images/tw-tweak-themes.webp)

**Display**

```
header: tw list → its theme (◆ report / ● default) │ theme you're on │ ui · merge · clog
         rule.precedence.color=… (the selected rule highlighted, ✱ when unsaved)
         report themes  list=… ready=…  (✗ theme not found, ? a name task doesn't know)
─ Themes ──────┬─ Preview · next ───────────────────┬─ Colors by precedence ─
●◆ dark-256   list │ (the report, in the theme's colors) │ ── precedence ──
   light-256       │                                     │▶ 1 deleted   …
```

`●` marks the default theme (the one `themes.rc` includes), `◆` the theme of the report you're
previewing, when it has its own, and `✱` a theme with an unsaved precedence. On the right of a
theme are the reports bound to it. The preview is the report as task draws it on a real terminal
(a pseudo-tty), with the unsaved precedence applied, and through clog when clog is installed
(`c` toggles it).

**Light and dark.** The UI follows the selected theme: a theme with `light` in its name gets a light
UI, one with `dark` a dark one, anything else your terminal's own colors. Moving through the list
flips it, which is jarring on purpose: a light theme can only be judged on a light background.

**Keys**

| Key | Action |
|-----|--------|
| `↑` `↓` `PgUp` `PgDn` | Move in the focused panel |
| `j` `k` | Move in the theme list (always) |
| `g` / `G` | Top / bottom of the focused panel |
| `Tab` | Focus themes ⇄ colors |
| `Space`, `Enter` (themes) | Make the selected theme the default |
| `b` / `B` | Bind the selected theme to the report you're previewing / unbind it |
| `Shift-↑` `Shift-↓` (or `K` `J`) | Move the selected rule up / down in precedence |
| `x` | Drop the selected rule from precedence |
| `Enter` (colors) | Open the color picker for the selected color |
| `p` | Edit `rule.precedence.color` as a line (see below) |
| `E` | Open the theme file in `$EDITOR` at its `rule.precedence.color` line |
| `w` | Write the theme's new precedence to its file |
| `u` | Undo: back to the precedence in the theme file |
| `:` | Preview another report (Tab completes); the cursor moves to its theme |
| `[` `]` | Previous / next report |
| `l` | Show / hide the colors panel |
| `c` | clog on / off in the preview |
| `a` | New clog rule (see below) |
| `e` | Open the theme file in `$EDITOR` (a system theme is copied to `~/.task/themes` first) |
| `r` | Refresh (clears caches, rereads themes.rc) |
| `q`, `Esc` | Quit (asks first if a precedence is unsaved) |

The colors panel needs about 96 columns in all; a smaller font is the usual way to get room.

### Color precedence

A task can match many color rules at once: it is due today, tagged `+next`, in a project, active.
`rule.precedence.color` decides which one shows. Taskwarrior 2.6 turns each name in the list into
`color.<name>` and takes the exact key if there is one, else every key starting with it (`tag.` is all
`color.tag.*`). The **first name wins**: with `rule.color.merge` on (the default), the rules below it
are blended in underneath (a higher rule's fg and bg replace a lower one's, bold and underline add
up); with it off, only the top match shows.

The colors panel shows this directly:

- **precedence: the first match wins**: the rules in order, numbered; a name like `tag.` lists every
  color it covers. A name that matches nothing says so, and a color under it that Taskwarrior never
  applies to tasks (such as `color.pri.*`; priority colors are `color.uda.priority.*`) is marked
  `✗ not a rule`.
- **not in precedence: no effect**: task colors that are defined but colour nothing, because no name in
  the list reaches them. `Shift-↑` on one adds it at the bottom of the list.
- **reports and interface**: header, label, calendar, history… colors. They aren't rules and have no rank.

Shift-↑/↓ moves the whole rule the cursor is on; the header's `rule.precedence.color=` and the preview
follow at once.

`p` edits the list as a line instead, on the status bar: ←→, Home/End (Ctrl-A/E), Ctrl-K, Ctrl-U,
Ctrl-W and Ctrl-Y work as in readline, and Tab completes a name from the rules and families task
knows and the colors the theme defines (Tab again cycles). The preview follows when you pause
typing; `Enter` keeps the result as an unsaved change (`w` writes it), `Esc` puts back what was
there. A name that matches no color, or only colors that aren't rules, is pointed out: `foo`
matches `color.footnote`, as task's own prefix matching would. `E` opens the theme file at the
`rule.precedence.color` line instead (vi, vim, nvim, nano, emacs, micro and others take `+N`). Changes are kept per theme while you browse; `w` writes, `u` undoes, and quitting
asks about any that are unsaved.

### Color editor

In the colors panel, move to a color and press `Enter`:

- The picker shows a scrollable 256-color swatch (from `task colors`)
- Two input fields: `fg` and `bg`; `Tab` switches between them
- Type a color value (e.g. `bold white`, `color203`, `bright blue`)
- `↑`/`↓` scroll the swatch for reference
- `Enter` writes the value to the theme file; `Esc` cancels

**System themes are read-only.** The first write to one (a color or a precedence) copies it to
`~/.task/themes/` first, which then takes its place in the list (and in `themes.rc`, if it was the
applied theme).

### clog's rules

With [clog](https://github.com/linuxcaffe/clog) installed (`tw -I clog`), its rules for the report you're
previewing are the last part of the colors panel, since they are painted on top of the theme's colors. They
belong to no theme: they stay when you switch. First the rules for every report, then those of the report's own
section. Among them the last one wins, the other way round from precedence.

| Key | On a clog rule |
|---|---|
| `Enter` | its color, in the color picker |
| `=` | its pattern: plain text, or `/regex/`; the preview follows as you type |
| `m` | color the match, color the whole line, or hide the line |
| `Space` | off, or on (`#` in front of it) |
| `s` | for every report, or only this one |
| `Shift-↑` `Shift-↓` (or `K` `J`) | move it, within its section |
| `a`, `x` | add a rule (from anywhere in the tab), remove this one |
| `e`, `E` | open `clog.rules` at the rule |
| `w`, `u` | write `~/.task/config/clog.rules`, undo the last change |

Comments and everything else in the file stay as they are. A pattern or color clog can't read isn't accepted. Which
reports get clog's colors is set in `clog.rc`; where it is off for a report, the panel says so.

### themes.rc

On first run, the Themes tab creates `~/.task/config/themes.rc` and adds a single
`include ~/.task/config/themes.rc` line to `.taskrc` (replacing any bare theme
includes already there). After that, `.taskrc` is never touched again.

`themes.rc` is the only file the Themes tab writes to. It holds two kinds of lines:

```
# Per-report theme overrides — read by tw, ignored by task:
report.list.theme=dark-green-256
report.ready.theme=solarized-dark-256

# Theme includes — tw-tweak manages these:
#include /home/user/.task/themes/dark-16.theme
include /home/user/.task/themes/dark-256.theme
#include /usr/share/taskwarrior/light-256.theme
...
```

The `include` block is rewritten each time you apply a theme. The config lines above
it are preserved.

### Per-report themes

Add `report.<name>.theme=<theme-stem>` lines to `themes.rc`:

```
report.list.theme=dark-green-256
report.ready.theme=solarized-dark-256
report.minimal.theme=no-color
```

The theme stem is the filename without `.theme` (e.g. `dark-green-256` for
`dark-green-256.theme`). Themes are found in `~/.task/themes/` and
`/usr/share/taskwarrior/`.

Once configured, this happens automatically when you use `tw`:

```
tw list    →  themes.rc patched to dark-green-256  →  task list  →  themes.rc restored
tw next    →  no override configured               →  task next  (default theme unchanged)
```

The restore always happens — even if task exits with an error.

#### Setting per-report themes interactively

```bash
tw theme list    # opens the TUI on 'list'
```

Preview a report (`:`, `[`, `]`, or name it on the command line) and the cursor goes to the theme
`tw` shows it in. Move to another theme and press `b`: `report.<name>.theme=<theme>` is written to
`themes.rc`. `B` removes it, and the report goes back to the default theme. `Enter` always sets
the default theme; a report with its own keeps it (the status bar says so).

The header lists every binding. A theme that can't be found is marked `✗`; a name that is neither
a report, a command nor an alias of task is marked `?`. A binding matches what you type after
`tw`, or the report tw works out (an alias, an abbreviation): `report.ghistory.theme` works for
`tw ghistory`, not for `tw ghistory.monthly`.

#### How the switching works

`theme-wrap.py` is a `pre-exec` wrapper (`theme-switch` in `~/.task/config/.tw_wrappers`): `tw` 2.26.0 or
newer runs it before every command, no keyword needed. For a report with a theme of its own, task reads a
temporary copy of your configuration with that theme in it, for that one command. `themes.rc` itself isn't
touched, so commands can run at the same time. In such a report task doesn't mention `rc.` overrides
(`Configuration override …`).

### Theme search paths

Themes are discovered in this order (first match wins for duplicate names):

1. `~/.task/themes/` — user themes
2. `/usr/share/taskwarrior/` — system themes
3. `/usr/local/share/taskwarrior/`
4. Any path passed via `--dir PATH`

## Hooks

![The Hooks tab: a hook is switched off and on again, then the page of an app shows its readme, its code and its settings, which open in your editor](images/tw-tweak-hooks.webp)

Four lists: the hooks, in the order Taskwarrior runs them; the scripts in `~/.task/scripts`;
the `include` lines of `.taskrc` and of the files it includes; and Taskwarrior's verbosity (see below). A
narrower terminal shows three at a time, or one. `●` is on, `○` off, `✗` a file that isn't there, `→` a link. A bar `▌` marks the other files
of the selected one's app; `↑2` or `↓2` in a list's title says how many of them are out of view.

| Key | |
|---|---|
| `Space` | switch the selected one on or off |
| `Enter` | open the page of the app it belongs to |
| `u` | undo, as far back as when you opened the app |
| `d`, `e` | all hooks off, or on (asks first; `u` puts back the ones that were off) |
| `n` | open the next config with a new default waiting (see below) |
| `o` | which file has the last word: the settings one file overrides in another (see below) |
| `m` | move `.taskrc`'s includes to `~/.task/config/included.rc` (asks first; `apps.rc` and `local.rc` stay) |
| `v` | go to the verbosity list |
| `Tab` | next list |
| `r`, `q` | reread, quit |

A script that `tw` runs around every command (a pre-exec or filter wrapper, such as
`theme-wrap.py`) asks before it goes off: `tw` before 2.23.1 fails without it.

Changes are made at once: hooks and scripts by their executable bit, includes by commenting out
the line. Hooks that are links to one file switch together, and the status bar says so. If
`~/.task` is a git repo (gittw), git records the executable bit, so a hook switched off here is
switched off on your other stations after a sync.

### Overrides

Taskwarrior reads the files in order, and of two that set one thing the last counts. So an app's file read after
yours undoes what you set, without a word. An include that does is marked `! over 2 of yours`, and `o` lists every
setting with two values: the ones where an app wins over you first, then those that are as they should be. `●` is the
value that counts, `○` the ones that don't, each with its file and line. `e` opens yours in your editor, `E` the one
that counts, `u` undoes the edit.

Yours are `.taskrc`, `urgency.rc`, `reports.rc`, `indicators.rc`, `local.rc`, and any file no app installed. `tw --includes` (2.29.0) makes yours win for good: it moves
the apps' includes to `~/.task/config/apps.rc`, which `.taskrc` reads first, and every update keeps them there. An
include switched off stays in `apps.rc`, off.

### Verbosity

What Taskwarrior says besides your tasks is one setting, `verbose`, a list of words. Here each word has a row with a
line it prints, so find the line you'd rather not see and press `Space`.

| Key | |
|---|---|
| `Space` | switch the word on or off |
| `d`, `s`, `e` | say nothing extra, Taskwarrior's standard, everything |
| `u` | undo |

`footnote` and `header` are gates. `context`, `filter` and the sync reminder print nothing while `footnote` is off, and
the top row says so. `affected`, `new-id`, `new-uuid`, `project`, `override` and `recur` hold `footnote` open, as
`default` does `header`: while one of them is on, it can't go off. With `new-uuid` on, `new-id` has no effect.

The line that counts is changed where it is, and the top row names it. Without one, or when it's an app's or a theme's, a
new one goes in `.taskrc`, before `local.rc`: this station's own settings keep the last word.

### The app page

`Enter` on any hook, script or include opens one page for the whole app: its files on the left,
and on the right what the selected one holds: Info (from `tw -i`, asked in the background), the
Readme that `tw -R` opens, the code, or the config with the `include` line that reads it. A `·`
config has no include line. A file that belongs to no app gets a page of its own.

| Key | |
|---|---|
| `Space` | switch the selected file on or off |
| `a` | the whole app off, or on: its hooks and includes, never its scripts (asks first if an include goes off) |
| `e` | edit the selected config in `$VISUAL` or `$EDITOR`, then check that Taskwarrior still reads its config |
| `u` | undo, edits included, unless the file has changed since |
| `Tab`, `←` `→` | arrows move over the files, or scroll the text |
| `PgUp`, `PgDn` | scroll the text |
| `Esc`, `q` | back to the lists, quit |

#### New defaults

An update never overwrites your config. When the app's own version of it has changed, that one is left beside yours as
`<name>.rc.new`, which Taskwarrior doesn't read. `n` in the lists opens the next one waiting, and on
the app page it is listed under your config, marked `+`. The text shows each place where the two
differ (`-` yours, `+` new), headed by what it would do to your settings:

```
▶ 1/3  line 7  gamify.enabled: yes → no
  2/3  line 11  new: gamify.spool-clients, gamify.most-wanted
```

| Key | |
|---|---|
| `n`, `p` | next or previous change |
| `t` | take the selected change into your config (first lists any settings of yours it would remove or change, and asks) |
| `e` | edit your config by hand instead |
| `x` | remove the `.new` file, when you're done with it |
| `u` | undo any of these |

A context's filter that a hook keeps rewriting (`need`, `tod`) isn't counted as a difference. An update that still
finds your config different leaves a `.new` again.

Only configs can be edited: an update replaces the rest. Files the app writes as it runs
(`nag-state.rc`) are view only, and credentials (`.creds`) are never shown.

## Reports

![The Reports tab: an Effort column is added and moved to the front, tags and dates go through their styles, and a filter leaves only the quick jobs](images/tw-tweak-reports.webp)

Pick a report on the left, change its columns in the middle and its filter, sort, description and
context on the right. The preview below is the report as `tw` would show it, in its own theme and at
your terminal's width, with your unsaved changes in it.

| Key | |
|---|---|
| `Tab` | next panel |
| `[` `]` | previous or next report, from any panel |
| `←` `→` | the column's next format (`due`, `due.relative`, `due.countdown`…) |
| `a`, `x` | add a column after this one (`Tab` completes names, and formats after a dot); remove it |
| `J` `K` | move the column down or up (or Shift with the arrows) |
| `=` | type the column's label |
| `s` | sort by the column: up, down, not at all. `1▲` is the first sort column, `/` a break between groups |
| `Enter` | in the settings: edit one; the preview follows as you type a filter or sort |
| `i` | on a column: its symbols (below) |
| `n` | on the list: a new report, starting as a copy of this one |
| `R` | on the list: take your changes out, back to the original (asks first) |
| `e`, `E` | open the file the report is set in, at the line; `E` the one it replaces |
| `c` | preview without your current context |
| `u`, `w`, `r`, `q` | undo, write, reread, quit (asks if something is unsaved) |

`●` has changes in `reports.rc`, `✱` has some that aren't written yet.

Only what you change is written, to `~/.task/config/reports.rc`. The files that define the reports
stay as they are, so an app's update still reaches the settings you haven't changed. The first `w`
adds the include line, to `included.rc` if you have one, else to `.taskrc`. If a later file sets the
same thing, the status bar says your change isn't in effect.

For a narrow column that says whose a task is, give the attribute a symbol
(`uda.user.indicator=👤`) and add `user.indicator`.

The line at the top says where the report is set (`reports.rc:16 over ~/.taskrc:31`: the first counts, and
replaces the second) and which theme it shows in, with "its own" if the Themes tab gave it one.

### Symbols

A column with the format `indicator` shows a symbol: `user.indicator`, `tags.indicator`, `depends.indicator`,
`recur.indicator`, and `start.active`. `i` on such a column, in any format, lists its symbols: for one of your own
columns (UDAs), one for any value and one for each value your tasks have, with the file and line that sets it. For
`tags`, one for each tag of your open tasks: 🚗 for `car` is `tag.car.indicator=🚗`, and tags without one share the `+`.
The tag itself stays `car`, so nothing changes in your filters and contexts.

| Key | |
|---|---|
| `Enter` | pick a symbol: type a word (`money`, `phone`) or the symbol itself, arrows move, `Enter` takes it. When no name has your words, bits of them do: `grn hart` |
| `x` | no symbol |
| `a` | a value, or a tag, that no task has yet |
| `u`, `w`, `Esc` | undo, write, back to the report |

The preview shows the symbol under the cursor. A symbol is changed in the file that sets it, and a new one goes in
`~/.task/config/indicators.rc`. The picker has only emoji that are one character, two columns wide, since joined ones put a report's
columns out of line; you can still paste others. Symbols per value or tag need Taskwarrior 2.7: 2.6 shows the one for any.

## Contexts

![The Contexts tab: each context shows its tasks, a new one for quick jobs is made, and with that and home both on, three tasks are left](images/tw-tweak-contexts.webp)

On the left your contexts, each with the number of pending tasks it shows and the file it is defined
in: `●` is on, `✱` not written yet, `✗` to be removed; `!` for a number is a filter task can't use. On
the right the selected one's filter, its defaults, and where it is defined: file, line and app. Below,
`next` as it looks in that context.

| Key | |
|---|---|
| `Space` | switch the context on or off, beside the ones already on |
| `Enter` | go to its filter and defaults; there, edit the one the cursor is on |
| `n` | new context: a name, then a filter |
| `x` | remove it (`w` does it, `u` keeps it) |
| `e` | open the file that defines it in `$VISUAL` or `$EDITOR`, at the line |
| `u`, `w` | undo, write |
| `Tab` | the other panel |
| `r`, `q` | reread, quit |

While you type a filter the preview follows, and Tab completes attributes, projects and tags. A filter
Taskwarrior can't use isn't accepted: it would break every report while the context is on.

**Defaults** are what a task added in the context gets (`context.home.write=project:home`). For a
simple filter, `Enter` suggests them. Only `attribute:value` and `+tag` are accepted: Taskwarrior would
put any other word in every new task's description.

**Where changes go:** each to the file that defines the context, on its own line; a new context goes
to `.taskrc`. A `⚙` marks a context that a hook keeps, as the comment above it in its file says
(need-priority's `need`, tod's `tod`). Its filter is only shown, since the hook would write over yours:
change the app's settings, in the file `e` opens. Defaults you give such a context go to `.taskrc`.

**Several at once** are `tw`'s sets (`tw @+ home`, `tw @- home`), which `Space` runs; a task then has to
match all of them. The context `tw` makes for the set isn't in the list. Write a change to one that is
in the set, and the set is rebuilt. Without `tw`, `Space` switches from one context to another.

## UDAs

![The UDAs tab: every field of your own and its settings, a new one for who can help, and its next setting, ready to fill in, in your editor](images/tw-tweak-udas.webp)

On the left your user defined attributes, with their type and how many tasks have them. On the right every
setting the selected one has or could have: its definition, urgency and color, then the same for each of its
values. Beside each is the file and line it comes from; dim ones aren't set. Below, what the setting does.

| Key | |
|---|---|
| `Enter`, `Tab` | go to its settings, and back |
| `E` (or `Enter` on a setting) | open the file that sets it in `$VISUAL` or `$EDITOR`, at the line |
| `n` | new UDA: name, type, heading, values, and the file it goes in (`.taskrc` unless you change it) |
| `u` | undo the last edit or new UDA |
| `r`, `q` | reread, quit |

`E` on a setting that isn't set puts an empty line for it in first, beside the UDA's others of its kind, for you to
fill in. Leave it empty and it is taken out again.

A `!` is worth a look: a line that another one overrides with a different value (task uses the last it reads), a
setting task doesn't know (`uda.took.Label`), or an attribute your tasks have that nothing defines (`undefined`; `n`
defines it). The same setting twice with the same value is fine, and only mentioned. `no type` is another program's
settings under `uda.`, or a misspelled name.

## Aliases

![The Aliases tab: what each alias stands for and shows, and a new one, qq, that lists the quick jobs at the prompt](images/tw-tweak-aliases.webp)

Every alias, with its kind, what it stands for, and the file and line it comes from. Below, what it shows now.

| Key | |
|---|---|
| `Enter` | change what it stands for, with a live preview; `Tab` completes attributes, projects, tags and reports |
| `n`, `c` | new alias; new one from a copy of this |
| `m`, `x` | move it to another file, remove it |
| `E` | open its file in `$VISUAL` or `$EDITOR`, at the line |
| `o` | show or hide the ones that are off |
| `u`, `r`, `q` | undo the last change, reread, quit |

Changes are written at once. The kinds: a `query` shows tasks, a `filter` has no command in it (so it goes with one,
or with your default command), a `change` changes tasks, `shell` runs a program (`exec …`), and any other is a
`command`. Only a `query` or `filter` is previewed, and a preview can't change a task.

For the same columns with another filter, make an alias (`agw` = `edate.before:eoww agenda`); for other columns or
another order, make a report; for more than that, a script, with `exec` in the alias. What you type after an alias
goes after what it stands for.

A `!` is worth a look: an alias that hides a command or report, comes back to itself, runs a program that isn't
there, or overrides a different one. Two things task doesn't tell you: a setting (`rc.verbose:nothing`) in an alias
does nothing, and an alias quoted as a whole is one word, so the command in it never runs.

`off` ones are in a file in `~/.task/config` that nothing includes; `o` shows them. `c` makes one that works.

**Task replaces an alias anywhere on the line**, not only at the start: with an alias `shop` for a filter,
`task add go to the shop` makes a task called "go to the". Task gives no warning. Choose names you wouldn't use in a task
(`shp`, say), or put `--` before the text, which task then takes as it is: `task add +test -- go to the shop`.

## Tests

`python3 -m pytest tests` runs against the installed `task`, with a throwaway home folder and data.

## License

MIT

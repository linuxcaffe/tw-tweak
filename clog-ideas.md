# clog ideas

Discussed 2026-12-26, after 1.4.0 put clog's rules in the Themes tab. Nothing here is built. In order:

## 1. Rule sets per report

`tw-clog` already reads these from `clog.rc`; only the UI is missing. Same model as `report.NAME.theme`.

    report.next.clog=off
    report.list.clog=money,links

- Rules grouped into named sets (sections of `clog.rules`), and a picker in tweak for which sets a report gets.
- `s` on a rule would offer the sets too, not only "every report / this one".
- Catch: naming sets replaces the report's own section (`default` always applies), so the picker keeps the
  report's own section ticked by default.

## 2. Stop rewriting themes.rc around each tw call: done in 1.7.0

`theme-wrap.py` gives task a copy of the taskrc instead (tw 2.26.0). Filters such as `tw-clog` still get the user's own
`TASKRC`; for 3, tw would hand them the copy too.

## 3. Color roles, defined by the theme

A color that reads well on dark may not on light, and both are in use here. A rule names a role; the theme colors it:

    clog.rules:           default rule /[Uu]rgent|ASAP/ --> @alert match
    dark-256-dev.theme:   clog.color.alert=bold red
    light-256.theme:      clog.color.alert=bold rgb300

- A few roles (alert, money, link, quiet), with defaults for themes without them. Plain colors keep working.
- `tw-clog` would have to find the report's active theme and fill in the colors on each run; clog doesn't know `@role`.
- Task accepts unknown `clog.*` keys in a theme (tried); only `task show` lists them as unrecognized.

## Decided against: whole rules in a .theme file

It would work, but patterns are about the tasks and themes about looks: every theme would need a copy of the rules,
`suppress` would let a theme hide tasks, and the stock themes in `/usr/share` aren't ours to edit.

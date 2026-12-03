---
name: dogfood-qt
description: Systematically explore and test a PySide6/QML desktop application to find bugs, UX issues, and other problems. Use when asked to "dogfood", "QA", "test this app", or review a Qt Quick desktop application.
---

# Dogfood a Qt Desktop App

Systematically explore a running PySide6/QML app to find bugs and UX issues.

## Prerequisites

The app must be running with `QT_PILOT=1`. If not running, start it:

```bash
QT_PILOT=1 uv run <app-command> &
```

```powershell
# Windows PowerShell
$env:QT_PILOT = "1"; Start-Process -NoNewWindow uv -ArgumentList "run", "<app-command>"
```

Then retry `qt-pilot status` until the probe answers. While nothing is listening it fails **at once** with exit code 2 (`cannot connect`) — `--timeout` bounds a request to a running probe, it does not wait for the app to start — so a single `status` call right after launching proves nothing. Poll for up to a minute; the last line is the verdict:

```bash
for i in $(seq 60); do qt-pilot status >/dev/null 2>&1 && break; sleep 1; done; qt-pilot status
```

```powershell
foreach ($i in 1..60) { qt-pilot status *> $null; if ($LASTEXITCODE -eq 0) { break }; Start-Sleep 1 }; qt-pilot status
```

## Workflow

**This is interactive exploration, not scripted testing.** Use qt-pilot commands one at a time, observe the result, decide what to do next.

```
1. Orient        Take initial snapshot + screenshot
2. Explore       Visit pages, test interactions
3. Document      Screenshot each issue as found
4. Report        Summarize findings
```

### 1. Orient

```bash
qt-pilot status
```

```bash
qt-pilot snapshot -i
```

```bash
qt-pilot screenshot --annotate ./dogfood/initial.png
```

### 2. Explore

Work through the app systematically:

- Start from the initial page (login or dashboard)
- Navigate to each page — snapshot at each one
- Test interactive elements: click buttons, fill forms, open dialogs
- Try realistic workflows (create, edit, delete)
- Check edge cases: empty fields, long text, special characters

**At each page:**
```bash
qt-pilot snapshot -i           # see what elements exist
qt-pilot screenshot ./dogfood/page-name.png  # visual record
```

**Test an interaction:**
```bash
qt-pilot click @e3             # perform action — check the "clicked ..." line names what you meant
qt-pilot snapshot -i           # observe result
```

**Wait for async results instead of sleeping:**
```bash
qt-pilot wait --text "Saved" --timeout 10s
qt-pilot wait --text "Loading..." --gone --timeout 30s
```

### 3. Document Issues

When you find something wrong:

1. Take a screenshot showing the issue
2. Note the steps that led to it
3. Classify severity (Critical / Major / Minor)

Categories:
- **Functional**: buttons that don't work, data not saving
- **Visual**: clipping, overlap, misalignment, wrong colors
- **UX**: confusing labels, missing feedback, unintuitive flow
- **State**: stale data after navigation, inconsistent UI
- **Desktop-specific**: resize behavior, keyboard nav, focus order

### 4. Report

Summarize: total issues, breakdown by severity, most critical items.

## Tips

- **One command per tool call** — read the result before deciding the next action
- **Snapshot after every navigation** — refs to elements that were hidden, destroyed or relabelled fail as `stale ref`; new elements get new refs
- **Use `click --text "Label"`** for elements with a unique label, and for list rows/cards (they get refs too in `snapshot -i`, as `[MouseArea]` / `[ItemDelegate]` / TapHandler items)
- **Off-screen elements** (`[offscreen]` in snapshots) are scrolled into view by `click`/`scroll-to`, through any number of nested scrollers; if qt-pilot says it `cannot make ... visible`, the message names what clipped it and what was scrolled — take a screenshot to confirm the element really cannot be reached before reporting it as a layout bug
- **An error means nothing was done** — exit code 1 (stale ref, not visible, disabled, behind a modal, covered by another item, not clickable, ambiguous text); never assume the action happened. On success, read the `-> received by ...` part when there is one: that is what actually got the click
- **Use annotated screenshots** for visual bugs
- **Use `eval` for setup** — `qt-pilot eval "Auth.login('admin','pass')"` to quickly reach authenticated pages
- **Check disabled states** — `qt-pilot get @eN enabled`
- **Duplicate refs** — StackView can show two copies during a transition; use the one with `[focused]`, or wait and re-snapshot
- **Slow pages** — `qt-pilot --timeout 30 snapshot` (or `QT_PILOT_TIMEOUT=30`) when the app takes longer than 10 s to answer
- **Aim for 5-10 well-documented issues** — quality over quantity

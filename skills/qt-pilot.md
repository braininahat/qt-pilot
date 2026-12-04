---
name: qt-pilot
description: CLI automation for PySide6/QML desktop apps. Use when interacting with, testing, or dogfooding a running Qt Quick application. Provides snapshot, screenshot, click (by ref or visible text), fill, wait and eval commands — like agent-browser but for desktop Qt apps.
---

# Qt Desktop App Automation with qt-pilot

qt-pilot lets you interact with a running PySide6/QML application through a CLI, similar to how agent-browser interacts with web apps.

## Prerequisites

The target app must have qt-pilot installed and the probe enabled:

```bash
QT_PILOT=1 uv run my-app
```

Right after launching, `qt-pilot status` fails at once (exit 2, `cannot connect`) until the probe is listening — `--timeout` does not wait for the app to start. Retry it once a second until it succeeds (loops for bash and PowerShell are in the dogfood-qt skill).

## Core Workflow

**This is an interactive tool, not a scripting framework.** Each command is a separate Bash tool call. You read the output, think about what to do next, then run the next command.

```
1. Snapshot    →  see what's on screen, get @refs
2. Think       →  decide what to interact with
3. Act         →  click, fill, type, eval — read the "clicked ..." line
4. Re-snapshot →  observe the result
5. Repeat
```

**Never chain multiple qt-pilot commands in one Bash call.** Each command should be its own tool call so you can read the result before deciding the next action.

**Read what every action prints.** `click`, `fill`, `type`, `press --ref` and `scroll-to` print the element they acted on, e.g. `clicked @e11 [ThemedButton] "Keep Recording" at (1280,731)`. If that is not the element you meant, stop and re-snapshot. A non-zero exit code means nothing was done.

### Example: Login flow

```bash
# Step 1: See what's on screen
qt-pilot snapshot -i
```
Output: `@e1 [TextField] "Username" ... @e2 [TextField] "Password" ... @e3 [Button] "Sign In"`

```bash
# Step 2: Fill username
qt-pilot fill @e1 "admin"
```
Output: `filled @e1 [TextField] "Username" at (280,109) (field content verified)`

```bash
# Step 3: Fill password
qt-pilot fill @e2 "password"
```
Output: `filled @e2 [TextField] "Password" at (280,157) (masked Password field, now 8 chars) (field content verified)` — a password field's content is never printed.

```bash
# Step 4: Click sign in (by ref, or by its text)
qt-pilot click --text "Sign In"
```
Output: `clicked @e3 [Button] "Sign In" (text match 1 of 1) at (280,205)`

```bash
# Step 5: See what happened
qt-pilot snapshot -i
```
Output: `[page: dashboard] @e7 [Button] "Start Session" ...` — login worked.

## Commands

### Snapshot — Element Discovery

```bash
qt-pilot snapshot              # full visible QML tree
qt-pilot snapshot -i           # interactive elements only (recommended)
```

Output format:
```
[page: dashboard] [window: 1280x800]
@e1 [Button] "Start Session" (1098,107 150x44)
@e2 [Button] "View All" (1144,421 80x46)
@e9 [MouseArea] "Jane Doe | Last session 3 days ago" (40,300 600x72)
@e12 [Button] "Skip" (704,2044 120x44) [offscreen]
  [Text] "Welcome back, admin" (30,90)
```

- `-i` lists controls (buttons, `ItemDelegate`s, checkboxes, text fields, combo boxes, sliders, ...) **and** anything clickable through a `MouseArea` or `TapHandler` — e.g. list/card delegates. Items without their own text are labelled by the text inside them (`" | "`-joined, at most 8 parts then `...`).
- `[offscreen]` = no part visible right now (scrolled away, clipped, or outside the window); `[clipped]` = partly visible. You can still click them: qt-pilot scrolls them into view first (see below).
- `[disabled]`, `[checked]`, `[focused]` flag state.
- A password field (`echoMode` `Password`, `NoEcho` or `PasswordEchoOnEdit`) never shows its content: `@e2 [TextField] "•••• (masked: Password field, 7 chars)"`. An empty one shows its placeholder. The same stand-in appears in action output, labels, the screenshot legend and errors.
- Nor does any other item whose text shows that content — a wrapper such as a `LabeledTextField` whose `text` aliases the field's, a label bound to it: `@e5 [LabeledTextField] "•••• (masked: equals a Password field's content, 7 chars)"` (or `contains`, for longer text holding it).

### Screenshot

```bash
qt-pilot screenshot                     # save to <tempdir>/qt-pilot/, print path
qt-pilot screenshot ./shot.png          # save to specified path
qt-pilot screenshot --annotate          # with numbered badges on elements
```

Use screenshots when you need visual context (layout verification, checking colors, reading non-interactive text). Use snapshot for element discovery and interaction. The annotated legend marks elements with no visible part as `(offscreen: no badge drawn)`.

### Interaction

```bash
qt-pilot click @e1                      # click element (scrolled into view first)
qt-pilot click --text "Keep Recording"  # click the visible item with exactly this text
qt-pilot click --text "Delete" --nth 2  # second match in reading order
qt-pilot click --text "jane" --contains # case-insensitive substring
qt-pilot click 640 360                  # window coordinates (last resort)
qt-pilot scroll-to @e12                 # scroll into view without clicking
qt-pilot fill @e1 "hello"               # clear field + type text, verified
qt-pilot type @e1 "hello"               # type without clearing (append)
qt-pilot press Enter                    # press key
qt-pilot press Tab                      # tab to next field
qt-pilot press Ctrl+A                   # key with modifier
qt-pilot press Space --ref @e4          # focus @e4, then press (refused if disabled or behind a modal)
qt-pilot scroll down 300                # wheel-scroll at the window centre
```

What `click` guarantees:

- **Scrolled into view.** Every `ListView` / `ScrollView` / `Flickable` around the target is scrolled until the target is inside the window and not clipped — nested ones too, e.g. a list embedded below the fold of a scrolling page; the output says what was scrolled (`after scrolling ListView "devices" y 0->1080 after scrolling ScrollView "page" y 0->297`). The click lands in the centre of the visible part.
- **Delivered to the target.** qt-pilot works out which item would receive the press (the way Qt delivers it: topmost first, `Text`/`Label` let it through). If another item would get it — an overlay, a non-modal popup or tooltip, a scroll bar — the click is refused: `would go to @e38 [MouseArea], which covers it`. When the target is a non-clickable label (`--text` on a list row's `Label`), the receiver is reported instead: `-> received by @e19 [MouseArea] "Grace Hopper"`; if nothing there handles clicks, it fails.
- **Refused, not faked.** If the target cannot be made visible (outside the window with nothing to scroll, or clipped by a non-scrolling parent), is disabled, is behind an open modal popup, or was hidden/destroyed/relabelled by the app while it was being scrolled into view, the command exits 1 and nothing is clicked. Coordinates outside the window are refused too; coordinates inside it are clicked and the receiver is named.

**Click by text** (`--text`) matches text exactly (stripped). It reaches non-interactive labels too — e.g. a `Label` in a patient list whose row has a `MouseArea`; the click goes to whatever handles clicks there. 0 matches → error with near misses; several → error listing `--nth 1 ... --nth N` with positions and refs. Prefer `--text` when the label is unique: it does not depend on a ref being fresh. A Button and the label inside it count as one match. A non-clickable container (`Page`, section card) whose `title` holds the text never matches itself — the label that draws the title does; a title nothing draws is not visible text and does not match (the error says so). A password field's content is never matched, nor is any item's text that shows it (the error, or a `note:`, says how many such masked items were not searched): target them by `@ref`. Never search for a real password with `--text`: errors and the app's log repeat your query.

### QML Expression Evaluation

For app-specific actions that don't map to UI elements:

```bash
qt-pilot eval "navigateTo('patients')"
qt-pilot eval "Auth.login('admin', 'password')"
```

Prints the value (`undefined` for no value).

### Property Access

```bash
qt-pilot get @e1 text             # read element property
qt-pilot get @e1 enabled
qt-pilot get-context Auth.loggedIn
qt-pilot get-context window.currentPage
```

`get` is a read, not an action: it also works on a ref that went stale but whose item still exists (e.g. click a toggle, then `get @e7 text` to read its new label). It prints the value and a `note:` on stderr saying why the ref no longer matches its snapshot. Only a destroyed item is an error.

`get @e2 text` on a password field — or `get @e5 text` on a wrapper whose `text` shows the field's content — prints the masked stand-in (`•••• (masked: Password field, 7 chars)`) and a `note:`. To check what was typed, the length usually suffices (`fill` already verifies the content). Only if you really need the content: `qt-pilot get @e2 text --show-password` prints it in the clear (and the app logs that it was revealed) — do not use it on a real password, and never repeat a revealed password in your output. `eval` and `get-context` are not masked.

### Wait

```bash
qt-pilot wait --text "Recording saved" --timeout 30s   # until the text is visible
qt-pilot wait --text "Processing..." --gone --timeout 120s
qt-pilot wait @e12 --gone          # until that ref is stale (destroyed/hidden/relabelled/recycled)
qt-pilot wait @e1                  # until the element is visible
qt-pilot wait 2000                 # wait 2 seconds
```

`wait --timeout` is how long to wait: `30s`, `500ms`, or a bare number of **milliseconds** (default 5000). On timeout it exits 1 and says what it last saw. `--contains` works with `--text`.

### Status

```bash
qt-pilot status                   # connection check + window info
```

### Timeouts

The CLI waits 10 s for the probe to answer. A slow app (heavy page load, long `eval`) needs more:

```bash
qt-pilot --timeout 30 snapshot     # seconds; '500ms' / '30s' also accepted
qt-pilot snapshot --timeout 30     # same, after the subcommand (not for `wait`)
QT_PILOT_TIMEOUT=30 qt-pilot snapshot
```

Exit code 3 means the probe did not answer in time — the app may still carry the request out, so snapshot before retrying an action.

## Ref Lifecycle

Refs (`@e1`, `@e2`) are **bound to the element, its label and (in a list/repeater delegate) its model row at the time of the snapshot that issued them**:

- They are never renumbered or reused. Re-snapshotting keeps the ref of an unchanged element; new elements, and elements whose label or row changed or that were hidden in between, get new numbers.
- Using a ref whose element was destroyed, relabelled (e.g. "Start Recording" became "Stop Recording"), moved to another list row (recycled delegate, rows removed above it), or **hidden at any point since the snapshot — even if it is shown again now** (e.g. its page was switched away and back) fails:

  ```
  Error: stale ref @e11 [Button] "Keep Recording" (from snapshot 4): the item was hidden after that snapshot (it is not visible now) — take a new snapshot
  ```

  qt-pilot never clicks whatever now sits at the old position. **Take a new snapshot** (or use `--text`). `wait @eN` on such a ref fails at once: it can never come back.
- Typing into a field does not make its ref stale (a field's label is its placeholder).
- A card whose label includes live-updating text (a timer, "3 s ago") goes stale as soon as that text changes — click it with `--text` on a stable part of its text instead.
- `@objectName` refs (anything but `@eN`) are looked up by objectName each time and never go stale.

**Re-snapshot after** navigation, dialogs opening/closing, or any action that changes the visible UI.

## Port Configuration

```bash
QT_PILOT_PORT=9999 QT_PILOT=1 uv run my-app   # app side
qt-pilot --port 9999 status                      # CLI side
```

## Exit Codes

| Code | Meaning |
|------|---------|
| 0 | done |
| 1 | the probe refused or failed the request — nothing was done (stale ref, not visible, disabled, blocked by a modal or covered by another item, nothing clickable there, ambiguous/no text match, `wait` timed out, `fill` did not take) — or a usage error |
| 2 | cannot connect (app not running with `QT_PILOT=1`, wrong port) |
| 3 | no answer within `--timeout` |

## Troubleshooting

| Issue | Solution |
|-------|----------|
| "cannot connect to probe" | App not running with `QT_PILOT=1` |
| `stale ref ...` | The UI changed since that snapshot — re-snapshot, or use `--text` |
| "Ref @eN not found ... never issued" | Typo, or a ref from another app run — re-snapshot |
| `cannot make ... visible` | The element is outside the window / clipped and nothing can scroll it in — resize the window or reach it another way |
| `is behind the modal ...` | Close the dialog first (its buttons are clickable) |
| `would go to ..., which covers it` | Something lies over the element (popup, tooltip, overlay); close or move it — screenshot to see it |
| `nothing at (x,y) accepts a click` | The text you targeted is not clickable and nothing under it is; find the control that does the action |
| `is disabled` | The app disabled it — check what it is waiting for |
| `N visible items with text exactly ...` | Add `--nth N` from the listed candidates |
| `no visible item with text ...` | Check the near misses listed; long lists only create rows near the viewport — `scroll` the list, then retry |
| `did not answer ... within 10s` | Raise `--timeout` / `QT_PILOT_TIMEOUT` |
| Duplicate refs | StackView transition artifact — use the refs with `[focused]`, or wait and re-snapshot |

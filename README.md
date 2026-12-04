# qt-pilot

CLI automation for PySide6/QML apps — like Playwright, but for Qt Quick.

```
qt-pilot snapshot -i                 # list interactive elements with @refs
qt-pilot screenshot --annotate       # annotated screenshot
qt-pilot click @e1                   # click element (scrolls it into view first)
qt-pilot click --text "Save"         # click by visible text
qt-pilot fill @e1 "hello"            # type into field
qt-pilot wait --text "Saved" --timeout 10s
qt-pilot eval "doSomething()"        # run QML/JS expression
```

## Quick Start

### 1. Install

```bash
pip install qt-pilot
# or
uv add qt-pilot
```

### 2. Add to your app (2 lines)

```python
# In your main(), after engine.load():
from qt_pilot import install
install(engine)
```

### 3. Run your app with the probe enabled

```bash
QT_PILOT=1 python my_app.py
```

### 4. Use the CLI

```bash
qt-pilot status                    # check connection
qt-pilot snapshot -i               # interactive elements
qt-pilot screenshot --annotate     # annotated screenshot
qt-pilot click @e1                 # click
qt-pilot fill @e2 "hello world"    # type into field
```

## How It Works

qt-pilot embeds a lightweight probe (QObject + QTcpServer) into your running PySide6/QML app. The probe:

- Walks the QQuickItem visual tree to discover elements
- Captures screenshots via `QQuickWindow.grabWindow()`
- Injects mouse/keyboard events via `QTest` / `QApplication.sendEvent()`
- Evaluates QML/JavaScript expressions in the root context

The CLI (`qt-pilot`) is a separate process that talks to the probe over TCP on
`127.0.0.1` using JSON-RPC 2.0. The probe runs on the GUI thread, so every
request sees a consistent UI. Requests are handled one at a time (one that
arrives while another is scrolling a target into view is queued, never
nested); `wait` never blocks the GUI thread (see Waiting).

## Commands

| Command | Description |
|---------|-------------|
| `snapshot [-i]` | QML element tree with @refs (`-i` = interactive only) |
| `screenshot [path] [--annotate]` | Capture window as PNG (default: `<tempdir>/qt-pilot/`) |
| `click @ref` / `click --text T [--nth N] [--contains]` / `click X Y` | Click an element (scrolled into view first) or window coordinates |
| `scroll-to @ref` / `scroll-to --text T` | Scroll an element into view without clicking |
| `fill @ref "text"` | Clear + type text, then verify the field holds it |
| `type @ref "text"` | Type without clearing |
| `press Key [--ref @ref]` | Press key (e.g., `Enter`, `Tab`, `Ctrl+A`) |
| `scroll direction [amount]` | Wheel-scroll at the window centre |
| `eval "expression"` | Evaluate QML/JS on root object |
| `get @ref prop [--show-password]` | Read property from element (also through a stale-but-alive ref: the value is printed, a `note:` on stderr says why the ref no longer matches). A password field's content, or another item's property showing it, is printed masked unless `--show-password` is given (see Masked fields) |
| `get-context Path.prop` | Read context property (service) |
| `wait @ref \| ms \| --text T [--gone] [--timeout D]` | Wait for an element, visible text (or its disappearance), or a duration |
| `status` | Connection and window info |

Global options (before the subcommand; `--timeout` may also follow any subcommand except `wait`):

| Option | Env | Default | Meaning |
|--------|-----|---------|---------|
| `--port N` | `QT_PILOT_PORT` | 9718 | probe port |
| `--timeout D` | `QT_PILOT_TIMEOUT` | 10s | how long to wait for the probe to answer; `D` is seconds (> 0), or `500ms` / `2s`. It bounds a request, not the app's start-up: with nothing listening, the CLI fails at once |

Exit codes: `0` ok, `1` the probe refused or failed the request (stale ref,
not visible, ambiguous text, timeout of a `wait`, ...) or a usage error, `2`
cannot connect, `3` the probe did not answer within `--timeout`.

## Targeting

### Refs are bound to what you saw

`snapshot` gives interactive elements refs (`@e1`, `@e2`, ...). A ref is bound
to the item, **its label**, and — for an item inside a `ListView` / `GridView` /
`TableView` / `Repeater` delegate — **its model row**, at the time it was issued:

- Refs are never renumbered or reused. Taking another snapshot keeps the ref of
  an unchanged item, and gives new refs to new items and to items whose label
  or row changed or that were hidden in between.
- Acting on a ref fails with `stale ref @eN [...] "..." (from snapshot K): ... —
  take a new snapshot` when its item was destroyed, its label or delegate row
  changed (a view that recycles delegates — `reuseItems: true`, `TableView` —
  hands the same object to another row; removing a row above shifts the
  rows below), or it was **hidden or recycled at any time since** that
  snapshot. That last rule is sticky: a ref whose page was switched away and
  back stays stale, because what is shown there now may stand for something
  else. It never acts on whatever now occupies that number or that position.
- A text field's label is its placeholder, so `fill` does not invalidate its
  ref. Combo/spin boxes have no label (their text is a value).
- `@name` (anything other than `@eN`) looks up a visible item by `objectName`
  each time.

Every action prints what it acted on:

```
clicked @e11 [ThemedButton] "Keep Recording" at (1280,731)
clicked @e75 [Button] "Skip" at (704,1100) after scrolling ScrollView "feedback" y 0->974
```

### Scrolled, clipped and off-window items

Before `click` / `fill` / `type` / `scroll-to`, the target is scrolled into view:
every `Flickable` / `ListView` / `ScrollView` ancestor is scrolled (clamped to its
content) until the item lies inside the window and inside every clipping
ancestor. Nested scrollers are handled from the inside out — a list embedded
below the fold of a scrolling page is first scrolled within its own bounds,
then the page brings the list in — at any nesting depth. The click lands in the
centre of the visible part. If the item cannot
be made visible (outside the window with nothing to scroll, clipped by a
non-scrolling `clip: true` parent), the command fails and nothing is clicked.
Coordinates outside the window are refused too. Snapshot lines mark such items
`[offscreen]` (no visible part) or `[clipped]` (partly visible).

A click is also refused when the target is disabled, sits behind an open
modal popup (it would land on the popup), or would be received by some other
item: an overlay with a `MouseArea`, a non-modal popup or tooltip covering it,
a scroll bar over its centre. qt-pilot finds the receiver the way Qt delivers a
press — topmost first in paint order, skipping hidden and disabled subtrees,
`Text`/`Label` (they only take presses on links) and non-interactive
`Flickable`s. (An item that rejects a press at run time, e.g. with
`mouse.accepted = false` in `onPressed`, is assumed to take it.) If scrolling
the target into view hid, destroyed or relabelled it (app code runs while
scrolling), the action is refused too. `press KEY --ref @eN` is refused for a
disabled target or one behind an open modal popup, like a click: a user could
not give it keyboard focus either.

A non-clickable `--text` match (a `Label` in a list row) is clicked through
whatever handles clicks at that spot, and the output names it:

```
clicked [Text] "Grace Hopper" (text match 1 of 1) at (556,247) -> received by @e19 [MouseArea] "Grace Hopper"
```

If nothing there handles clicks, the command fails. Coordinate clicks name
their receiver too (`-> no item accepts a click there` when there is none) but
are not refused: clicking empty space is how a popup is dismissed.

### Click by text

`click --text "Keep Recording"` clicks the visible item whose text is exactly
that string. Visible means not hidden and non-zero size — items scrolled out of
view count and are scrolled in. With 0 or more than 1 match the command fails
and lists the candidates in reading order (top-to-bottom, left-to-right);
`--nth N` (1-based) picks one, `--contains` switches to a case-insensitive
substring match.

- Clickable items match on any text property (`text`, `placeholderText`,
  `title`, ...).
- Non-clickable items match only when they draw the text themselves (`Text`,
  `Label`, `TextInput`, `TextEdit`), e.g. a `Label` inside a list delegate — the
  click goes to whatever handles clicks at that spot. A `Page`, `GroupBox` or
  custom card whose `title` / `label` property holds the text is never the
  match (its centre could be anything); the label that draws the title is. A
  title that nothing draws is not on screen and does not match: the
  no-match error lists such holders, and when another item matched, a `note:`
  on stderr says how many were not considered.

The same text often appears at several nesting levels (a `Button` and the
label inside it). Such nested duplicates count once: a non-clickable match
inside a clickable one, or containing one, is folded into the clickable one;
of two nested non-clickable matches the inner one (where the text is drawn) is
kept.

### What `snapshot -i` lists

Controls (anything derived from `AbstractButton` — `Button`, `ItemDelegate`,
`CheckBox`, `MenuItem`, ... — text inputs, combo/spin boxes, sliders, scroll
bars, and classes ending in those names), plus any item that accepts clicks
through a `MouseArea` (left button accepted) or an enabled `TapHandler`. Items
without text of their own are labelled by their descendants' text joined with
`" | "` (a `MouseArea` that fills its parent uses the parent's text); at most 8
parts, then `...`. A password field's content is never shown, nor is any
item's text that shows it (see below).

### Masked fields

A `TextField` / `TextInput` whose `echoMode` is not `Normal` — `Password`,
`NoEcho`, `PasswordEchoOnEdit` — is a masked field. Its content (`text`, and
`displayText`, which a `PasswordEchoOnEdit` field shows in the clear while it
is being edited) is not printed or logged by snapshots, actions, `wait` or
`get` unless you ask for it with `get --show-password` (`eval` and
`get-context` are the exceptions, see below); wherever qt-pilot would show
it, it shows a stand-in that says it is masked and how long the content is:

```
@e2 [TextField] "•••• (masked: Password field, 7 chars)" (20,108 360x40)
filled @e2 [TextField] "Password" at (200,128) (masked Password field, now 7 chars) (field content verified)
```

The content is masked where other items show it too. A component that wraps
a password field usually exposes its text (`property alias text:
field.text` — the shape of a `LabeledTextField`), and a label can be bound to
it. Every text-like property (`text`, `placeholderText`, `title`, `label`,
...) of any item is compared with the content of every masked field in the
app's windows — hidden ones too (a page switched away, a closed popup): a
value equal to a field's content (stripped, case-insensitively), or one that
contains it when the content is at least 4 characters long, is replaced by a
stand-in that says why:

```
@e5 [LabeledTextField] "•••• (masked: equals a Password field's content, 7 chars)" (20,90 360x61)
[Text] "•••• (masked: contains a Password field's content, 19 chars)" (20,300)
```

A shorter content (1 to 3 characters, a password being typed) masks only
text equal to it: masking every text containing it would mask most of the UI.

- Everywhere: snapshots, the annotated screenshot legend, what an action says
  it acted on, composite labels of a clickable row that holds the field or a
  wrapper, `wait` output, stale-ref notes, and errors and the probe's log of
  them (a `fill` the field does not take reports lengths, not text). An
  empty masked field shows its placeholder, like any field.
- Text matching (`--text`, `wait --text`) never compares masked text — a
  masked field's content, or an item's text that shows it: such an item is
  never clicked, listed, or said to hold the text, so guessing the content
  right gets the same answer as guessing it wrong. When masked items were
  skipped, the no-match error, the `wait` timeout and a `note:` on stderr say
  how many; target such an item by `@ref`. The text you pass to `--text` is
  your own: errors repeat it, and so does the probe's log of a failed
  request, so do not search for a real password.
- `get @ref text` (also `displayText`, `selectedText`, `preeditText`) of a
  masked field, and `get @ref <prop>` of any item whose value shows a masked
  field's content (`get @loginWrapper text`), print the stand-in, with a
  `note:` on stderr. `--show-password` prints the real value instead; the
  note then says it was printed in the clear, and the probe logs that it was
  revealed (never the value). On anything else the flag changes nothing, and
  a note says so.
- The echo mode is read each time (a "show password" toggle that switches a
  field to `Normal` shows its text from then on). If it cannot be read, the
  field is treated as masked (`masked: echoMode unreadable`) and a warning
  is logged.
- `eval` and `get-context` are not masked: they print whatever the
  expression or the context property holds (a service that stores a typed
  password prints it). `TextArea` / `TextEdit` have no echo mode and are
  never masked.
- A screenshot is the window's pixels and is not altered: a `Password` field
  shows its bullets there, but a `PasswordEchoOnEdit` field that is being
  edited shows its content, as it does on screen, and so does any label that
  shows it.

### Waiting

```bash
qt-pilot wait --text "Saved" --timeout 10s        # until visible
qt-pilot wait --text "Saving..." --gone            # until no longer visible
qt-pilot wait @e12 --gone                          # until stale (destroyed/hidden/relabelled/recycled)
qt-pilot wait 500                                  # fixed 500 ms
```

`wait --timeout` is the wait itself (bare numbers are milliseconds, default
5000); the CLI allows that long on top of the RPC `--timeout`. Waiting for a
stale `@eN` to appear fails at once — it can never come back (a hidden item
that is shown again needs a new snapshot, see above).

A wait does not block the app: the probe checks the condition from a timer
while the app's event loop keeps running (rendering, timers, queued signals),
and answers when it holds or times out. A check walks the visible tree, so
checks are at least 50 ms apart and at least three times the last check's cost
apart — the probe never takes more than about a quarter of the GUI thread, even
during a long wait in a live session. Other requests are answered meanwhile.
If the client goes away (Ctrl-C, its own timeout), the wait is cancelled;
`status` shows `pending_requests`.

Lists that recycle delegates (`reuseItems: true`, `TableView`) keep pooled
delegates alive but culled (not drawn, no input) at their old positions; Qt
offers no way to tell them from live ones, so they can show up as `[offscreen]`
snapshot items and text matches. Acting on one scrolls its old position into
view, where the view puts a live delegate; a ref fails if that hands the
object to another row.

## JSON-RPC

One request per line on `127.0.0.1:<port>`:

```json
{"jsonrpc": "2.0", "id": 1, "method": "click", "params": {"text": "Skip"}}
```

Methods: `snapshot`, `screenshot`, `click` (`ref` | `text` [+ `nth`, `contains`]),
`click_coord` (`x`, `y`), `scroll_to` (like `click`), `fill`, `type_text`,
`press`, `scroll`, `eval`, `get`, `get_context`, `wait` (`ref` | `ms` | `text`
[+ `gone`, `contains`, `timeout` in ms]), `status`. Action results describe the
target: `{"ok": true, "ref", "cls", "label", "x", "y", "visible_rect",
"clipped", "scrolled": [{"flickable", "axis", "from", "to"}], "match",
"received_by"}` (`received_by` — `{"ref", "cls", "label"}` — only when an item
other than the target takes the click); `fill` / `type_text` on a masked field
add `"masked": {"echo_mode", "chars"}`. A text target's `match` is `{"index",
"of", "folded", "undrawn", "masked"}`, `masked` counting the masked items whose
text was not searched (masked fields with content, and items whose text shows
such a field's content); a `wait` for text adds `"masked"` when it is not 0.
`get` (`ref`, `prop`, optional `show_password`, which must be `true` or `false`:
anything else is an error, never a reveal) returns `{"value"}`, plus
`"masked": "<echo mode>"` when the value is a stand-in or `"revealed": "<echo
mode>"` when `show_password` returned the real value — with `"held": "equals"
| "contains"` when that value is another item's property showing a masked
field's content rather than the field's own — and `"stale": [reasons]` and
`"ref_was"` when the ref no longer matches its snapshot (only a destroyed item
is an error). Errors carry
`{"code": -32000, "message", "data": {"kind"}}` where `kind` is one of
`stale_ref`, `not_visible`, `blocked`, `disabled`, `not_clickable`, `no_match`,
`ambiguous`, `target`, or a Python exception name. Unparseable lines get a
`-32700` parse error.

## Requirements

- **Host app**: PySide6 >= 6.6 (Qt Quick)
- **CLI**: Python >= 3.10 (stdlib only, no extra dependencies)
- Linux, Windows and macOS; nothing is POSIX-only. The CLI writes UTF-8 to pipes
  and files on every platform, whatever the locale or Windows code page
  (consoles get native Unicode); an explicit `PYTHONIOENCODING` overrides that.

## Development

```bash
uv sync --extra dev
uv run python -m pytest tests -q
```

The end-to-end tests start `tests/run_test_app.py` (`tests/test_app.qml`) on
Qt's `offscreen` platform and drive it through the real CLI.

## License

MIT

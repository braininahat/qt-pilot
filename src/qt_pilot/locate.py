"""Locating QML items: descriptions, visibility, scrolling into view, text search.

Everything here runs on the GUI thread (the probe server lives there) and
works on live ``QQuickItem`` wrappers. Nothing is platform specific.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Iterator

from PySide6.QtCore import QMetaObject, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlContext, QQmlEngine, QQmlExpression
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtWidgets import QApplication
from shiboken6 import getCppPointer, isValid

log = logging.getLogger(__name__)

# Qt Quick Controls types that accept user interaction (matched as a suffix of
# the display class, so app-specific subclasses like "ThemedButton" count).
INTERACTIVE_SUFFIXES = frozenset({
    "Button", "TextField", "TextInput", "TextArea",
    "ComboBox", "CheckBox", "Switch", "Slider",
    "SpinBox", "RadioButton", "TabButton", "MenuItem",
    "ScrollBar", "Dial", "RangeSlider", "Tumbler",
})

# C++ base classes of interactive controls, matched with QObject.inherits()
# so QML components whose names don't end in a known suffix still count
# (e.g. ItemDelegate subclasses, a "PatientRow" built on AbstractButton).
INTERACTIVE_BASES = (
    "QQuickAbstractButton",  # Button, ItemDelegate, CheckBox, MenuItem, ...
    "QQuickTextInput",       # TextField, TextInput
    "QQuickTextEdit",        # TextArea, TextEdit
    "QQuickComboBox", "QQuickSlider", "QQuickRangeSlider", "QQuickSpinBox",
    "QQuickScrollBar", "QQuickDial", "QQuickTumbler",
)

# QML properties that commonly hold user-visible text, in priority order.
TEXT_PROPS = ("text", "placeholderText", "currentText", "displayText",
              "title", "label", "description")
# Of those, the ones that hold *state* (the current value) rather than a
# label; they are shown in snapshots but never used as identity labels.
STATE_PROPS = frozenset({"currentText", "displayText"})

LABEL_SEPARATOR = " | "
LABEL_MORE = "..."     # appended as a last part when a label was capped
LABEL_MAX_PARTS = 8    # descendant texts used for a composite label
DISPLAY_LABEL_MAX = 80


# ----------------------------------------------------------------------------
# Errors — each has a ``kind`` the server reports in the JSON-RPC error data
# ----------------------------------------------------------------------------

class TargetError(ValueError):
    """The requested target cannot be acted on."""

    kind = "target"


class StaleRefError(TargetError):
    kind = "stale_ref"


class NotVisibleError(TargetError):
    kind = "not_visible"


class BlockedError(TargetError):
    kind = "blocked"


class DisabledError(TargetError):
    kind = "disabled"


class NotClickableError(TargetError):
    kind = "not_clickable"


class NoMatchError(TargetError):
    kind = "no_match"


class AmbiguousError(TargetError):
    kind = "ambiguous"


# ----------------------------------------------------------------------------
# Item description
# ----------------------------------------------------------------------------

@dataclass
class Desc:
    """What an item is, as far as targeting is concerned."""

    cls: str                 # display class, e.g. "Button", "MouseArea"
    text: str | None         # text shown in snapshots (may be truncated)
    label: str | None        # identity label: compared to detect stale refs
    kind: str | None         # "control" | "MouseArea" | "TapHandler" | None


def item_key(item: QQuickItem) -> int:
    """Identity of the underlying C++ object."""
    return int(getCppPointer(item)[0])


def display_cls(item: QQuickItem) -> str:
    cls = item.metaObject().className()
    name = cls.split("_QMLTYPE_")[0]      # "LoginPage_QMLTYPE_42" -> "LoginPage"
    name = name.rsplit("::", 1)[-1]       # "QQuick::Button" -> "Button"
    if name.startswith("QQuick") and len(name) > len("QQuick"):
        name = name[len("QQuick"):]       # "QQuickMouseArea" -> "MouseArea"
    return name


def is_shown(item: QQuickItem) -> bool:
    """Effectively visible (all ancestors visible) and non-zero size."""
    return item.isVisible() and item.width() > 0 and item.height() > 0


def is_text_input(item: QQuickItem) -> bool:
    return item.inherits("QQuickTextInput") or item.inherits("QQuickTextEdit")


# ----------------------------------------------------------------------------
# Masked fields (TextInput.echoMode other than Normal)
# ----------------------------------------------------------------------------

# QQuickTextInput::EchoMode values, by name.
ECHO_MODES = {0: "Normal", 1: "NoEcho", 2: "Password", 3: "PasswordEchoOnEdit"}
ECHO_UNREADABLE = "unreadable"   # treated as masked
MASK_BULLETS = "••••"
# Properties of a single-line field that hold its content, or show it (a
# PasswordEchoOnEdit field's displayText while it is being edited).
CONTENT_PROPS = frozenset({"text", "displayText", "selectedText", "preeditText"})
# The "property" own_text() names for a stand-in text — a masked field's, or
# that of an item showing a masked field's content (see ``held_secret``): it
# is not the item's text, and text search never matches against it.
MASKED_PROP = "text (masked)"
# A masked field's content shown by another item — a wrapper whose `text` is
# an alias of the field's (`property alias text: field.text`), a binding that
# mirrors it, a label that repeats it — is masked there too. A text-like value
# equal to a masked field's content (both stripped and case-folded) is masked
# whatever its length; a value that contains the content is masked when the
# content has at least this many characters (a shorter one, a password being
# typed, would mask most of the UI).
HELD_MIN_CHARS = 4

# What ``masked_contents()`` returns: the content (stripped, case-folded) of
# every masked field that has content -> that field's echo mode.
Secrets = dict[str, str]


def echo_mode(item: QQuickItem) -> str | None:
    """Name of a single-line field's ``echoMode``; None for any other item.

    ``item.property("echoMode")`` raises (PySide has no converter for the
    enum type), so the mode is read by a QML expression scoped to the item,
    in a fresh empty context so that no QML id or context property named
    ``echoMode`` can stand in for the item's own property. If it still
    cannot be read, the mode is ``ECHO_UNREADABLE`` — a masked field, so
    nothing is shown — and a warning is logged.
    """
    if not item.inherits("QQuickTextInput"):
        return None
    ctx = None
    node: QQuickItem | None = item
    while ctx is None and node is not None:
        ctx = QQmlEngine.contextForObject(node)
        node = node.parentItem()
    if ctx is None:
        log.warning("qt-pilot: cannot read echoMode of a %s (no QML context); "
                    "its text is masked", display_cls(item))
        return ECHO_UNREADABLE
    scope = QQmlContext(ctx)
    expr = QQmlExpression(scope, item, "echoMode")
    value, undefined = expr.evaluate()
    error = expr.error().toString() if expr.hasError() else None
    del expr, scope
    mode = ECHO_MODES.get(value) if isinstance(value, int) and not undefined else None
    if mode is None:
        log.warning("qt-pilot: cannot read echoMode of a %s (%s); its text is masked",
                    display_cls(item), error or f"got {value!r}")
        return ECHO_UNREADABLE
    return mode


def is_masked_mode(mode: str | None) -> bool:
    """Whether an ``echo_mode()`` result means the field's content is hidden
    (Password, NoEcho, PasswordEchoOnEdit — or an unreadable echoMode)."""
    return mode is not None and mode != "Normal"


def mask(mode: str, chars: int) -> str:
    """What is shown instead of a masked field's content: it says it is masked."""
    what = "echoMode unreadable" if mode == ECHO_UNREADABLE else f"{mode} field"
    return f"{MASK_BULLETS} (masked: {what}, {chars} char{'' if chars == 1 else 's'})"


def mask_held(how: str, mode: str, chars: int | None = None) -> str:
    """What is shown instead of a value that ``how`` ("equals" / "contains")
    a masked field's content: it says it is masked, and why."""
    whose = ("an echoMode-unreadable field" if mode == ECHO_UNREADABLE
             else f"a {mode} field")
    size = "" if chars is None else f", {chars} char{'' if chars == 1 else 's'}"
    return f"{MASK_BULLETS} (masked: {how} {whose}'s content{size})"


def held_secret(value: str, secrets: Secrets) -> tuple[str, str] | None:
    """Whether ``value`` shows a masked field's content (see ``HELD_MIN_CHARS``).

    Returns ``("equals", mode)`` or ``("contains", mode)`` — ``mode`` being
    the echo mode of a field holding that content — or None.
    """
    folded = value.strip().casefold()
    if not folded:
        return None
    mode = secrets.get(folded)
    if mode is not None:
        return "equals", mode
    for content, mode in secrets.items():
        if len(content) >= HELD_MIN_CHARS and content in folded:
            return "contains", mode
    return None


def masked_label(value: str | None, secrets: Secrets) -> str | None:
    """``value`` as it may be printed: ``mask_held(...)`` if it shows a
    masked field's content, else unchanged."""
    if not value:
        return value
    held = held_secret(value, secrets)
    return mask_held(*held, len(value.strip())) if held is not None else value


def _quick_windows(item: QQuickItem | None) -> list[QQuickWindow]:
    """Every Qt Quick window of the app, and ``item``'s window."""
    windows = [w for w in QGuiApplication.topLevelWindows() if isinstance(w, QQuickWindow)]
    own = item.window() if item is not None and isValid(item) else None
    if own is not None and all(item_key(w) != item_key(own) for w in windows):
        windows.append(own)
    return windows


def _window_items(window: QQuickWindow) -> Iterator[QQuickItem]:
    """Every item of ``window``, shown or not, each once: its visual tree
    (view delegates are only there) and its QObject tree (the content of a
    closed Popup is only there).

    Walked with ``childItems()`` / ``children()``, never ``findChildren()``:
    that makes the window's Python wrapper the parent of every wrapper it
    returns, and PySide invalidates the window's wrapper from time to time
    (see ``Probe._window``), taking all of those with it — the probe's refs
    would then read as destroyed and miss being hidden.
    """
    seen: set[int] = set()
    stack: list[QObject] = [window.contentItem(), *window.children()]
    while stack:
        node = stack.pop()
        if not isValid(node):
            continue
        key = item_key(node)  # type: ignore[arg-type]
        if key in seen:
            continue
        seen.add(key)
        if isinstance(node, QQuickItem):
            yield node
            stack.extend(node.childItems())
        stack.extend(node.children())


def masked_contents(item: QQuickItem | None = None) -> Secrets:
    """Content of every masked field that has content, in every Qt Quick
    window of the app (and ``item``'s window).

    Hidden fields count — a closed popup's, a page switched away: their
    content can still be shown by a visible item bound to it. Callers that
    read many items collect this once and pass it on.
    """
    secrets: Secrets = {}
    for window in _quick_windows(item):
        for node in _window_items(window):
            if not node.inherits("QQuickTextInput"):
                continue
            mode = echo_mode(node)
            if not is_masked_mode(mode):
                continue
            content = (node.property("text") or "").strip().casefold()
            if content:
                secrets.setdefault(content, mode)  # type: ignore[arg-type]
    return secrets


def _enum_value(val: object) -> int:
    return val.value if hasattr(val, "value") else int(val)  # type: ignore[arg-type]


# A single-line field's on-screen text is its displayText (an input mask's
# placeholders, say), never its raw text.
_TEXT_INPUT_PROPS = ("displayText",) + tuple(
    p for p in TEXT_PROPS if p not in ("text", "displayText"))
# A masked field without content shows its placeholder (and other labels).
_MASKED_INPUT_PROPS = tuple(p for p in TEXT_PROPS if p not in CONTENT_PROPS)


def own_text(item: QQuickItem, secrets: Secrets | None = None,
             ) -> tuple[str | None, str | None]:
    """First non-empty text-like property and its name.

    A masked field (see ``echo_mode``) with content returns ``mask(...)`` —
    never its content, nor its displayText (a PasswordEchoOnEdit field shows
    its content while it is being edited) — under the name ``MASKED_PROP``.
    Any other value that shows a masked field's content (see
    ``held_secret``) returns ``mask_held(...)``, also under ``MASKED_PROP``.
    ``secrets`` is ``masked_contents()``, collected here when not given.
    """
    if item.inherits("QQuickTextInput"):
        mode = echo_mode(item)
        if is_masked_mode(mode):
            content = item.property("text") or ""
            if content:
                return mask(mode, len(content)), MASKED_PROP  # type: ignore[arg-type]
            props: tuple[str, ...] = _MASKED_INPUT_PROPS
        else:
            props = _TEXT_INPUT_PROPS
    else:
        props = TEXT_PROPS
    for prop in props:
        try:
            val = item.property(prop)
        except RuntimeError:
            # A property of a type PySide cannot convert is not a string,
            # so it is not text: nothing is lost by moving on.
            continue
        if val and isinstance(val, str) and val.strip():
            if secrets is None:
                secrets = masked_contents(item)
            held = held_secret(val, secrets)
            if held is not None:
                return mask_held(*held, len(val.strip())), MASKED_PROP
            return val.strip(), prop
    return None, None


def handler_kind(item: QQuickItem) -> str | None:
    """How an item accepts clicks, or None if it does not."""
    if any(item.inherits(base) for base in INTERACTIVE_BASES):
        return "control"
    if any(display_cls(item).endswith(s) for s in INTERACTIVE_SUFFIXES):
        return "control"
    if item.inherits("QQuickMouseArea"):
        buttons = item.property("acceptedButtons")
        if buttons is not None and _enum_value(buttons) & _enum_value(Qt.MouseButton.LeftButton):
            return "MouseArea"
        return None
    for child in item.children():
        if child.inherits("QQuickTapHandler") and child.property("enabled"):
            return "TapHandler"
    return None


def descendant_texts(item: QQuickItem, skip: QQuickItem | None = None,
                     limit: int = LABEL_MAX_PARTS, secrets: Secrets | None = None,
                     ) -> list[str]:
    """Visible text of ``item``'s descendants in tree order (as ``own_text``
    gives it: masked content stays masked).

    A descendant repeating its nearest text-bearing ancestor's text (a
    Button's inner label) is not repeated. At most ``limit`` texts are
    collected; if there are more, the list ends with ``LABEL_MORE`` so the
    cap is visible (and the walk stops early — a MouseArea covering a whole
    page would otherwise read the entire page on every snapshot).
    """
    out: list[str] = []
    known = masked_contents(item) if secrets is None else secrets

    def walk(node: QQuickItem, parent_text: str | None) -> bool:
        for child in node.childItems():
            if skip is not None and child is skip:
                continue
            if not isValid(child) or not is_shown(child):
                continue
            text, _ = own_text(child, known)
            if text and text != parent_text:
                if len(out) == limit:
                    out.append(LABEL_MORE)
                    return False
                out.append(text)
            if not walk(child, text or parent_text):
                return False
        return True

    walk(item, None)
    return out


def _fills_parent(item: QQuickItem, parent: QQuickItem) -> bool:
    return (abs(item.x()) < 1 and abs(item.y()) < 1
            and abs(item.width() - parent.width()) < 1
            and abs(item.height() - parent.height()) < 1)


def describe(item: QQuickItem, secrets: Secrets | None = None) -> Desc:
    """Class, display text, identity label and click-handler kind of an item.

    Identity label rules (used to detect that a ref no longer means what it
    meant when it was issued):

    * Text inputs: their ``placeholderText`` — never the typed ``text``, so
      filling a field does not invalidate its ref. (Their display text is
      what they show; a masked field's is ``mask(...)``, see ``own_text``.)
    * Value controls (ComboBox, SpinBox): no label — ``currentText`` /
      ``displayText`` are state, not identity.
    * Other items: their own text; for clickable items without one, the text
      of their visible descendants joined with " | " — and, for a MouseArea
      with no text of its own that exactly fills its parent (the usual
      ``MouseArea { anchors.fill: parent }`` delegate), the parent's.

    Text and label never hold a masked field's content: it is masked as in
    ``own_text``. ``secrets`` is ``masked_contents()``, collected here when
    not given.
    """
    if secrets is None:
        secrets = masked_contents(item)
    cls = display_cls(item)
    kind = handler_kind(item)
    text, prop = own_text(item, secrets)

    if is_text_input(item):
        placeholder = item.property("placeholderText")
        label = (masked_label(placeholder.strip(), secrets)
                 if isinstance(placeholder, str) and placeholder.strip() else None)
    elif prop in STATE_PROPS:
        label = None
    else:
        label = text

    if text is None and kind is not None:
        parts = descendant_texts(item, secrets=secrets)
        parent = item.parentItem()
        if (not parts and kind == "MouseArea" and parent is not None
                and _fills_parent(item, parent)):
            parts = descendant_texts(parent, skip=item, secrets=secrets)
        if parts:
            label = LABEL_SEPARATOR.join(parts)
            text = label

    if text is not None and len(text) > DISPLAY_LABEL_MAX:
        text = text[:DISPLAY_LABEL_MAX - 3] + "..."
    return Desc(cls=cls, text=text, label=label, kind=kind)


def delegate_index(item: QQuickItem) -> int | None:
    """Model row of the view / Repeater delegate ``item`` belongs to, or None.

    Read as the name ``index`` seen from the item's QML context: the
    delegate context's ``index``, or a delegate root's required ``index``
    property. Views that reuse delegates (``reuseItems``, TableView) change
    it when they hand the same object to another row. (Outside delegates it
    is whatever ``index`` the enclosing QML scope defines, if anything —
    constant, so harmless. ``QQmlContext.contextObject()`` would tell the two
    apart but is not used: under PySide it can destroy QML objects.)
    """
    ctx = QQmlEngine.contextForObject(item)
    if ctx is None:
        return None
    value = ctx.contextProperty("index")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def view_attachments(item: QQuickItem) -> list[QObject]:
    """ListView/GridView attached objects of the delegates ``item`` is in.

    Their ``pooled`` signal says the view recycled the delegate: it is
    culled (still "visible", but skipped by input and rendering) and will be
    handed to another row. Only delegate roots — children of a view's
    content item — are searched, so this stays cheap in long lists.
    """
    out: list[QObject] = []
    node: QQuickItem | None = item
    while node is not None:
        parent = node.parentItem()
        view = parent.parentItem() if parent is not None else None
        if view is not None and view.inherits("QQuickItemView"):
            out.extend(c for c in node.children() if c.inherits("QQuickItemViewAttached"))
        node = parent
    return out


def describe_flickable(flick: QQuickItem) -> str:
    """Human-readable name of a scrollable container."""
    host = flick
    parent = flick.parentItem()
    if (display_cls(flick) == "Flickable" and parent is not None
            and parent.inherits("QQuickScrollView")):
        host = parent  # the Flickable a ScrollView wraps: name the ScrollView
    name = display_cls(host)
    if host.objectName():
        return f'{name} "{host.objectName()}"'
    return name


# ----------------------------------------------------------------------------
# Geometry and visibility
# ----------------------------------------------------------------------------

def scene_rect(item: QQuickItem) -> QRectF:
    return item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))


def window_rect(item: QQuickItem) -> QRectF:
    window = item.window()
    if window is None:
        raise NotVisibleError("item is not in a window")
    return QRectF(0, 0, window.width(), window.height())


def clips_children(item: QQuickItem) -> bool:
    """Children outside this item's bounds are not visible/reachable.

    Flickables count even with ``clip: false``: their content outside the
    viewport is scrolled away, and whatever is drawn there belongs to the
    neighbouring UI as far as a click is concerned.
    """
    return item.clip() or item.inherits("QQuickFlickable")


def ancestors(item: QQuickItem) -> Iterator[QQuickItem]:
    parent = item.parentItem()
    while parent is not None:
        yield parent
        parent = parent.parentItem()


def is_ancestor(candidate: QQuickItem, item: QQuickItem) -> bool:
    return any(a is candidate for a in ancestors(item))


def visible_rect(item: QQuickItem) -> tuple[QRectF, QQuickItem | None]:
    """Part of ``item`` that is on screen, in scene coordinates.

    Returns the rect (possibly empty) and the innermost ancestor that cut it
    away entirely (None if nothing did, or the window did).
    """
    rect = scene_rect(item).intersected(window_rect(item))
    culprit = None
    for anc in ancestors(item):
        if clips_children(anc):
            clipped = rect.intersected(scene_rect(anc))
            if clipped.isEmpty() and not rect.isEmpty():
                culprit = anc
            rect = clipped
    return rect, culprit


def _viewport_in(flick: QQuickItem) -> QRectF:
    """Part of a flickable's viewport that is itself on screen, in its coords."""
    rect = scene_rect(flick).intersected(window_rect(flick))
    for anc in ancestors(flick):
        if clips_children(anc):
            rect = rect.intersected(scene_rect(anc))
    return flick.mapRectFromScene(rect)


def _bounds(flick: QQuickItem, axis: str) -> tuple[float, float]:
    if axis == "y":
        origin, size = flick.property("originY"), flick.property("contentHeight")
        lead, trail, view = flick.property("topMargin"), flick.property("bottomMargin"), flick.height()
    else:
        origin, size = flick.property("originX"), flick.property("contentWidth")
        lead, trail, view = flick.property("leftMargin"), flick.property("rightMargin"), flick.width()
    lo = origin - lead
    hi = origin + size + trail - view
    return lo, max(lo, hi)


def _needed_shift(lo_edge: float, hi_edge: float, view_lo: float, view_hi: float) -> float:
    """Content offset change that brings [lo_edge, hi_edge] inside the view."""
    if hi_edge - lo_edge > view_hi - view_lo:  # bigger than the view: centre it
        return (lo_edge + hi_edge) / 2 - (view_lo + view_hi) / 2
    if lo_edge < view_lo:
        return lo_edge - view_lo
    if hi_edge > view_hi:
        return hi_edge - view_hi
    return 0.0


@dataclass
class ScrollRecord:
    flickable: str
    axis: str
    start: float
    end: float

    def as_dict(self) -> dict:
        # "+ 0.0" turns a -0.0 content offset into 0.0
        return {"flickable": self.flickable, "axis": self.axis,
                "from": round(self.start, 1) + 0.0, "to": round(self.end, 1) + 0.0}


def _scroll_into(flick: QQuickItem, rect: QRectF, view: QRectF,
                 records: dict[tuple[int, str], ScrollRecord]) -> bool:
    """Scroll ``flick`` so ``rect`` (in its coordinates) lies inside ``view``.

    Content offsets are clamped to the flickable's real extent, so this
    never over-scrolls. Returns whether anything moved.
    """
    moved = False
    for axis in ("y", "x"):
        if axis == "y":
            shift = _needed_shift(rect.top(), rect.bottom(), view.top(), view.bottom())
            prop = "contentY"
        else:
            shift = _needed_shift(rect.left(), rect.right(), view.left(), view.right())
            prop = "contentX"
        if abs(shift) < 0.5:
            continue
        lo, hi = _bounds(flick, axis)
        start = float(flick.property(prop))
        end = min(max(start + shift, lo), hi)
        if abs(end - start) < 0.5:
            continue
        flick.setProperty(prop, end)
        moved = True
        key = (item_key(flick), axis)
        if key in records:
            records[key].end = end
        else:
            records[key] = ScrollRecord(describe_flickable(flick), axis, start, end)
    return moved


def _reveal_pass(item: QQuickItem, records: dict[tuple[int, str], ScrollRecord]) -> bool:
    """One innermost-to-outermost pass over ``item``'s ancestors.

    The target starts as the item's rect. Each scrollable ancestor is
    scrolled so the target lies in its on-screen viewport — or, when that
    flickable is itself entirely off screen (a list below the page's fold),
    in its own full viewport, leaving it to the outer scrollers to bring the
    flickable in. Each clipping ancestor then cuts the target down to the
    part it can show, so outer scrollers aim at where the item will actually
    be visible, not at its position far outside an inner list's bounds.
    Returns whether anything moved.
    """
    moved = False
    node, rect = item, QRectF(0, 0, item.width(), item.height())
    for anc in ancestors(item):
        r = node.mapRectToItem(anc, rect)
        if anc.inherits("QQuickFlickable"):
            view = _viewport_in(anc)
            if view.isEmpty():
                view = QRectF(0, 0, anc.width(), anc.height())
            if _scroll_into(anc, r, view, records):
                moved = True
                r = node.mapRectToItem(anc, rect)  # the content moved under it
        if clips_children(anc):
            r = r.intersected(QRectF(0, 0, anc.width(), anc.height()))
            if r.isEmpty():
                return moved  # nothing of it can show through this ancestor
        node, rect = anc, r
    return moved


def ensure_visible(item: QQuickItem) -> list[ScrollRecord]:
    """Scroll every Flickable/ListView/ScrollView ancestor so ``item`` shows.

    Each pass works innermost to outermost (see ``_reveal_pass``), so any
    nesting depth is handled in one pass; passes repeat until nothing moves
    (a view can lay out or resize while scrolling), at most once per
    scrollable ancestor plus one. Returns what was scrolled; the caller
    re-reads the item's visible rect to decide whether it worked.
    """
    records: dict[tuple[int, str], ScrollRecord] = {}
    depth = sum(1 for a in ancestors(item) if a.inherits("QQuickFlickable"))
    for _ in range(depth + 1):
        if not _reveal_pass(item, records):
            break
        for flick in [a for a in ancestors(item) if a.inherits("QQuickItemView")]:
            QMetaObject.invokeMethod(flick, "forceLayout")
        QApplication.processEvents()
        if not isValid(item):
            raise StaleRefError("the item was destroyed while scrolling it into view "
                                "(a recycled view delegate?) — take a new snapshot")
    return list(records.values())


def blocking_popup(item: QQuickItem) -> QQuickItem | None:
    """The modal popup that would swallow a click on ``item``, if any.

    Looks at the window overlay from the topmost popup down: the first popup
    that contains the item means it is reachable; the first *modal* popup
    that does not contain it blocks it.
    """
    window = item.window()
    if window is None:
        return None
    overlays = [c for c in window.contentItem().childItems() if c.inherits("QQuickOverlay")]
    for overlay in overlays:
        popups = [c for c in overlay.childItems()
                  if c.inherits("QQuickPopupItem") and c.isVisible()]
        popups.sort(key=lambda c: c.z())  # stable: equal z keeps stacking order
        for popup_item in reversed(popups):
            if popup_item is item or is_ancestor(popup_item, item):
                return None
            popup = popup_item.parent()
            if popup is not None and popup.property("modal"):
                return popup_item
    return None


def popup_name(popup_item: QQuickItem) -> str:
    popup = popup_item.parent()
    if popup is None:
        return "popup"
    name = popup.metaObject().className().split("_QMLTYPE_")[0]
    if name.startswith("QQuick"):
        name = name[len("QQuick"):]
    return f'{name} "{popup.objectName()}"' if popup.objectName() else name


# ----------------------------------------------------------------------------
# Pointer delivery: which item a click at a point would actually reach
# ----------------------------------------------------------------------------

_LEFT = _enum_value(Qt.MouseButton.LeftButton)


def _has_tap_handler(item: QQuickItem) -> bool:
    for child in item.children():
        if child.inherits("QQuickTapHandler") and child.property("enabled"):
            buttons = child.property("acceptedButtons")
            if buttons is None or _enum_value(buttons) & _LEFT:
                return True
    return False


def takes_press(item: QQuickItem, scene_point: QPointF) -> bool:
    """Whether a left press at ``scene_point`` delivered to ``item`` stops there.

    Mirrors what Qt Quick items do with a press they are offered:

    * an enabled TapHandler takes it;
    * an item that does not accept the left button lets it through;
    * Text / Label accept the left button but take the press only on a link;
    * a non-interactive Flickable lets it through;
    * the popup Overlay lets it through unless a modal popup is open (modal
      popups are checked separately, see ``blocking_popup``);
    * anything else that accepts the left button takes it (controls,
      MouseArea, text inputs, Pane/Page/Frame backgrounds, popups).
    """
    if item.inherits("QQuickOverlay"):
        return False
    if _has_tap_handler(item):
        return True
    if not _enum_value(item.acceptedMouseButtons()) & _LEFT:
        return False
    if item.inherits("QQuickText"):
        local = item.mapFromScene(scene_point)
        return bool(item.linkAt(local.x(), local.y()))
    if item.inherits("QQuickFlickable") and not item.property("interactive"):
        return False
    return True


def _delivery_candidates(item: QQuickItem, scene_point: QPointF) -> Iterator[QQuickItem]:
    """Items under ``scene_point`` in Qt's pointer-delivery order, topmost first.

    Same traversal as Qt Quick's delivery agent: children in reverse paint
    order (z, then child order), an item after its children with z >= 0 and
    before those with z < 0, hidden and disabled subtrees skipped, and a
    clipping item's subtree skipped when the point is outside it.
    """
    local = item.mapFromScene(scene_point)
    inside = item.contains(local)
    if item.clip() and not inside:
        return
    children = sorted(item.childItems(), key=lambda c: c.z())  # stable
    order: list[QQuickItem] = list(children)
    if inside:
        pos = next((i for i, c in enumerate(children) if c.z() >= 0), len(children))
        order.insert(pos, item)
    for node in reversed(order):
        if node is item:
            yield item
        elif node.isVisible() and node.isEnabled():
            yield from _delivery_candidates(node, scene_point)


def receiver_at(window: object, scene_point: QPointF) -> QQuickItem | None:
    """The item a left click at ``scene_point`` would be delivered to, or None.

    A model of Qt's delivery (see ``takes_press``), not a dry run: an item
    that decides at run time to reject a press (``mouse.accepted = false``
    in a MouseArea's onPressed) is assumed to take it.
    """
    for item in _delivery_candidates(window.contentItem(), scene_point):  # type: ignore[attr-defined]
        if takes_press(item, scene_point):
            return item
    return None


# ----------------------------------------------------------------------------
# Text search
# ----------------------------------------------------------------------------

@dataclass
class TextMatch:
    item: QQuickItem
    desc: Desc
    text: str
    rect: QRectF
    prop: str = "text"   # the property the text was read from


@dataclass
class TextSearch:
    """Result of a text search.

    ``matches`` are the candidates, in reading order. ``folded`` counts
    nested duplicates dropped in favour of another match (a Button's inner
    label, a container whose title a child label draws). ``undrawn`` are
    non-clickable items that hold the text in a property (``title``,
    ``label``, ...) that neither they nor any descendant draw: the text is
    not on screen, so they are not candidates — they are reported so the
    caller can say why they were skipped. ``masked`` counts the items whose
    text is masked — masked fields with content (see ``echo_mode``) and items
    showing such a field's content (see ``held_secret``): their text is never
    compared with the query, so the caller can say they were not searched.
    ``secrets`` is the ``masked_contents()`` the search used, for the caller
    to describe the matches with.
    """

    matches: list[TextMatch]
    folded: int
    undrawn: list[TextMatch]
    masked: int = 0
    secrets: Secrets = field(default_factory=dict)


# Items that draw their own text. A non-clickable item of any other class
# only *holds* text in a property (Page.title, a custom card's `label`);
# whatever draws it is a descendant.
TEXT_DRAWING_BASES = ("QQuickText", "QQuickTextInput", "QQuickTextEdit")


def draws_text(item: QQuickItem) -> bool:
    return any(item.inherits(base) for base in TEXT_DRAWING_BASES)


def _walk_shown(item: QQuickItem) -> Iterator[QQuickItem]:
    if not isValid(item) or not is_shown(item):
        return
    yield item
    for child in item.childItems():
        yield from _walk_shown(child)


def find_text(root: QQuickItem, query: str, contains: bool) -> TextSearch:
    """Visible items whose text matches ``query``.

    "Visible" means effectively visible with a non-zero size — items scrolled
    out of a view still count (acting on one scrolls it into view). Exact
    match compares the stripped text; ``contains`` is a case-insensitive
    substring match. A masked field (password, no-echo) never matches on its
    content: with content it is not compared at all (only counted, as
    ``masked``); without, its placeholder is compared like any other field's.
    Nor does any item whose text shows a masked field's content (a wrapper
    aliasing the field's ``text``, a label bound to it): it is counted as
    ``masked`` too, never compared, never listed — so whether a query
    guesses masked content right or wrong, the result is the same.

    A clickable item matches on any text property (a Button's ``text``, a
    TextField's placeholder). A non-clickable item matches only if it draws
    the text itself (Text/Label/TextInput/TextEdit): a Page or card whose
    ``title`` / ``label`` property holds the text does not, because clicking
    its centre would hit whatever sits there — the label that draws the
    title is the match instead.

    The same text often appears at several nesting levels. Nested
    duplicates are folded:

    * a non-clickable match inside a clickable match (a Button's inner
      label) is dropped in favour of the clickable one;
    * a non-clickable match that contains a clickable match is dropped in
      favour of the clickable one;
    * a non-clickable match that contains another non-clickable match is
      dropped in favour of the innermost one, which is where the text is
      drawn.
    """
    needle = query.strip()
    raw: list[TextMatch] = []
    containers: list[TextMatch] = []
    masked = 0
    secrets = masked_contents(root)
    for item in _walk_shown(root):
        text, prop = own_text(item, secrets)
        if text is None:
            continue
        if prop == MASKED_PROP:
            masked += 1
            continue
        hit = (needle.lower() in text.lower()) if contains else (text == needle)
        if not hit:
            continue
        m = TextMatch(item=item, desc=describe(item, secrets), text=text,
                      rect=scene_rect(item), prop=prop or "text")
        if m.desc.kind is None and not draws_text(item):
            containers.append(m)
        else:
            raw.append(m)

    folded = 0
    undrawn: list[TextMatch] = []
    for c in containers:
        if any(is_ancestor(c.item, m.item) for m in raw):
            folded += 1   # a descendant draws (or is) the text
        else:
            undrawn.append(c)

    kept: list[TextMatch] = []
    for m in raw:
        if m.desc.kind is None and any(
                o is not m and o.desc.kind is not None and is_ancestor(o.item, m.item)
                for o in raw):
            folded += 1   # inside a clickable match
            continue
        if m.desc.kind is None and any(
                o is not m and is_ancestor(m.item, o.item) for o in raw):
            folded += 1   # contains a clickable match, or a more specific label
            continue
        kept.append(m)
    kept.sort(key=lambda m: (round(m.rect.y()), round(m.rect.x())))
    return TextSearch(matches=kept, folded=folded, undrawn=undrawn, masked=masked,
                      secrets=secrets)

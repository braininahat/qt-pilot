"""Probe: QML tree walking, screenshots, event injection, property access."""

from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass, replace
from typing import Any, Callable

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRectF,
    Qt,
    QTimer,
)
from PySide6.QtGui import QKeyEvent
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from qt_pilot import locate
from qt_pilot.deferred import Deferred
from qt_pilot.locate import (
    AmbiguousError,
    BlockedError,
    Desc,
    DisabledError,
    NoMatchError,
    NotClickableError,
    NotVisibleError,
    StaleRefError,
    TargetError,
)
from qt_pilot.registry import RefEntry, RefRegistry

log = logging.getLogger(__name__)

DEFAULT_WAIT_TIMEOUT_MS = 5000
WAIT_POLL_MS = 50
_AUTO_REF = re.compile(r"^@e\d+$")
# What a text search's ``masked`` count counts (see locate.find_text).
MASKED_ITEMS = ("masked item(s) (password / no-echo fields, and items whose text "
                "shows such a field's content)")


def _entry_name(entry: RefEntry) -> str:
    """``entry.describe()``, with the label the ref was issued for masked if
    it shows a masked field's content now (it may not have back then)."""
    obj = entry.obj if entry.obj is not None and isValid(entry.obj) else None
    label = locate.masked_label(entry.label, locate.masked_contents(obj))  # type: ignore[arg-type]
    return replace(entry, label=label).describe()


@dataclass
class Target:
    """A resolved target: the item plus how it was asked for."""

    item: QQuickItem
    desc: Desc
    ref: str | None               # the @ref it is known by, if any
    match: dict | None = None     # {"index", "of", "folded", "undrawn"} for text targets
    entry: RefEntry | None = None  # the registry binding, when asked for by @eN

    def summary(self) -> dict:
        out: dict[str, Any] = {"ref": self.ref, "cls": self.desc.cls,
                               "label": self.desc.text}
        if self.match is not None:
            out["match"] = self.match
        return out

    def describe(self) -> str:
        head = f"{self.ref} " if self.ref else ""
        text = f' "{self.desc.text}"' if self.desc.text else ""
        return f"{head}[{self.desc.cls}]{text}"


class Probe(QObject):
    """In-process automation probe for PySide6/QML apps."""

    def __init__(self, engine: Any, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._registry = RefRegistry()
        self._shot_counter = 0
        # (ref, display_cls, text, scene_rect, visible_rect) of the last snapshot
        self._ref_info: list[tuple[str, str, str | None, QRectF, QRectF]] = []
        self.__window: QQuickWindow | None = None
        self._pending_counter: Callable[[], int] = lambda: 0

    # ------------------------------------------------------------------
    # Window access — lazy, self-healing on C++ object invalidation
    # ------------------------------------------------------------------

    @property
    def _window(self) -> QQuickWindow:
        """Get the root QQuickWindow, re-acquiring if the C++ object died.

        PySide6/shiboken6 can invalidate the Python wrapper for the
        ApplicationWindow after StackView transitions or event injection.
        This property re-acquires from rootObjects() when that happens.
        """
        if self.__window is not None and isValid(self.__window):
            return self.__window
        for root in self._engine.rootObjects():
            if isValid(root) and isinstance(root, QQuickWindow):
                self.__window = root
                return root
        raise RuntimeError("No valid QQuickWindow in engine root objects")

    def _invalidate_window(self) -> None:
        """Force re-acquisition on next access."""
        self.__window = None

    def _get_window(self) -> QQuickWindow:
        try:
            return self._window
        except RuntimeError:
            self._invalidate_window()
            return self._window

    def _send_key(self, window: QQuickWindow, key: int,
                  modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
                  text: str = "") -> None:
        press = QKeyEvent(QEvent.Type.KeyPress, key, modifiers, text)
        release = QKeyEvent(QEvent.Type.KeyRelease, key, modifiers, text)
        QApplication.sendEvent(window, press)
        QApplication.sendEvent(window, release)

    # ------------------------------------------------------------------
    # Snapshot
    # ------------------------------------------------------------------

    def snapshot(self, interactive_only: bool = False) -> dict:
        """Walk the QML visual tree, assign refs, return a text snapshot.

        Refs are persistent: an unchanged item keeps its ref across
        snapshots, and a ref is never reused for another item or label.
        """
        try:
            return self._snapshot_impl(interactive_only)
        except RuntimeError:
            self._invalidate_window()
            return self._snapshot_impl(interactive_only)

    def _snapshot_impl(self, interactive_only: bool) -> dict:
        window = self._window
        content = window.contentItem()
        generation = self._registry.new_generation()
        self._ref_info.clear()
        lines: list[str] = []

        page = window.property("currentPage")
        header_parts = []
        if page:
            header_parts.append(f"[page: {page}]")
        header_parts.append(f"[window: {window.width()}x{window.height()}]")
        lines.append(" ".join(header_parts))

        window_rect = QRectF(0, 0, window.width(), window.height())
        errors: list[str] = []
        secrets = locate.masked_contents(content)
        self._walk_item(content, 0, interactive_only, lines, window_rect, errors, secrets)
        if errors:
            lines.append(f"[{len(errors)} item(s) could not be read: see the "
                         f"[error] lines above]")

        return {"tree": "\n".join(lines), "generation": generation,
                "errors": len(errors)}

    def _register(self, item: QQuickItem, desc: Desc) -> str:
        key = locate.item_key(item)
        ref = self._registry.register(item, key, desc.cls, desc.label,
                                      locate.delegate_index(item))
        if self._registry.watch(key):
            item.destroyed.connect(lambda *_a, k=key: self._registry.mark_destroyed(k))
            item.visibleChanged.connect(
                lambda k=key, it=item: self._on_visible_changed(k, it))
            for attached in locate.view_attachments(item):
                attached.pooled.connect(lambda k=key: self._registry.mark_gone(
                    k, "its view recycled the item (delegate reuse pool)"))
        return ref

    def _on_visible_changed(self, key: int, item: QQuickItem) -> None:
        # Emitted for effective visibility, i.e. also when an ancestor (a
        # page, a StackLayout slot) is hidden.
        if isValid(item) and not item.isVisible():
            self._registry.mark_gone(key, "the item was hidden")

    def _walk_item(self, item: QQuickItem, depth: int, interactive_only: bool,
                   lines: list[str], clip: QRectF, errors: list[str],
                   secrets: locate.Secrets) -> None:
        # The walk runs on the GUI thread without processing events, so
        # nothing can be deleted under it: a failure here is a real problem
        # reading the item, and it is reported rather than skipped.
        if not locate.is_shown(item):
            return

        indent = "  " * depth
        try:
            desc = locate.describe(item, secrets)
            scene_rect = locate.scene_rect(item)
        except Exception as exc:  # noqa: BLE001 - reported, walk continues
            cls = item.metaObject().className()
            errors.append(cls)
            log.warning("qt-pilot: cannot read %s: %s", cls, exc)
            lines.append(f"{indent}[{cls}] [error: cannot read item: {exc}]")
            for child in item.childItems():
                self._walk_item(child, depth + 1, interactive_only, lines, clip, errors,
                                secrets)
            return
        vis = scene_rect.intersected(clip)
        if vis.isEmpty():
            where = "[offscreen]"
        elif vis != scene_rect:
            where = "[clipped]"
        else:
            where = None

        if desc.kind is not None:
            ref = self._register(item, desc)
            parts = [f"{indent}{ref} [{desc.cls}]"]
            if desc.text:
                parts.append(f'"{desc.text}"')
            parts.append(
                f"({int(scene_rect.x())},{int(scene_rect.y())} "
                f"{int(scene_rect.width())}x{int(scene_rect.height())})"
            )
            if not item.isEnabled():
                parts.append("[disabled]")
            if item.property("checked"):
                parts.append("[checked]")
            if item.hasActiveFocus():
                parts.append("[focused]")
            if where:
                parts.append(where)
            lines.append(" ".join(parts))
            self._ref_info.append((ref, desc.cls, desc.text, scene_rect, vis))
        elif not interactive_only and desc.text:
            line = (f'{indent}[{desc.cls}] "{desc.text}" '
                    f'({int(scene_rect.x())},{int(scene_rect.y())})')
            lines.append(f"{line} {where}" if where else line)

        child_clip = clip.intersected(scene_rect) if locate.clips_children(item) else clip
        for child in item.childItems():
            self._walk_item(child, depth + 1, interactive_only, lines, child_clip, errors,
                            secrets)

    # ------------------------------------------------------------------
    # Screenshot
    # ------------------------------------------------------------------

    def screenshot(self, path: str | None = None, annotate: bool = False) -> dict:
        """Grab window contents as PNG."""
        try:
            window = self._window
            image = window.grabWindow()
        except RuntimeError:
            self._invalidate_window()
            window = self._window
            image = window.grabWindow()

        if image.isNull():
            raise RuntimeError("grabWindow() returned null image")

        legend: list[str] = []
        if annotate:
            # Fresh refs so badges match what is on screen now (refs are
            # persistent, so this does not renumber anything).
            self.snapshot(interactive_only=True)
            from qt_pilot.annotate import annotate_image
            badges = []
            for i, (ref, cls, text, _rect, vis) in enumerate(self._ref_info, 1):
                line = f"[{i}] {ref} {cls}" + (f' "{text}"' if text else "")
                if vis.isEmpty():
                    line += " (offscreen: no badge drawn)"
                else:
                    badges.append((i, vis))
                legend.append(line)
            image = annotate_image(image, badges)

        if not path:
            shot_dir = os.path.join(tempfile.gettempdir(), "qt-pilot")
            os.makedirs(shot_dir, exist_ok=True)
            self._shot_counter += 1
            path = os.path.join(shot_dir, f"screenshot-{self._shot_counter:03d}.png")
        else:
            parent_dir = os.path.dirname(os.path.abspath(path))
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)

        if not image.save(path):
            raise RuntimeError(f"could not write screenshot to {path}")

        result: dict[str, Any] = {
            "path": path,
            "width": image.width(),
            "height": image.height(),
        }
        if annotate:
            result["legend"] = legend
        return result

    # ------------------------------------------------------------------
    # Target resolution — @eN refs, @objectName, visible text
    # ------------------------------------------------------------------

    def _entry_problems(self, entry: RefEntry, require_shown: bool = True,
                        secrets: locate.Secrets | None = None,
                        ) -> tuple[QQuickItem | None, Desc | None, list[str]]:
        """What no longer holds for a ref's binding, as reasons.

        Returns the item (None if destroyed), its description now, and the
        reasons the ref is stale — empty if it still means what it meant.
        The first reason is "destroyed" or the sticky ``gone`` mark (hidden or
        recycled since the snapshot, even if back now), then any current
        mismatch: not shown (when ``require_shown``), label, delegate row.
        ``secrets`` (``locate.masked_contents()``) is collected when not given.
        """
        obj = entry.obj
        if entry.destroyed or obj is None or not isValid(obj):
            return None, None, ["the item was destroyed"]
        item: QQuickItem = obj  # type: ignore[assignment]
        shown = locate.is_shown(item)
        reasons: list[str] = []
        if entry.gone is not None:
            now = ("it is back, but may stand for something else now" if shown
                   else "it is not visible now")
            reasons.append(f"{entry.gone} after that snapshot ({now})")
        elif require_shown and not shown:
            reasons.append("the item is no longer visible")
        desc = locate.describe(item, secrets)
        if desc.cls != entry.cls or desc.label != entry.label:
            now = f'"{desc.label}"' if desc.label else "(no label)"
            reasons.append(f"its label is now {now}")
        index = locate.delegate_index(item)
        if index != entry.index:
            reasons.append(f"its list row is now {index} (was {entry.index}): the view "
                           f"reused or shifted the delegate")
        return item, desc, reasons

    def _check_entry(self, entry: RefEntry, require_shown: bool = True,
                     ) -> tuple[QQuickItem, Desc]:
        item, desc, reasons = self._entry_problems(entry, require_shown)
        if reasons:
            raise StaleRefError(
                f"stale ref {_entry_name(entry)} (from snapshot {entry.generation}): "
                f"{'; '.join(reasons)} — take a new snapshot")
        return item, desc  # type: ignore[return-value]

    def _resolve_ref(self, ref: str, require_shown: bool = True) -> Target:
        """Resolve a ref to its item, refusing stale refs.

        ``@eN`` refs come from snapshots and are bound to the item, its
        label and its delegate row at the time: if the item was destroyed,
        was hidden or recycled by its view since (even if it is back now),
        is not visible, or its label or row changed, this raises
        StaleRefError instead of acting on whatever is there now. Anything
        else (``@signInButton``) is looked up by objectName among visible
        items.
        """
        if not isinstance(ref, str) or not ref.startswith("@"):
            raise ValueError(f"Ref must start with '@', got {ref!r}")
        entry = self._registry.resolve(ref)
        if entry is not None:
            item, desc = self._check_entry(entry, require_shown)
            return Target(item=item, desc=desc, ref=ref, entry=entry)

        name = ref[1:]
        if not name:
            raise ValueError(f"Empty ref {ref!r}")
        found = self._find_by_object_name(name)
        if found is not None:
            return Target(item=found, desc=locate.describe(found), ref=ref)

        hint = ("@eN refs are issued by `qt-pilot snapshot` and are never "
                "reused; this one was never issued"
                if _AUTO_REF.match(ref) else
                "no visible QML item has this objectName")
        raise ValueError(
            f"Ref {ref} not found — {hint}. Run `qt-pilot snapshot` for refs, "
            f"use --text to target by visible text, or set objectName on the "
            f"QML element."
        )

    def _find_by_object_name(self, name: str) -> QQuickItem | None:
        """Return the first visible QQuickItem with matching objectName, or None."""
        window = self._get_window()
        found: list[QQuickItem] = []
        self._walk_for_object_name(window.contentItem(), name, found)
        return found[0] if found else None

    def _walk_for_object_name(self, item: QQuickItem, name: str,
                              found: list[QQuickItem]) -> None:
        if found or not isValid(item):
            return
        try:
            if item.objectName() == name:
                if locate.is_shown(item):
                    found.append(item)
                    return
            children = item.childItems()
        except RuntimeError:
            return
        for child in children:
            if found:
                return
            self._walk_for_object_name(child, name, found)

    def _live_ref(self, item: QQuickItem, desc: Desc,
                  secrets: locate.Secrets | None = None) -> str | None:
        """The ref that currently names ``item`` *as it is now*, if any."""
        ref = self._registry.current_ref(locate.item_key(item))
        if ref is None:
            return None
        entry = self._registry.resolve(ref)
        if entry is None or entry.obj is not item:
            return None
        if self._entry_problems(entry, secrets=secrets)[2]:
            return None  # issued for what the item was earlier: not this element now
        return ref

    def _text_matches(self, text: str, contains: bool) -> locate.TextSearch:
        window = self._get_window()
        return locate.find_text(window.contentItem(), text, contains)

    @staticmethod
    def _undrawn_line(m: locate.TextMatch) -> str:
        r = m.rect
        return (f"  [{m.desc.cls}] holds it in its {m.prop} property but does not draw it "
                f"(at ({int(r.x())},{int(r.y())} {int(r.width())}x{int(r.height())}))")

    def _candidate_line(self, index: int, m: locate.TextMatch,
                        secrets: locate.Secrets) -> str:
        ref = self._live_ref(m.item, m.desc, secrets)
        vis, _ = locate.visible_rect(m.item)
        flags = []
        if ref:
            flags.append(ref)
        if m.desc.kind is None:
            flags.append("not clickable itself")
        if not m.item.isEnabled():
            flags.append("disabled")
        if vis.isEmpty():
            flags.append("offscreen")
        extra = f" ({', '.join(flags)})" if flags else ""
        r = m.rect
        return (f'  --nth {index}: [{m.desc.cls}] "{m.text}" at '
                f"({int(r.x())},{int(r.y())} {int(r.width())}x{int(r.height())}){extra}")

    @staticmethod
    def _masked_note(search: locate.TextSearch) -> str:
        if not search.masked:
            return ""
        return (f"\n{search.masked} {MASKED_ITEMS} were not searched: text matching "
                f"never reads masked content (target one by @ref)")

    @staticmethod
    def _log_masked_skip(what: str, count: int) -> None:
        if count:
            log.info("qt-pilot: %s: %d %s not searched", what, count, MASKED_ITEMS)

    def _resolve_text(self, text: str, nth: int | None, contains: bool) -> Target:
        if not text or not text.strip():
            raise ValueError("--text needs a non-empty string")
        search = self._text_matches(text, contains)
        self._log_masked_skip("text target", search.masked)
        matches = search.matches
        how = "containing" if contains else "with text exactly"
        secrets = search.secrets
        if not matches:
            near = self._text_matches(text, True).matches if not contains else []
            msg = f'no visible item {how} "{text}"'
            if search.undrawn:
                msg += (f"; {len(search.undrawn)} non-clickable item(s) hold that text "
                        f"without drawing it, so it is not on screen (target them by "
                        f"@ref or coordinates if you mean them):\n"
                        + "\n".join(self._undrawn_line(m) for m in search.undrawn[:10]))
            if near:
                msg += ("\nitems containing it (use --contains, or the exact text):\n"
                        + "\n".join(self._candidate_line(i, m, secrets)
                                    for i, m in enumerate(near[:10], 1)))
            elif not search.undrawn:
                msg += (" (ListView delegates outside the viewport may not exist "
                        "yet: scroll the list first)")
            raise NoMatchError(msg + self._masked_note(search))
        listing = "\n".join(self._candidate_line(i, m, secrets)
                            for i, m in enumerate(matches, 1))
        if nth is None:
            if len(matches) > 1:
                raise AmbiguousError(
                    f'{len(matches)} visible items {how} "{text}" — pick one with '
                    f"--nth N (reading order: top-to-bottom, left-to-right):\n{listing}"
                    + self._masked_note(search))
            index = 1
        else:
            if not 1 <= nth <= len(matches):
                raise AmbiguousError(
                    f"--nth {nth} is out of range: {len(matches)} visible item(s) "
                    f'{how} "{text}":\n{listing}' + self._masked_note(search))
            index = nth
        m = matches[index - 1]
        ref = self._live_ref(m.item, m.desc, secrets)
        return Target(item=m.item, desc=m.desc, ref=ref,
                      match={"index": index, "of": len(matches), "folded": search.folded,
                             "undrawn": len(search.undrawn), "masked": search.masked})

    def _target(self, ref: str | None, text: str | None, nth: int | None,
                contains: bool) -> Target:
        if (ref is None) == (text is None):
            raise ValueError("give exactly one of ref or text")
        if ref is not None:
            if nth is not None or contains:
                raise ValueError("nth/contains only apply to text targets")
            return self._resolve_ref(ref)
        return self._resolve_text(text, nth, contains)  # type: ignore[arg-type]

    # ------------------------------------------------------------------
    # Pointer targeting: ensure-visible, modal check, click point
    # ------------------------------------------------------------------

    def _revalidate(self, target: Target, when: str) -> None:
        """Refuse a target that changed after it was resolved.

        Scrolling runs the event loop, so app code runs too: the target can
        be destroyed, hidden or relabelled by it.
        """
        item = target.item
        what = target.describe()
        if target.entry is not None:
            reasons = self._entry_problems(target.entry)[2]
            if reasons:
                raise StaleRefError(f"{what} went stale {when}: {'; '.join(reasons)}. "
                                    f"Nothing was done; take a new snapshot")
            return
        if not isValid(item):
            raise StaleRefError(f"{what} was destroyed {when}. Nothing was done; "
                                f"take a new snapshot")
        if not locate.is_shown(item):
            raise StaleRefError(f"{what} was hidden {when}. Nothing was done; "
                                f"take a new snapshot")
        desc = locate.describe(item)
        if desc.cls != target.desc.cls or desc.label != target.desc.label:
            now = f'"{desc.label}"' if desc.label else "(no label)"
            raise StaleRefError(f"{what} changed {when}: its label is now {now}. "
                                f"Nothing was done; take a new snapshot")

    def _item_summary(self, item: QQuickItem) -> dict:
        """How to name an item that is not the target (e.g. a click receiver)."""
        if item.inherits("QQuickPopupItem"):
            return {"ref": None, "cls": locate.popup_name(item), "label": None,
                    "popup": True}
        desc = locate.describe(item)
        out: dict[str, Any] = {"ref": self._live_ref(item, desc), "cls": desc.cls,
                               "label": desc.text}
        popup_item = next((a for a in locate.ancestors(item)
                           if a.inherits("QQuickPopupItem")), None)
        if popup_item is not None:
            out["in_popup"] = locate.popup_name(popup_item)
        return out

    @staticmethod
    def _summary_text(s: dict) -> str:
        if s.get("popup"):
            return s["cls"]
        parts = [s["ref"]] if s.get("ref") else []
        parts.append(f"[{s['cls']}]")
        if s.get("label"):
            parts.append(f'"{s["label"]}"')
        if s.get("in_popup"):
            parts.append(f"in {s['in_popup']}")
        return " ".join(parts)

    def _check_receiver(self, target: Target, where: dict) -> None:
        """Refuse a click that would not reach the target; record who gets it.

        A clickable target must receive the click itself (or through one of
        its descendants). A non-clickable text target (a Label in a list
        row) accepts whatever handles clicks at that spot, which is reported
        as ``received_by``; if nothing does, the click is refused.
        """
        item = target.item
        x, y = where["x"], where["y"]
        receiver = locate.receiver_at(item.window(), QPointF(x, y))
        if receiver is None:
            itself = ("is not clickable itself and nothing under it handles clicks"
                      if target.desc.kind is None else
                      "does not take a press there")
            raise NotClickableError(
                f"nothing at ({x},{y}) accepts a click: {target.describe()} {itself}. "
                f"Nothing was clicked.")
        related = receiver is item or locate.is_ancestor(item, receiver)
        if target.desc.kind is not None and not related:
            raise BlockedError(
                f"a click on {target.describe()} at ({x},{y}) would go to "
                f"{self._summary_text(self._item_summary(receiver))}, which covers it. "
                f"Nothing was clicked.")
        if receiver is not item:
            where["received_by"] = self._item_summary(receiver)

    def _bring_into_view(self, target: Target) -> dict:
        """Scroll ``target`` into view and return where it can be clicked.

        Raises StaleRefError if scrolling destroyed, hid or relabelled it,
        NotVisibleError if no part of it can be brought inside the window
        (and every clipping ancestor), BlockedError if a modal popup would
        swallow the click. Never returns a point outside the window.
        """
        item = target.item
        if item.window() is None:
            raise NotVisibleError(f"{target.describe()} is not in a window")
        scrolled = locate.ensure_visible(item)
        if scrolled:
            self._revalidate(target, "while scrolling it into view")
        vis, culprit = locate.visible_rect(item)
        if vis.width() < 1 or vis.height() < 1:
            r = locate.scene_rect(item)
            window = item.window()
            where = (f"its scene rect is ({int(r.x())},{int(r.y())} "
                     f"{int(r.width())}x{int(r.height())}) and the window is "
                     f"{window.width()}x{window.height()}")
            if culprit is not None:
                c = locate.scene_rect(culprit)
                why = (f"it is clipped away by [{locate.display_cls(culprit)}] at "
                       f"({int(c.x())},{int(c.y())} {int(c.width())}x{int(c.height())})")
            else:
                why = "it lies outside the window"
            tried = ("; scrolling " + ", ".join(
                f"{d['flickable']} {d['axis']} {d['from']:g}->{d['to']:g}"
                for d in (s.as_dict() for s in scrolled))
                + " did not help") if scrolled else "; no scrollable ancestor can bring it in"
            raise NotVisibleError(
                f"cannot make {target.describe()} visible: {why}; {where}{tried}. "
                f"Nothing was clicked.")
        self._check_not_blocked(target, "click", "clicked")
        x = int(vis.x() + vis.width() / 2)
        y = int(vis.y() + vis.height() / 2)
        full = locate.scene_rect(item)
        return {
            "x": x, "y": y,
            "visible_rect": [int(vis.x()), int(vis.y()), int(vis.width()), int(vis.height())],
            "clipped": vis != full,
            "scrolled": [s.as_dict() for s in scrolled],
        }

    def _check_not_blocked(self, target: Target, action: str, done: str) -> None:
        """Refuse a target behind an open modal popup.

        The user could neither click it nor give it keyboard focus, so
        neither may qt-pilot (``forceActiveFocus`` would bypass the popup).
        """
        blocker = locate.blocking_popup(target.item)
        if blocker is not None:
            raise BlockedError(
                f"{target.describe()} is behind the modal {locate.popup_name(blocker)}; "
                f"a {action} would go to the popup. Nothing was {done}.")

    def _check_enabled(self, target: Target, action: str) -> None:
        if not target.item.isEnabled():
            raise DisabledError(
                f"{target.describe()} is disabled; a {action} would be ignored. "
                f"Nothing was done.")

    def _click_item(self, target: Target, action: str = "click") -> dict:
        self._check_enabled(target, action)
        where = self._bring_into_view(target)
        self._check_receiver(target, where)
        window = target.item.window()
        QTest.mouseClick(window, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier,
                         QPoint(where["x"], where["y"]))
        QApplication.processEvents()
        return where

    # ------------------------------------------------------------------
    # Interaction
    # ------------------------------------------------------------------

    def click(self, ref: str | None = None, text: str | None = None,
              nth: int | None = None, contains: bool = False) -> dict:
        """Click an element (by @eN ref, @objectName, or visible text).

        The element is scrolled into view first; if it cannot be made
        visible, or a modal popup covers it, or it is disabled, this raises
        and nothing is clicked.
        """
        target = self._target(ref, text, nth, contains)
        where = self._click_item(target)
        return {"ok": True, "action": "click", **target.summary(), **where}

    def scroll_to(self, ref: str | None = None, text: str | None = None,
                  nth: int | None = None, contains: bool = False) -> dict:
        """Scroll an element into view without clicking it."""
        target = self._target(ref, text, nth, contains)
        where = self._bring_into_view(target)
        return {"ok": True, "action": "scroll_to", **target.summary(), **where}

    def click_coord(self, x: int, y: int) -> dict:
        """Click at window-relative coordinates (x, y).

        Fallback for elements that have no @eN ref and no text. Coordinates
        outside the window are refused: Qt would drop the event.
        """
        window = self._get_window()
        x, y = int(x), int(y)
        if not (0 <= x < window.width() and 0 <= y < window.height()):
            raise NotVisibleError(
                f"({x},{y}) is outside the window ({window.width()}x{window.height()}); "
                f"nothing was clicked")
        # Reported, not enforced: a click on empty space is legitimate (it
        # closes a popup, or drops focus), so the caller just learns of it.
        receiver = locate.receiver_at(window, QPointF(x, y))
        QTest.mouseClick(window, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, QPoint(x, y))
        QApplication.processEvents()
        return {"ok": True, "action": "click", "x": x, "y": y,
                "received_by": self._item_summary(receiver) if receiver is not None else None}

    def _type_chars(self, window: QQuickWindow, text: str) -> None:
        for char in text:
            press = QKeyEvent(QEvent.Type.KeyPress, 0,
                              Qt.KeyboardModifier.NoModifier, char)
            release = QKeyEvent(QEvent.Type.KeyRelease, 0,
                                Qt.KeyboardModifier.NoModifier, char)
            QApplication.sendEvent(window, press)
            QApplication.sendEvent(window, release)

    def fill(self, ref: str, text: str) -> dict:
        """Clear the field and type text, then check the field holds it."""
        target = self._resolve_ref(ref)
        item = target.item
        where = self._click_item(target, "fill")
        window = item.window()
        item.forceActiveFocus()
        QApplication.processEvents()

        # Select all + delete
        self._send_key(window, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self._send_key(window, Qt.Key.Key_Delete)
        QApplication.processEvents()

        self._type_chars(window, text)
        QApplication.processEvents()

        result = {"ok": True, "action": "fill", **target.summary(), **where,
                  "verified": False}
        mode = locate.echo_mode(item)
        if locate.is_text_input(item):
            actual = item.property("text")
            if actual != text:
                held = locate.held_secret(actual or "", locate.masked_contents(item))
                if locate.is_masked_mode(mode):
                    # Neither the field's content nor the text typed into
                    # it is echoed back for a masked field.
                    detail = (f"it holds {len(actual or '')} characters, "
                              f"expected {len(text)} (masked {mode} field)")
                elif held is not None:
                    # A field that shows another masked field's content.
                    detail = (f"it holds {locate.mask_held(*held, len(actual))}, "
                              f"expected {len(text)} characters")
                else:
                    detail = f"it holds {actual!r}, expected {text!r}"
                raise TargetError(
                    f"fill {target.describe()}: after typing, {detail} "
                    f"(read-only, validator, inputMask or maxLength?)")
            result["verified"] = True
        return {**result, **self._masked_summary(item, mode)}

    @staticmethod
    def _masked_summary(item: QQuickItem, mode: str | None) -> dict:
        """``{"masked": {"echo_mode", "chars"}}`` for a masked field, else {}.

        Says that the field hides what was typed into it, and how long its
        content is now — never the content.
        """
        if not locate.is_masked_mode(mode):
            return {}
        return {"masked": {"echo_mode": mode,
                           "chars": len(item.property("text") or "")}}

    def type_text(self, ref: str, text: str) -> dict:
        """Type text without clearing first."""
        target = self._resolve_ref(ref)
        item = target.item
        where = self._click_item(target, "type")
        window = item.window()
        item.forceActiveFocus()
        QApplication.processEvents()

        self._type_chars(window, text)
        QApplication.processEvents()
        return {"ok": True, "action": "type", **target.summary(), **where,
                **self._masked_summary(item, locate.echo_mode(item))}

    def press(self, key: str, ref: str | None = None) -> dict:
        """Press a key (e.g., 'Enter', 'Tab', 'Escape', 'Ctrl+A')."""
        result: dict[str, Any] = {"ok": True, "action": "press", "key": key}
        if ref:
            target = self._resolve_ref(ref)
            self._check_enabled(target, "key press")
            self._check_not_blocked(target, "key press", "pressed")
            window = target.item.window()
            target.item.forceActiveFocus()
            result.update(target.summary())
        else:
            window = self._window

        qt_key, qt_mods, text = _parse_key(key)
        self._send_key(window, qt_key, qt_mods, text)
        QApplication.processEvents()
        return result

    def scroll(self, direction: str = "down", amount: int = 300) -> dict:
        """Scroll the window."""
        from PySide6.QtGui import QWheelEvent

        window = self._window
        center = QPointF(window.width() / 2, window.height() / 2)
        global_center = QPointF(window.mapToGlobal(center.toPoint()))

        dy = -amount if direction == "down" else amount
        dx = amount if direction == "right" else (-amount if direction == "left" else 0)
        if direction in ("up", "down"):
            dx = 0
        if direction in ("left", "right"):
            dy = 0

        event = QWheelEvent(
            center, global_center,
            QPoint(0, 0),       # pixelDelta
            QPoint(dx, dy),     # angleDelta
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(window, event)
        QApplication.processEvents()
        return {"ok": True}

    # ------------------------------------------------------------------
    # Eval / Properties
    # ------------------------------------------------------------------

    def eval_js(self, expression: str) -> dict:
        """Evaluate JavaScript in the QML root context."""
        from PySide6.QtQml import QQmlExpression

        try:
            root = self._window
            ctx = self._engine.rootContext()
            expr = QQmlExpression(ctx, root, expression)
        except RuntimeError:
            self._invalidate_window()
            root = self._window
            ctx = self._engine.rootContext()
            expr = QQmlExpression(ctx, root, expression)
        # PySide returns (value, valueIsUndefined), not the bare value.
        value, undefined = expr.evaluate()
        if expr.hasError():
            return {"error": expr.error().toString()}
        if undefined:
            return {"result": None, "undefined": True}
        return {"result": _json_safe(value)}

    def get_property(self, ref: str, prop: str, show_password: bool = False) -> dict:
        """Read a property from a ref'd QML item.

        Reading is not acting, so only a destroyed item is refused. A ref
        that no longer matches its snapshot (hidden, relabelled, other row)
        still reads the item as it is now; the result lists why under
        ``stale`` so the caller knows. (Typical use: click a toggle, then
        read its ``checked`` / ``text`` back.)

        The content of a masked field (echoMode Password, NoEcho,
        PasswordEchoOnEdit) — ``text``, ``displayText``, ``selectedText``,
        ``preeditText`` — is returned masked, with ``"masked"`` naming the
        echo mode, unless ``show_password`` is true; then it is returned as
        is, with ``"revealed"`` naming the echo mode, and the reveal is logged.
        Any other property of any item whose value shows a masked field's
        content (a wrapper's ``text`` aliasing the field's; see
        ``locate.held_secret``) is treated the same way, with ``"held"``
        ("equals" / "contains") added. ``show_password`` must be a real
        boolean: anything else is refused, never taken as a request to reveal.
        """
        if not isinstance(show_password, bool):
            raise ValueError(f"show_password must be true or false, got "
                             f"{type(show_password).__name__} {show_password!r}")
        entry = self._registry.resolve(ref) if isinstance(ref, str) else None
        if entry is None:
            target = self._resolve_ref(ref, require_shown=False)
            return self._read_prop(target.item, prop, show_password, target.describe())
        item, _desc, reasons = self._entry_problems(entry, require_shown=False)
        if item is None:
            raise StaleRefError(
                f"stale ref {_entry_name(entry)} (from snapshot {entry.generation}): "
                f"the item was destroyed — take a new snapshot")
        out = self._read_prop(item, prop, show_password, _entry_name(entry))
        if reasons:
            out["stale"] = reasons
            out["ref_was"] = f"{_entry_name(entry)} (from snapshot {entry.generation})"
        return out

    @staticmethod
    def _read_prop(item: QQuickItem, prop: str, show_password: bool, what: str) -> dict:
        mode = locate.echo_mode(item) if prop in locate.CONTENT_PROPS else None
        if locate.is_masked_mode(mode):
            value = item.property(prop)
            if show_password is True:
                log.info("qt-pilot: get %s %s: returning the content of a masked (%s) "
                         "field because show_password was given", what, prop, mode)
                return {"value": _json_safe(value), "revealed": mode}
            log.info("qt-pilot: get %s %s: masked (%s field; show_password not given)",
                     what, prop, mode)
            return {"value": locate.mask(mode, len(value or "")),  # type: ignore[arg-type]
                    "masked": mode}
        value = _json_safe(item.property(prop))
        held = _held_in(value, locate.masked_contents(item))
        if held is None:
            return {"value": value}
        how, mode = held
        if show_password is True:
            log.info("qt-pilot: get %s %s: returning a value that %s a masked (%s) "
                     "field's content because show_password was given", what, prop, how, mode)
            return {"value": value, "revealed": mode, "held": how}
        log.info("qt-pilot: get %s %s: masked (it %s a %s field's content; "
                 "show_password not given)", what, prop, how, mode)
        chars = len(value) if isinstance(value, str) else None
        return {"value": locate.mask_held(how, mode, chars), "masked": mode, "held": how}

    def get_context_property(self, path: str) -> dict:
        """Read 'Service.property' or 'rootProp' from QML context."""
        parts = path.split(".", 1)
        ctx = self._engine.rootContext()
        if len(parts) == 2:
            service = ctx.contextProperty(parts[0])
            if service is None:
                raise ValueError(f"Unknown context property: {parts[0]}")
            val = service.property(parts[1])
        else:
            root = self._window
            val = root.property(parts[0])
        return {"value": _json_safe(val)}

    # ------------------------------------------------------------------
    # Wait
    # ------------------------------------------------------------------

    def wait(self, ref: str | None = None, ms: int | None = None,
             timeout: int = DEFAULT_WAIT_TIMEOUT_MS, text: str | None = None,
             gone: bool = False, contains: bool = False) -> dict | Deferred:
        """Wait for a duration, an element, or visible text.

        * ``ms``: fixed wait.
        * ``ref``: until the ref resolves to a visible item (``gone``: until
          it no longer does — destroyed, hidden, recycled or relabelled). A
          stale ``@eN`` ref can never come back (hiding is sticky), so
          waiting for it to appear fails immediately.
        * ``text``: until a visible item has that text (``gone``: until none
          has). Exact match unless ``contains``.

        Nothing here blocks the GUI thread: the condition is checked once
        now, and if it does not hold yet a QTimer re-checks it while the
        app's event loop runs normally; the result is a Deferred the server
        answers when it settles. A check costs a walk of the visible tree,
        so checks are spaced at least ``WAIT_POLL_MS`` and at least three
        times the last check's duration apart (the probe uses at most a
        quarter of the GUI thread however big the tree is).
        """
        given = [p for p in (ref, ms, text) if p is not None]
        if len(given) != 1:
            raise ValueError("Provide exactly one of ref, ms or text")
        if ms is not None:
            if gone:
                raise ValueError("gone does not apply to a fixed wait")
            if ms < 0:
                raise ValueError(f"ms must be >= 0, got {ms}")
            return self._fixed_wait(int(ms))
        if timeout < 0:
            raise ValueError(f"timeout must be >= 0, got {timeout}")

        if ref is not None:
            what = ref
        elif contains:
            what = f'text containing "{text}"'
        else:
            what = f'text "{text}"'
        state = "to disappear" if gone else "to appear"

        def check() -> tuple[bool, dict, str]:
            if ref is not None:
                done, seen = self._wait_ref_tick(ref, gone)
                return done, {}, seen
            search = self._text_matches(text, contains)  # type: ignore[arg-type]
            matches = search.matches
            done = (not matches) if gone else bool(matches)
            seen = (f"{len(matches)} visible match(es): "
                    + "; ".join(f'[{m.desc.cls}] "{m.text}"' for m in matches[:5])
                    if matches else "no visible match")
            extra = {"matches": 0 if gone else len(matches)}
            if search.masked:
                # Never compared, so never a match (nor a reason to keep
                # waiting for --gone): say so.
                seen += f"; {search.masked} {MASKED_ITEMS} not searched"
                extra["masked"] = search.masked
            return done, extra, seen

        start = time.monotonic()
        deadline = start + timeout / 1000.0

        def timed_out(seen: str) -> TimeoutError:
            return TimeoutError(f"Timed out after {timeout}ms waiting for {what} {state} "
                                f"(last seen: {seen})")

        done, extra, seen = check()  # a stale ref raises here: fails at once
        if done:
            self._log_masked_skip("wait for text", extra.get("masked", 0))
            return {"ok": True, "elapsed_ms": 0, **extra}
        if time.monotonic() >= deadline:
            raise timed_out(seen)

        deferred = Deferred(f"wait for {what} {state}")
        timer = QTimer(self)
        timer.setSingleShot(True)

        def tick() -> None:
            began = time.monotonic()
            try:
                done, extra, seen = check()
            except Exception as exc:  # noqa: BLE001 - becomes the RPC error
                deferred.reject(exc)
                return
            now = time.monotonic()
            if done:
                self._log_masked_skip("wait for text", extra.get("masked", 0))
                deferred.resolve({"ok": True, "elapsed_ms": int((now - start) * 1000), **extra})
                return
            if now >= deadline:
                deferred.reject(timed_out(seen))
                return
            spacing = max(WAIT_POLL_MS, int(3000 * (now - began)))
            timer.start(max(1, min(spacing, int((deadline - now) * 1000) + 1)))

        timer.timeout.connect(tick)
        deferred.add_cleanup(timer.stop)
        deferred.add_cleanup(timer.deleteLater)
        timer.start(WAIT_POLL_MS)
        return deferred

    def _fixed_wait(self, ms: int) -> Deferred:
        deferred = Deferred(f"wait {ms}ms")
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setTimerType(Qt.TimerType.PreciseTimer)  # never early
        timer.timeout.connect(lambda: deferred.resolve({"ok": True, "elapsed_ms": ms}))
        deferred.add_cleanup(timer.stop)
        deferred.add_cleanup(timer.deleteLater)
        timer.start(ms)
        return deferred

    def _wait_ref_tick(self, ref: str, gone: bool) -> tuple[bool, str]:
        try:
            target = self._resolve_ref(ref)
        except StaleRefError as exc:
            if gone:
                return True, str(exc)
            raise  # a stale @eN ref will never resolve again
        except ValueError as exc:
            return gone, str(exc)
        return (not gone), f"{target.describe()} is visible"

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def status(self) -> dict:
        """Connection check and basic window info."""
        window = self._get_window()
        return {
            "connected": True,
            "window_size": f"{window.width()}x{window.height()}",
            "root_class": window.metaObject().className(),
            "current_page": window.property("currentPage") or None,
            "visible": window.isVisible(),
            "pending_requests": self._pending_counter(),
        }

    def set_pending_counter(self, counter: Callable[[], int]) -> None:
        """The server reports how many deferred requests (waits) are open."""
        self._pending_counter = counter


# ------------------------------------------------------------------
# Key parsing
# ------------------------------------------------------------------

_MODIFIER_MAP = {
    "ctrl": Qt.KeyboardModifier.ControlModifier,
    "shift": Qt.KeyboardModifier.ShiftModifier,
    "alt": Qt.KeyboardModifier.AltModifier,
    "meta": Qt.KeyboardModifier.MetaModifier,
}

_KEY_MAP: dict[str, int] = {
    "return": Qt.Key.Key_Return,
    "enter": Qt.Key.Key_Return,
    "escape": Qt.Key.Key_Escape,
    "esc": Qt.Key.Key_Escape,
    "tab": Qt.Key.Key_Tab,
    "backspace": Qt.Key.Key_Backspace,
    "delete": Qt.Key.Key_Delete,
    "space": Qt.Key.Key_Space,
    "up": Qt.Key.Key_Up,
    "down": Qt.Key.Key_Down,
    "left": Qt.Key.Key_Left,
    "right": Qt.Key.Key_Right,
    "home": Qt.Key.Key_Home,
    "end": Qt.Key.Key_End,
    "pageup": Qt.Key.Key_PageUp,
    "pagedown": Qt.Key.Key_PageDown,
}
for i in range(1, 13):
    _KEY_MAP[f"f{i}"] = getattr(Qt.Key, f"Key_F{i}")


def _parse_key(key_str: str) -> tuple[int, Qt.KeyboardModifier, str]:
    parts = key_str.split("+")
    modifiers = Qt.KeyboardModifier.NoModifier
    key_part = parts[-1]
    for mod_str in parts[:-1]:
        mod = _MODIFIER_MAP.get(mod_str.lower())
        if mod:
            modifiers = modifiers | mod

    key_lower = key_part.lower()
    if key_lower in _KEY_MAP:
        return _KEY_MAP[key_lower], modifiers, ""

    if len(key_part) == 1:
        return ord(key_part.upper()), modifiers, key_part

    return 0, modifiers, key_part


def _held_in(value: Any, secrets: locate.Secrets) -> tuple[str, str] | None:
    """Whether a JSON-safe value shows a masked field's content: a string as
    ``locate.held_secret`` says; a list or dict "contains" it if any string
    in it (key or value, at any depth) shows it."""
    if isinstance(value, str):
        return locate.held_secret(value, secrets)
    if isinstance(value, dict):
        parts = [*value.keys(), *value.values()]
    elif isinstance(value, list):
        parts = value
    else:
        return None
    for part in parts:
        found = _held_in(part, secrets)
        if found is not None:
            return "contains", found[1]
    return None


def _json_safe(val: Any) -> Any:
    """Convert a value to something JSON-serializable."""
    if val is None or isinstance(val, (str, int, float, bool)):
        return val
    if isinstance(val, (list, tuple)):
        return [_json_safe(v) for v in val]
    if isinstance(val, dict):
        return {str(k): _json_safe(v) for k, v in val.items()}
    return repr(val)

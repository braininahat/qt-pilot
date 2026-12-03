"""Ref registry: maps string refs (@e1, @e2, ...) to the items they were issued for.

A ref is an immutable binding of ``(item identity, class, label, delegate
row)``. Refs are never reused or renumbered: a later snapshot hands the same
ref back for the same unchanged item, gives a *new* ref to an item whose label
or delegate row changed or that went away in between, and gives new refs to
new items. A ref string therefore always means exactly the element that was
on screen when it was issued, and the probe can tell when that element is
gone (destroyed, hidden, recycled, relabelled) instead of silently acting on
whatever now sits at its old number or position.

This module is Qt-free so it can be unit-tested without a running app: the
probe supplies the identity key (the C++ object address) and reports
destruction via :meth:`RefRegistry.mark_destroyed` and hiding/recycling via
:meth:`RefRegistry.mark_gone`.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RefEntry:
    """One issued ref and what it was bound to when it was issued."""

    ref: str
    obj: object | None  # None once the item has been destroyed
    key: int  # identity of the underlying object (C++ address)
    cls: str
    label: str | None  # identity label at issue time (see probe.describe)
    generation: int  # snapshot generation that issued this ref
    index: int | None = None  # model row of its view/Repeater delegate at issue time
    destroyed: bool = False
    # Why the item stopped standing for this ref after it was issued (hidden,
    # recycled by its view). Sticky: the item may come back, but possibly
    # standing for something else, so the ref never becomes valid again.
    gone: str | None = None
    superseded_by: str | None = None  # newer ref for the same item

    def describe(self) -> str:
        text = f'"{self.label}"' if self.label else "(no label)"
        return f"{self.ref} [{self.cls}] {text}"


class RefRegistry:
    """Persistent ref-to-item mapping; refs are never reused."""

    def __init__(self) -> None:
        self._counter = 0
        self._generation = 0
        self._entries: dict[str, RefEntry] = {}
        self._current_by_key: dict[int, str] = {}
        self._refs_by_key: dict[int, list[str]] = {}
        self._watched: set[int] = set()

    @property
    def generation(self) -> int:
        """Number of snapshots taken so far."""
        return self._generation

    def new_generation(self) -> int:
        """Start a new snapshot generation (refs are *not* cleared)."""
        self._generation += 1
        return self._generation

    def register(self, obj: object, key: int, cls: str, label: str | None,
                 index: int | None = None) -> str:
        """Return the ref bound to ``(key, cls, label, index)``, issuing one if needed.

        An item already registered under the same class, label and delegate
        row keeps its ref. If any of those changed, or the item went away
        since (see :meth:`mark_gone`), the old ref is left pointing at the old
        binding — it will fail as stale — and a new ref is issued.
        """
        current = self._current_by_key.get(key)
        if current is not None:
            entry = self._entries[current]
            if (not entry.destroyed and entry.gone is None and entry.obj is obj
                    and entry.cls == cls and entry.label == label
                    and entry.index == index):
                return current
        self._counter += 1
        ref = f"@e{self._counter}"
        if current is not None:
            self._entries[current].superseded_by = ref
        self._entries[ref] = RefEntry(
            ref=ref, obj=obj, key=key, cls=cls, label=label,
            generation=self._generation, index=index,
        )
        self._current_by_key[key] = ref
        self._refs_by_key.setdefault(key, []).append(ref)
        return ref

    def watch(self, key: int) -> bool:
        """Mark ``key`` as watched for destruction; True if it was not already."""
        if key in self._watched:
            return False
        self._watched.add(key)
        return True

    def mark_destroyed(self, key: int) -> int:
        """Record that the object behind ``key`` was destroyed.

        Every ref ever issued for it becomes a tombstone (its object reference
        is dropped). The key is forgotten so that a new object later allocated
        at the same address gets fresh refs. Returns the number of refs marked.
        """
        refs = self._refs_by_key.pop(key, [])
        for ref in refs:
            entry = self._entries[ref]
            entry.destroyed = True
            entry.obj = None
        self._current_by_key.pop(key, None)
        self._watched.discard(key)
        return len(refs)

    def mark_gone(self, key: int, reason: str) -> int:
        """Record that the item behind ``key`` stopped standing for its refs.

        Every live ref of the item that is not already marked gets
        ``reason`` (the first reason is kept). The item itself stays known:
        the next snapshot that sees it shown issues it a new ref. Returns the
        number of refs marked.
        """
        marked = 0
        for ref in self._refs_by_key.get(key, []):
            entry = self._entries[ref]
            if not entry.destroyed and entry.gone is None:
                entry.gone = reason
                marked += 1
        return marked

    def resolve(self, ref: str) -> RefEntry | None:
        """Return the entry a ref was issued for, or None if never issued."""
        return self._entries.get(ref)

    def current_ref(self, key: int) -> str | None:
        """The live ref currently bound to ``key`` (None if none/destroyed)."""
        return self._current_by_key.get(key)

    def issued(self) -> int:
        """Total refs ever issued."""
        return self._counter

    def live(self) -> int:
        """Refs whose item has not been destroyed."""
        return sum(1 for e in self._entries.values() if not e.destroyed)

    def __len__(self) -> int:
        return len(self._entries)

    def __bool__(self) -> bool:
        return bool(self._entries)

"""Tests for RefRegistry: refs are identity+label bindings, never reused."""

from qt_pilot.registry import RefRegistry


def reg_with(*objs: object) -> tuple[RefRegistry, list[str]]:
    reg = RefRegistry()
    reg.new_generation()
    refs = [reg.register(o, id(o), "Button", f"label {i}") for i, o in enumerate(objs)]
    return reg, refs


class TestRefRegistry:
    def test_register_returns_ref(self):
        _, refs = reg_with(object())
        assert refs == ["@e1"]

    def test_register_increments(self):
        _, refs = reg_with(object(), object())
        assert refs == ["@e1", "@e2"]

    def test_same_item_and_label_keeps_its_ref(self):
        reg = RefRegistry()
        obj = object()
        r1 = reg.register(obj, 1, "Button", "OK")
        reg.new_generation()
        r2 = reg.register(obj, 1, "Button", "OK")
        assert r1 == r2
        assert len(reg) == 1

    def test_label_change_issues_a_new_ref_and_keeps_the_old_binding(self):
        reg = RefRegistry()
        obj = object()
        old = reg.register(obj, 1, "Button", "Start")
        new = reg.register(obj, 1, "Button", "Stop")
        assert new != old
        assert reg.resolve(old).label == "Start"
        assert reg.resolve(old).superseded_by == new
        assert reg.resolve(new).label == "Stop"
        assert reg.current_ref(1) == new

    def test_refs_are_never_reused(self):
        reg = RefRegistry()
        reg.register(object(), 1, "Button", "a")
        reg.register(object(), 2, "Button", "b")
        reg.mark_destroyed(1)
        reg.new_generation()
        ref = reg.register(object(), 3, "Button", "c")
        assert ref == "@e3"

    def test_resolve(self):
        obj = object()
        reg, refs = reg_with(obj)
        entry = reg.resolve(refs[0])
        assert entry.obj is obj
        assert entry.generation == 1
        assert entry.cls == "Button"

    def test_resolve_missing(self):
        reg = RefRegistry()
        assert reg.resolve("@e99") is None

    def test_mark_destroyed_tombstones_every_ref_of_the_item(self):
        reg = RefRegistry()
        obj = object()
        a = reg.register(obj, 1, "Button", "Start")
        b = reg.register(obj, 1, "Button", "Stop")
        assert reg.mark_destroyed(1) == 2
        for ref in (a, b):
            entry = reg.resolve(ref)
            assert entry.destroyed and entry.obj is None
        assert reg.current_ref(1) is None
        assert reg.live() == 0
        assert len(reg) == 2

    def test_address_reuse_after_destruction_gets_a_fresh_ref(self):
        reg = RefRegistry()
        first = reg.register(object(), 1, "Button", "OK")
        reg.mark_destroyed(1)
        second = reg.register(object(), 1, "Button", "OK")
        assert second != first
        assert reg.resolve(first).destroyed

    def test_watch_once_per_live_key(self):
        reg = RefRegistry()
        assert reg.watch(1) is True
        assert reg.watch(1) is False
        reg.mark_destroyed(1)
        assert reg.watch(1) is True

    def test_generation(self):
        reg = RefRegistry()
        assert reg.generation == 0
        assert reg.new_generation() == 1
        assert reg.generation == 1

    def test_bool_and_counts(self):
        reg = RefRegistry()
        assert not reg
        reg.register(object(), 1, "Button", None)
        assert reg
        assert reg.issued() == 1
        assert reg.live() == 1

    def test_gone_is_sticky_and_the_next_registration_gets_a_new_ref(self):
        reg = RefRegistry()
        obj = object()
        old = reg.register(obj, 1, "Button", "Keep")
        assert reg.mark_gone(1, "the item was hidden") == 1
        assert reg.resolve(old).gone == "the item was hidden"
        assert reg.mark_gone(1, "again") == 0          # the first reason is kept
        assert reg.resolve(old).gone == "the item was hidden"
        new = reg.register(obj, 1, "Button", "Keep")   # shown again, re-snapshotted
        assert new != old
        assert reg.resolve(new).gone is None
        assert reg.resolve(old).gone == "the item was hidden"

    def test_delegate_row_is_part_of_the_binding(self):
        reg = RefRegistry()
        obj = object()
        row1 = reg.register(obj, 1, "Button", "Open", index=1)
        assert reg.register(obj, 1, "Button", "Open", index=1) == row1
        row40 = reg.register(obj, 1, "Button", "Open", index=40)
        assert row40 != row1
        assert reg.resolve(row1).index == 1
        assert reg.resolve(row40).index == 40

    def test_describe(self):
        reg = RefRegistry()
        ref = reg.register(object(), 1, "Button", "OK")
        assert reg.resolve(ref).describe() == '@e1 [Button] "OK"'
        ref2 = reg.register(object(), 2, "Slider", None)
        assert reg.resolve(ref2).describe() == "@e2 [Slider] (no label)"

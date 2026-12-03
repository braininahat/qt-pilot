"""Deferred: settles once; cancellation and cleanups."""

from qt_pilot.deferred import Deferred


def test_resolve_reaches_the_listener_once_and_runs_cleanups():
    d = Deferred("wait")
    seen, cleaned = [], []
    d.add_cleanup(lambda: cleaned.append(1))
    d.on_settled(lambda value, error: seen.append((value, error)))
    d.resolve({"ok": True})
    d.resolve({"ok": False})
    d.reject(ValueError("late"))
    assert seen == [({"ok": True}, None)]
    assert cleaned == [1]


def test_reject_carries_the_error():
    d = Deferred()
    seen = []
    d.on_settled(lambda value, error: seen.append((value, error)))
    err = TimeoutError("timed out")
    d.reject(err)
    assert seen == [(None, err)]


def test_listener_added_after_settling_is_called_at_once():
    d = Deferred()
    d.resolve(42)
    seen = []
    d.on_settled(lambda value, error: seen.append(value))
    assert seen == [42]


def test_cancel_runs_cleanups_and_never_answers():
    d = Deferred()
    seen, cleaned = [], []
    d.on_settled(lambda value, error: seen.append(value))
    d.add_cleanup(lambda: cleaned.append(1))
    assert d.cancel() is True
    assert d.cancelled and d.settled
    d.resolve("late")
    assert seen == [] and cleaned == [1]
    assert d.cancel() is False

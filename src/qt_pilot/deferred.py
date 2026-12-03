"""A request result that is not ready yet.

A probe method that has to wait (``wait``) returns a :class:`Deferred`
instead of blocking the GUI thread; the server sends the JSON-RPC answer when
it settles. Qt-free, so it can be unit-tested on its own.
"""

from __future__ import annotations

from typing import Any, Callable

Listener = Callable[[Any, "BaseException | None"], None]


class Deferred:
    """Settles exactly once: resolved with a value, rejected with an error,
    or cancelled (its requester went away). Cleanup hooks run in every case.
    """

    def __init__(self, what: str = "request") -> None:
        self.what = what
        self.settled = False
        self.cancelled = False
        self._listener: Listener | None = None
        self._outcome: tuple[Any, BaseException | None] | None = None
        self._cleanups: list[Callable[[], None]] = []

    def on_settled(self, listener: Listener) -> None:
        """Call ``listener(value, error)`` when resolved or rejected (not
        cancelled) — at once if that already happened."""
        self._listener = listener
        if self._outcome is not None:
            listener(*self._outcome)

    def add_cleanup(self, hook: Callable[[], None]) -> None:
        self._cleanups.append(hook)

    def resolve(self, value: Any) -> None:
        self._settle(value, None)

    def reject(self, error: BaseException) -> None:
        self._settle(None, error)

    def cancel(self) -> bool:
        """Drop the request without answering; False if it had already settled."""
        if self.settled:
            return False
        self.settled = True
        self.cancelled = True
        self._run_cleanups()
        return True

    def _settle(self, value: Any, error: BaseException | None) -> None:
        if self.settled:
            return
        self.settled = True
        self._outcome = (value, error)
        self._run_cleanups()
        if self._listener is not None:
            self._listener(value, error)

    def _run_cleanups(self) -> None:
        hooks, self._cleanups = self._cleanups, []
        for hook in hooks:
            hook()

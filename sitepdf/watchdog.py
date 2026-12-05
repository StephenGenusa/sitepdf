"""End a run whose page visit hangs, e.g. after Playwright's driver dies.

When the driver process dies, Playwright's calls wait forever without raising,
and so do the calls that would clean up. A thread that times each visit is the
only way to stop such a run with a message.
"""
import os
import sys
import threading
import time
from contextlib import contextmanager

VISIT_LIMIT = 300.0  # seconds one page visit or print may take


def stop_hung_run(label: str, limit: float) -> None:
    """Explain and end the process. The archive commits as it goes, so visits so far are kept."""
    print(f"\nStopped: {label} took more than {limit / 60:g} min. "
          "The browser or Playwright's driver has stopped answering. "
          "The work done so far is saved; run the same command again "
          "to continue.", file=sys.stderr, flush=True)
    os._exit(3)


class Watchdog:
    def __init__(self, limit: float = VISIT_LIMIT, on_expire=None, *, poll: float = 1.0,
                 clock=time.monotonic):
        self.limit = limit
        self.on_expire = on_expire or (lambda label: stop_hung_run(label, limit))
        self.poll = poll
        self.clock = clock
        self._armed: dict[int, tuple[float, str]] = {}  # thread -> (start, label)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def __enter__(self) -> "Watchdog":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join()

    @contextmanager
    def guard(self, label: str):
        """Time one visit; each thread's visit is timed on its own."""
        me = threading.get_ident()
        with self._lock:
            self._armed[me] = (self.clock(), label)
        try:
            yield
        finally:
            with self._lock:
                self._armed.pop(me, None)

    def _watch(self) -> None:
        while not self._stop.wait(self.poll):
            with self._lock:
                armed = list(self._armed.values())
            now = self.clock()
            for start, label in armed:
                if now - start > self.limit:
                    self.on_expire(label)
                    return

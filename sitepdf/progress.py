"""Progress lines for the slow steps: one line redrawn in a terminal, a line now and then in a log."""
import sys
import time

TERMINAL_REFRESH = 0.1  # seconds between redraws in a terminal
LOG_INTERVAL = 30.0  # seconds between lines when output goes to a file or pipe
RATE_AFTER = 10.0  # seconds of work before a rate or time left is shown

_active: "Progress | None" = None  # the progress line on screen, if any


def say(text: str) -> None:
    """Print a message from code that has no progress object, e.g. a capture warning."""
    if _active is not None:
        _active.note(text)
    else:
        print(text)


class Progress:
    """Show how far a loop has got.

    In a terminal the line is redrawn in place. When output goes to a file or a
    pipe, a full line is printed at most once per `interval` seconds, so logs
    stay readable.
    """

    def __init__(self, label: str, total: int | None = None, *, stream=None,
                 clock=time.monotonic, interval: float = LOG_INTERVAL,
                 rate_unit: str = "", quiet: bool = False):
        self.label = label
        self.total = total
        self.stream = stream if stream is not None else sys.stdout
        self.quiet = quiet
        self.clock = clock
        self.interval = interval
        self.rate_unit = rate_unit
        try:
            self.tty = not quiet and self.stream.isatty()
        except (AttributeError, ValueError):
            self.tty = False
        self.started: tuple[float, int] | None = None
        self.last_draw: float | None = None
        self.line = ""  # the progress line on screen, terminal only
        self.width = 0

    @classmethod
    def silent(cls) -> "Progress":
        """Show no counts or steps; notes still print."""
        return cls("", quiet=True)

    def update(self, done: int, extra: str = "") -> None:
        if self.quiet:
            return
        now = self.clock()
        if self.started is None:
            self.started = (now, done)
        wait = TERMINAL_REFRESH if self.tty else self.interval
        if self.last_draw is not None and now - self.last_draw < wait:
            return
        self.last_draw = now
        global _active
        _active = self
        self._show(self._text(done, extra, now))

    def note(self, text: str) -> None:
        """Print a line that stays, e.g. a warning; the progress line comes back below it."""
        if self.tty and self.width:
            self._write("\r" + text.ljust(self.width) + "\n")
            self.width = 0
            if self.line:
                self._show(self.line)
        else:
            self._write(text + "\n")

    def step(self, text: str) -> None:
        """Show a step with no count, e.g. "Saving PDF..."."""
        if self.quiet:
            return
        self._show(text)

    def finish(self) -> None:
        """Blank the terminal line so the next print starts clean."""
        global _active
        if _active is self:
            _active = None
        if not self.tty or not self.width:
            return
        self._write("\r" + " " * self.width + "\r")
        self.width = 0
        self.line = ""

    def _text(self, done: int, extra: str, now: float) -> str:
        if self.total:
            parts = [f"{done:,} of {self.total:,} ({done * 100 // self.total}%)"]
        else:
            parts = [f"{done:,} done"]
        if extra:
            parts.append(extra)
        start_time, start_done = self.started
        elapsed = now - start_time
        if elapsed >= RATE_AFTER and done > start_done:
            rate = (done - start_done) / elapsed
            if self.total:
                if done < self.total:
                    parts.append(_time_left((self.total - done) / rate))
            elif self.rate_unit:
                parts.append(f"{rate:.1f} {self.rate_unit}/s")
        return f"{self.label}: " + ", ".join(parts)

    def _show(self, text: str) -> None:
        if self.tty:
            self._write("\r" + text.ljust(self.width))
            self.width = max(self.width, len(text))
            self.line = text
        else:
            self._write(text + "\n")

    def _write(self, text: str) -> None:
        self.stream.write(text)
        self.stream.flush()


def _time_left(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "under 1 min left"
    if minutes < 60:
        return f"about {minutes} min left"
    return f"about {minutes // 60} h {minutes % 60} min left"

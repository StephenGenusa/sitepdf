import io

from sitepdf.progress import Progress


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Tty(io.StringIO):
    def isatty(self):
        return True


def test_terminal_redraws_one_line():
    out, clock = Tty(), Clock()
    p = Progress("Printing", total=10, stream=out, clock=clock)
    p.update(1)
    clock.now = 1
    p.update(2)
    text = out.getvalue()
    assert "\n" not in text
    assert text.count("\r") == 2
    assert text.endswith("Printing: 2 of 10 (20%)")


def test_terminal_skips_redraws_closer_than_the_refresh_time():
    out, clock = Tty(), Clock()
    p = Progress("Printing", total=10, stream=out, clock=clock)
    p.update(1)
    clock.now = 0.05
    p.update(2)
    assert out.getvalue().count("\r") == 1


def test_shorter_line_clears_the_rest_of_the_old_one():
    out, clock = Tty(), Clock()
    p = Progress("Visiting pages", stream=out, clock=clock)
    p.update(1, "1,000 waiting")
    clock.now = 1
    p.update(2, "9 waiting")
    last = out.getvalue().split("\r")[-1]
    assert last.startswith("Visiting pages: 2 done, 9 waiting")
    assert len(last) == len("Visiting pages: 1 done, 1,000 waiting")


def test_log_prints_a_line_every_interval():
    out, clock = io.StringIO(), Clock()
    p = Progress("Printing", total=100, stream=out, clock=clock, interval=30)
    p.update(1)
    clock.now = 10
    p.update(2)
    clock.now = 31
    p.update(3)
    assert out.getvalue().splitlines() == ["Printing: 1 of 100 (1%)",
                                           "Printing: 3 of 100 (3%), about 25 min left"]
    assert "\r" not in out.getvalue()


def test_time_left_appears_once_there_is_a_rate():
    out, clock = io.StringIO(), Clock()
    p = Progress("Printing", total=100, stream=out, clock=clock, interval=30)
    p.update(0)
    clock.now = 60
    p.update(20)
    assert out.getvalue().splitlines()[-1] == \
        "Printing: 20 of 100 (20%), about 4 min left"


def test_open_ended_count_shows_a_rate():
    out, clock = io.StringIO(), Clock()
    p = Progress("Visiting pages", stream=out, clock=clock, interval=30, rate_unit="pages")
    p.update(0)
    clock.now = 40
    p.update(20, "5 waiting")
    assert out.getvalue().splitlines()[-1] == \
        "Visiting pages: 20 done, 5 waiting, 0.5 pages/s"


def test_note_prints_on_its_own_line_and_the_progress_line_returns():
    out, clock = Tty(), Clock()
    p = Progress("Printing", total=10, stream=out, clock=clock)
    p.update(3)
    p.note("  retrying later: https://e.com/a")
    text = out.getvalue()
    assert "\r  retrying later: https://e.com/a" in text
    # the note line is padded to cover the progress line it replaces
    note_line = text.split("\r")[-2]
    assert note_line.rstrip(" \n") == "  retrying later: https://e.com/a"
    assert note_line.endswith("\n")
    assert text.endswith("\rPrinting: 3 of 10 (30%)")


def test_log_note_is_a_plain_line():
    out, clock = io.StringIO(), Clock()
    p = Progress("Printing", total=10, stream=out, clock=clock)
    p.note("  retrying later: https://e.com/a")
    assert out.getvalue() == "  retrying later: https://e.com/a\n"


def test_step_and_finish():
    out, clock = Tty(), Clock()
    p = Progress("Merging", total=2, stream=out, clock=clock)
    p.update(2)
    p.step("Saving PDF...")
    p.finish()
    text = out.getvalue()
    assert "\rSaving PDF..." in text
    # finish blanks the line and leaves the cursor at its start
    assert text.endswith("\r")
    assert text.split("\r")[-2].strip() == ""


def test_log_step_prints_a_line_and_finish_adds_nothing():
    out, clock = io.StringIO(), Clock()
    p = Progress("Merging", total=2, stream=out, clock=clock)
    p.step("Saving PDF...")
    p.finish()
    assert out.getvalue() == "Saving PDF...\n"


def test_silent_progress_prints_only_notes(capsys):
    p = Progress.silent()
    p.update(1)
    p.note("FAILED to print x")
    p.step("Saving PDF...")
    p.finish()
    assert capsys.readouterr().out == "FAILED to print x\n"


def test_no_time_left_once_everything_is_done():
    out, clock = io.StringIO(), Clock()
    p = Progress("Printing", total=4, stream=out, clock=clock, interval=30)
    p.update(0)
    clock.now = 40
    p.update(4)
    assert out.getvalue().splitlines()[-1] == "Printing: 4 of 4 (100%)"


def test_say_prints_below_the_active_progress_line(monkeypatch):
    import sitepdf.progress as progress
    out, clock = Tty(), Clock()
    p = Progress("Visiting pages", stream=out, clock=clock)
    p.update(5)
    progress.say("  warning: x")
    assert out.getvalue().endswith("  warning: x".ljust(len("Visiting pages: 5 done"))
                                   + "\n\rVisiting pages: 5 done")
    p.finish()
    printed = []
    monkeypatch.setattr("builtins.print", lambda text: printed.append(text))
    progress.say("after")
    assert printed == ["after"]

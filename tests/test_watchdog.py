import threading
import time

from sitepdf.watchdog import Watchdog


def test_a_visit_that_runs_over_the_limit_calls_on_expire_with_its_label():
    expired = threading.Event()
    seen = []

    def on_expire(label):
        seen.append(label)
        expired.set()

    with Watchdog(0.05, on_expire, poll=0.01) as dog:
        with dog.guard("https://e.com/slow"):
            assert expired.wait(2)
    assert seen == ["https://e.com/slow"]


def test_visits_that_finish_in_time_never_expire():
    seen = []
    with Watchdog(0.2, seen.append, poll=0.01) as dog:
        for _ in range(5):
            with dog.guard("fast"):
                time.sleep(0.01)
        time.sleep(0.3)  # idle time between visits does not count
    assert seen == []


def test_expires_only_once():
    seen = []
    with Watchdog(0.02, seen.append, poll=0.005) as dog:
        with dog.guard("slow"):
            time.sleep(0.2)
    assert seen == ["slow"]


def test_default_on_expire_explains_and_exits(monkeypatch, capsys):
    import sitepdf.watchdog as watchdog
    codes = []
    monkeypatch.setattr(watchdog.os, "_exit", codes.append)
    watchdog.stop_hung_run("https://e.com/x", 300)
    err = capsys.readouterr().err
    assert "https://e.com/x" in err and "5 min" in err and "run the same command again" in err
    assert codes == [3]


def test_each_thread_is_timed_on_its_own():
    expired = threading.Event()
    seen = []

    def on_expire(label):
        seen.append(label)
        expired.set()

    with Watchdog(0.1, on_expire, poll=0.01) as dog:
        def quick():
            for _ in range(20):
                with dog.guard("quick"):
                    time.sleep(0.005)

        def stuck():
            with dog.guard("stuck page"):
                expired.wait(2)

        threads = [threading.Thread(target=quick), threading.Thread(target=stuck)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert seen == ["stuck page"]

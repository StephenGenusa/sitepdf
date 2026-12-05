import threading
from contextlib import contextmanager

from sitepdf.workers import run_workers


class Opener:
    """Counts how many workers were opened and closed, and on which threads."""

    def __init__(self, fail_first: int = 0):
        self.opened = 0
        self.closed = 0
        self.threads = set()
        self.fail_first = fail_first
        self.lock = threading.Lock()

    @contextmanager
    def __call__(self):
        with self.lock:
            self.opened += 1
            if self.opened <= self.fail_first:
                raise RuntimeError("browser would not start")
            self.threads.add(threading.get_ident())
        try:
            yield "worker"
        finally:
            with self.lock:
                self.closed += 1


def double(worker, job):
    assert worker == "worker"
    return job * 2


def test_every_job_is_done_once():
    opener = Opener()
    results = list(run_workers([1, 2, 3, 4, 5], opener, double, workers=3))
    assert sorted((job, result, error) for job, result, error in results) == [
        (1, 2, None), (2, 4, None), (3, 6, None), (4, 8, None), (5, 10, None)]
    assert opener.opened == 3 and opener.closed == 3


def test_workers_run_at_the_same_time():
    barrier = threading.Barrier(2, timeout=5)

    def wait_for_the_other(worker, job):
        barrier.wait()  # breaks after 5 s if the jobs run one at a time
        return job

    results = list(run_workers([1, 2], Opener(), wait_for_the_other, workers=2))
    assert [error for _, _, error in results] == [None, None]


def test_no_more_threads_than_jobs_and_none_for_no_jobs():
    opener = Opener()
    assert len(list(run_workers([1], opener, double, workers=4))) == 1
    assert opener.opened == 1
    empty = Opener()
    assert list(run_workers([], empty, double, workers=4)) == []
    assert empty.opened == 0


def test_a_job_that_raises_does_not_stop_the_others():
    def flaky(worker, job):
        if job == 2:
            raise TimeoutError("page timed out")
        return job

    results = {job: (result, error) for job, result, error in
               run_workers([1, 2, 3], Opener(), flaky, workers=2)}
    assert results[1] == (1, None) and results[3] == (3, None)
    assert isinstance(results[2][1], TimeoutError)


def test_a_worker_that_cannot_start_leaves_its_jobs_to_others():
    opener = Opener(fail_first=1)
    results = list(run_workers([1, 2, 3, 4], opener, double, workers=2))
    assert sorted(result for _, result, _ in results) == [2, 4, 6, 8]
    assert all(error is None for _, _, error in results)


def test_when_no_worker_starts_every_job_reports_the_error():
    opener = Opener(fail_first=99)
    results = list(run_workers([1, 2, 3], opener, double, workers=2))
    assert sorted(job for job, _, _ in results) == [1, 2, 3]
    for _, result, error in results:
        assert result is None
        assert "browser would not start" in str(error)


def test_one_worker_is_allowed():
    assert [r for _, r, _ in run_workers([1, 2], Opener(), double, workers=1)] == [2, 4]


def test_a_worker_that_keeps_failing_is_reopened():
    opened = []

    @contextmanager
    def open_worker():
        number = len(opened)
        opened.append(number)
        yield number

    def call(worker, job):
        if worker == 0:
            raise RuntimeError("browser crashed")
        return job

    results = list(run_workers(list(range(20)), open_worker, call, workers=1))
    assert sorted(job for job, _, _ in results) == list(range(20))
    assert len([job for job, _, error in results if error is not None]) == 3
    assert opened == [0, 1]

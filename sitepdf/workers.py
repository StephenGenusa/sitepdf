"""Run jobs on several threads, each with one worker it keeps for all its jobs."""
import queue
import threading

_FINISHED = object()
FAILURES_BEFORE_REOPEN = 3


def run_workers(jobs: list, open_worker, call, workers: int = 1):
    """Yield (job, result, error) for each job as it finishes.

    Each thread enters open_worker() once, e.g. to start a browser, and calls
    call(worker, job) for every job it takes. A job that raises is yielded with
    its exception. A thread that fails FAILURES_BEFORE_REOPEN jobs in a row
    closes its worker and opens a fresh one. A thread that cannot open its
    worker leaves its jobs to the other threads; if no thread can, every job is
    yielded with that error.
    """
    if not jobs:
        return
    todo: queue.Queue = queue.Queue()
    for job in jobs:
        todo.put(job)
    results: queue.Queue = queue.Queue()
    stop = threading.Event()

    def thread_main():
        error = None
        try:
            reopen = True
            while reopen and not stop.is_set():
                reopen = False
                with open_worker() as worker:
                    failures = 0
                    while not stop.is_set():
                        try:
                            job = todo.get_nowait()
                        except queue.Empty:
                            break
                        try:
                            results.put((job, call(worker, job), None))
                            failures = 0
                        except Exception as exc:
                            results.put((job, None, exc))
                            failures += 1
                            if failures == FAILURES_BEFORE_REOPEN:
                                reopen = True
                                break
        except Exception as exc:
            error = exc
        finally:
            results.put((_FINISHED, None, error))

    count = max(1, min(workers, len(jobs)))
    threads = [threading.Thread(target=thread_main, daemon=True) for _ in range(count)]
    for thread in threads:
        thread.start()
    finished = 0
    start_error = None
    try:
        while finished < count:
            try:
                # a timeout lets Ctrl+C through on Windows
                job, result, error = results.get(timeout=0.5)
            except queue.Empty:
                continue
            if job is _FINISHED:
                finished += 1
                start_error = error or start_error
                continue
            yield job, result, error
    finally:
        stop.set()
        for thread in threads:
            thread.join()
    while True:
        try:
            job = todo.get_nowait()
        except queue.Empty:
            break
        yield job, None, start_error or RuntimeError("no worker could start")

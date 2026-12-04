"""Bounded, ordered CPU jobs; SQLite and final outputs stay in the parent."""

import multiprocessing
import os
import signal
import time
from collections import deque
from concurrent.futures import Future, ProcessPoolExecutor


def job_started():
    return os.getpid(), time.monotonic(), time.process_time()


def job_finished(start):
    pid, wall, cpu = start
    return pid, wall, time.monotonic(), time.process_time() - cpu


class WorkerActivity:
    """Report real worker PIDs/CPU use and bounded samples of job overlap."""

    def __init__(self):
        self.processes = {}
        self.events = []
        self.jobs = 0

    def add(self, record):
        pid, began, ended, cpu = record
        item = self.processes.setdefault(pid, {"jobs": 0, "cpu_seconds": 0.0})
        item["jobs"] += 1
        item["cpu_seconds"] += cpu
        self.jobs += 1
        if len(self.events) < 512:
            self.events.extend([(began, 1), (ended, -1)])

    def report(self, elapsed):
        active = peak = 0
        for _, change in sorted(self.events):
            active += change
            peak = max(peak, active)
        cpu = sum(p["cpu_seconds"] for p in self.processes.values())
        return {
            "processes_seen": len(self.processes),
            "jobs": self.jobs,
            "worker_cpu_seconds": cpu,
            "average_cpu_cores_in_jobs": cpu / elapsed if elapsed else 0.0,
            "observed_overlapping_jobs": peak,
            "overlap_sample_jobs": len(self.events) // 2,
            "processes": {str(pid): value for pid, value in sorted(self.processes.items())},
        }


def _worker_init(initializer=None, initargs=()):
    # The parent handles Ctrl+C, cancels pending work and closes the output.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if initializer is not None:
        initializer(*initargs)


def ordered_map(function, items, workers=1, should_submit=None, initializer=None, initargs=()):
    """Keep at most two jobs per worker in flight, including completed results.

    Spawn avoids inheriting SQLite connections or the live status thread.
    Yield in input order so archive layout and terrain copy order are stable.
    Lightweight passthrough jobs can stay in the parent via should_submit.
    """
    if not isinstance(workers, int) or isinstance(workers, bool) or not 1 <= workers <= 64:
        raise ValueError("workers must be an integer between 1 and 64")
    if workers == 1:
        if initializer is not None:
            initializer(*initargs)
        source = iter(items)
        try:
            yield from map(function, source)
        finally:
            close = getattr(source, "close", None)
            if close is not None:
                close()
        return
    source = iter(items)
    pending = deque()
    with ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_worker_init,
        initargs=(initializer, initargs),
    ) as executor:
        try:
            exhausted = False
            while pending or not exhausted:
                while not exhausted and len(pending) < 2 * workers:
                    try:
                        item = next(source)
                    except StopIteration:
                        exhausted = True
                        break
                    if should_submit is None or should_submit(item):
                        future = executor.submit(function, item)
                    else:
                        future = Future()
                        future.set_result(function(item))
                    pending.append(future)
                if pending:
                    yield pending.popleft().result()
        finally:
            for future in pending:
                future.cancel()
            close = getattr(source, "close", None)
            if close is not None:
                close()

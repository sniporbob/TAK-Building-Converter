"""Time-based status output, including while the main thread waits for I/O."""

import math
import sys
import threading
import time
from contextlib import contextmanager


def add_progress_options(parser):
    parser.add_argument(
        "--progress-interval",
        type=float,
        default=5,
        help="Seconds between status updates (default: 5); 0 keeps phase messages only",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="Suppress progress messages; keep results and errors"
    )


class Progress:
    def __init__(self, interval=5, quiet=False, stream=None):
        if not math.isfinite(interval) or interval < 0:
            raise ValueError("progress-interval must be finite and non-negative")
        self.interval = interval
        self.quiet = quiet
        self.stream = stream if stream is not None else sys.stderr
        self.started = time.monotonic()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._phase = "Starting"
        self._fields = {}
        self._activity = ""

    @property
    def elapsed(self):
        return time.monotonic() - self.started

    def __enter__(self):
        if not self.quiet and self.interval:
            self._thread = threading.Thread(
                target=self._heartbeat, name="atak-progress", daemon=True
            )
            self._thread.start()
        return self

    def __exit__(self, *error):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)

    def phase(self, label, **fields):
        with self._lock:
            self._phase = label
            self._fields = fields
            self._activity = ""
            self.emit()

    def update(self, **fields):
        if self.quiet:
            return
        with self._lock:
            self._fields.update(fields)

    @contextmanager
    def activity(self, description):
        with self._lock:
            previous = self._activity
            self._activity = description
        try:
            yield
        finally:
            with self._lock:
                self._activity = previous

    def emit(self):
        if self.quiet:
            return
        with self._lock:
            elapsed = int(self.elapsed)
            stamp = f"{elapsed // 60:02d}:{elapsed % 60:02d}"
            values = "; ".join(
                f"{key.replace('_', ' ')} {value}" for key, value in self._fields.items()
            )
            text = f"[{stamp}] {self._phase}"
            if values:
                text += ": " + values
            if self._activity:
                text += " — " + self._activity
            print(text, file=self.stream, flush=True)

    def _heartbeat(self):
        # This thread only prints cached status; it never touches SQLite/GDAL.
        while not self._stop.wait(self.interval):
            self.emit()

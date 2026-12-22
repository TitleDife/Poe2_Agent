"""Poll files for changes; fire only once a new value has been stable for two polls."""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

Signature = tuple[int, int] | None  # (mtime_ns, size), None: missing
STABLE_POLLS = 2


def _signature(path: Path) -> Signature:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


class _Track:
    def __init__(self, sig: Signature) -> None:
        self.fired = sig  # value last reported (or the baseline at start)
        self.last = sig
        self.count = STABLE_POLLS


class FileWatcher:
    """Calls on_change(path) when a file's mtime+size changed and then held for two polls.

    The values present when the watcher is created are the baseline: they do not fire.
    A file that disappears is not reported; when it comes back it fires once stable.
    """

    def __init__(self, paths: list[Path], on_change: Callable[[Path], None],
                 interval_s: float = 1.0) -> None:
        self.paths = [Path(p) for p in paths]
        self.on_change = on_change
        self.interval_s = interval_s
        self._tracks = {p: _Track(_signature(p)) for p in self.paths}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="file-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=5)

    def poll(self) -> None:
        """One polling pass (the thread calls this every interval_s)."""
        for path, track in self._tracks.items():
            sig = _signature(path)
            if sig != track.last:
                track.last, track.count = sig, 1
            else:
                track.count += 1
            if sig is not None and sig != track.fired and track.count >= STABLE_POLLS:
                track.fired = sig
                try:
                    self.on_change(path)
                except Exception:
                    log.exception("file watcher callback failed for %s", path)

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            self.poll()

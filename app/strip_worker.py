"""A single background thread that makes frame strips, one file at a time.

Strips are made after an upload completes, so the editor rarely waits. A request for a strip
that is not made yet moves that file to the front of the line and waits for it. A strip and
its layout sidecar live on disk, so a strip made before a restart is served without remaking.
"""
import json
import logging
import os
import threading
from collections import deque
from dataclasses import asdict
from pathlib import Path

from fastapi import Depends

from app.config import Settings, get_settings
from app.errors import ApiError
from app.storage import Store, get_store
from app.strips import StripError, StripLayout, make_strip

logger = logging.getLogger(__name__)

# A file whose strip failed this many times is not tried again (until it is uploaded anew).
MAX_ATTEMPTS = 2


def _busy() -> ApiError:
    return ApiError(503, "strip_busy",
                    "The pictures for this clip are still being made. Try again.")


def _failed() -> ApiError:
    return ApiError(500, "strip_failed", "Pictures could not be made for this clip.")


def _wrong_kind() -> ApiError:
    return ApiError(422, "wrong_file_kind", "Pictures can only be made for videos and photos.")


class StripWorker:
    def __init__(self, store: Store):
        self.store = store
        self._cond = threading.Condition(threading.Lock())
        self._pending: deque[str] = deque()
        self._current: str | None = None
        self._failures: dict[str, int] = {}  # file_id -> failed attempts
        self._thread: threading.Thread | None = None
        self._stopping = False

    # ---- lifecycle ----

    def start(self) -> None:
        with self._cond:
            if self._thread and self._thread.is_alive():
                return
            self._stopping = False
            self._thread = threading.Thread(target=self._run, name="strip-worker", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
            thread = self._thread
        if thread:
            thread.join(timeout=30)

    # ---- public API ----

    def enqueue(self, file_id: str) -> None:
        """Queue a strip at the back of the line. No-op for audio, a missing file, or a strip
        already made, queued or failed."""
        try:
            meta = self.store.get_file(file_id)
        except ApiError:
            return
        if meta.kind == "audio" or self._load(file_id) is not None:
            return
        with self._cond:
            if (file_id in self._pending or file_id == self._current
                    or file_id in self._failures):
                return
            self._pending.append(file_id)
            self._cond.notify_all()

    def get(self, file_id: str, timeout: float = 60) -> tuple[Path, StripLayout]:
        """The strip and its layout, made now (ahead of the rest of the line) if need be."""
        meta = self.store.get_file(file_id)  # 404 unknown_file
        if meta.kind == "audio":
            raise _wrong_kind()
        made = self._load(file_id)
        if made is not None:
            return made
        with self._cond:
            failures = self._failures.get(file_id, 0)
            if failures >= MAX_ATTEMPTS:
                raise _failed()
            if file_id != self._current:
                if file_id in self._pending:
                    self._pending.remove(file_id)
                self._pending.appendleft(file_id)
                self._cond.notify_all()
            finished = self._cond.wait_for(
                lambda: self._stopping or (file_id != self._current
                                           and file_id not in self._pending),
                timeout=timeout)
            failed = self._failures.get(file_id, 0) > failures
        if failed:
            raise _failed()
        made = self._load(file_id)
        if made is not None:
            return made
        self.store.get_file(file_id)  # deleted while it was being made: 404
        if not finished or self._stopping:
            raise _busy()
        raise _failed()

    def wait_idle(self, timeout: float) -> bool:
        """Wait until nothing is queued or being made. True if that happened in time."""
        with self._cond:
            return self._cond.wait_for(
                lambda: not self._pending and self._current is None, timeout=timeout)

    # ---- internals ----

    def _load(self, file_id: str) -> tuple[Path, StripLayout] | None:
        path = self.store.strip_path(file_id)
        try:
            layout = StripLayout(**json.loads(self.store.strip_layout_path(file_id).read_text()))
        except (OSError, ValueError, TypeError):
            return None
        return (path, layout) if path.exists() else None

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._pending and not self._stopping:
                    self._cond.wait()
                if self._stopping:
                    return
                file_id = self._current = self._pending.popleft()
            ok = False
            try:
                ok = self._make_one(file_id)
            except Exception:  # the worker must never die
                logger.exception("strip worker error")
            with self._cond:
                self._current = None
                if ok:
                    self._failures.pop(file_id, None)
                else:
                    self._failures[file_id] = self._failures.get(file_id, 0) + 1
                self._cond.notify_all()

    def _make_one(self, file_id: str) -> bool:
        """Make one strip. False if it failed; True if made, or if the file is gone."""
        try:
            meta = self.store.get_file(file_id)
        except ApiError:
            return True
        dest = self.store.strip_path(file_id)
        sidecar = self.store.strip_layout_path(file_id)
        try:
            layout = make_strip(meta, dest)
            tmp = sidecar.with_name(sidecar.name + ".tmp")
            try:
                tmp.write_text(json.dumps(asdict(layout)))
                os.replace(tmp, sidecar)
            finally:
                tmp.unlink(missing_ok=True)
        except (StripError, OSError):
            logger.warning("could not make a strip for %s", file_id, exc_info=True)
            self.store.remove_strip(file_id)
            return False
        # Deleted while it was being made: its cleanup has already run, so do it here.
        try:
            self.store.get_file(file_id)
        except ApiError:
            self.store.remove_strip(file_id)
        return True


_workers: dict[str, StripWorker] = {}
_workers_lock = threading.Lock()


def get_strip_worker(settings: Settings = Depends(get_settings),
                     store: Store = Depends(get_store)) -> StripWorker:
    key = str(settings.studio_data_dir)
    with _workers_lock:
        if key not in _workers:
            _workers[key] = StripWorker(store)
        return _workers[key]

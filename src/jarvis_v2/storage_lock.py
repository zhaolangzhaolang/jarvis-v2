"""Small cross-platform advisory file lock for local JSON stores."""
from __future__ import annotations

import math
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

_REGISTRY_GUARD = threading.Lock()
_LOCKS: dict[str, threading.RLock] = {}
_DEPTHS = threading.local()


class InterProcessFileLock:
    """Serialize cooperating threads and processes using one stable lock file."""

    def __init__(self, path: str | Path, timeout: float = 10.0) -> None:
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            raise ValueError("存储锁超时时间必须是有限的非负数")
        self.path = Path(path)
        self.timeout = float(timeout)
        self.key = str(self.path.resolve())
        with _REGISTRY_GUARD:
            self._thread_lock = _LOCKS.setdefault(self.key, threading.RLock())

    def _acquire_os_lock(self, stream) -> None:
        deadline = time.monotonic() + self.timeout
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    # Lock byte zero before initializing it. Initializing before
                    # acquiring the OS lock races when several processes create
                    # the same empty lock file at startup.
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    if os.fstat(stream.fileno()).st_size == 0:
                        stream.seek(0)
                        stream.write(bytes([0]))
                        stream.flush()
                    return
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"等待存储锁超时：{self.path}")
                    time.sleep(0.05)
        else:
            import fcntl
            while True:
                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"等待存储锁超时：{self.path}")
                    time.sleep(0.05)

    @contextmanager
    def acquire(self) -> Iterator[None]:
        if not self._thread_lock.acquire(timeout=self.timeout):
            raise TimeoutError(f"等待存储线程锁超时：{self.path}")
        depths = getattr(_DEPTHS, "values", None)
        if depths is None:
            depths = {}
            _DEPTHS.values = depths
        depth = depths.get(self.key, 0)
        stream = None
        try:
            if depth:
                depths[self.key] = depth + 1
            else:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                stream = self.path.open("a+b")
                self._acquire_os_lock(stream)
                depths[self.key] = 1
            try:
                yield
            finally:
                if depth:
                    depths[self.key] = depth
                else:
                    depths.pop(self.key, None)
                    if stream is not None:
                        if os.name == "nt":
                            import msvcrt
                            stream.seek(0)
                            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                        stream.close()
        finally:
            if stream is not None and not stream.closed:
                stream.close()
            self._thread_lock.release()

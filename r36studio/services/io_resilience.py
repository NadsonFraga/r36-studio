"""Shared Windows/exFAT resilient I/O helpers (atomic replace, fsync, space checks, speed meter)."""

from __future__ import annotations

from collections import deque
import errno
import os
from pathlib import Path
import shutil
import threading
import time
from typing import Optional

TMP_SUFFIX = ".r36tmp"
TRANSIENT_WIN_ERRORS = {5, 32, 33}  # ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION
DISK_FULL_WIN_ERRORS = {112}  # ERROR_DISK_FULL
DEFAULT_RETRY_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.6, 1.0)


def is_transient_lock_error(exc: BaseException) -> bool:
    """Return True when an OSError looks like a transient Defender/Explorer/Indexer lock on Windows."""
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        winerr = getattr(exc, "winerror", None)
        if winerr in TRANSIENT_WIN_ERRORS:
            return True
        if exc.errno in {errno.EACCES, errno.EPERM}:
            return True
    return False


def is_disk_full_error(exc: BaseException) -> bool:
    """Return True when an OSError represents out-of-space (ENOSPC / WinError 112)."""
    if not isinstance(exc, OSError):
        return False
    if exc.errno == errno.ENOSPC:
        return True
    if getattr(exc, "winerror", None) in DISK_FULL_WIN_ERRORS:
        return True
    return False


def make_tmp_path(dest_path: Path) -> Path:
    """Return deterministic sibling temporary path (<filename>.r36tmp) on the same filesystem."""
    return dest_path.with_name(dest_path.name + TMP_SUFFIX)


def atomic_replace_with_retry(
    tmp_path: Path,
    dest_path: Path,
    retries: int = 6,
    delays: tuple[float, ...] = DEFAULT_RETRY_DELAYS,
) -> None:
    """Atomically replace dest_path with tmp_path, retrying transient Windows Defender/Explorer locks."""
    attempts = max(1, int(retries))
    last_exc: Optional[BaseException] = None
    for idx in range(attempts):
        try:
            os.replace(tmp_path, dest_path)
            return
        except OSError as exc:
            last_exc = exc
            if idx + 1 >= attempts or not is_transient_lock_error(exc):
                raise
            delay = delays[min(idx, len(delays) - 1)] if delays else 0.1
            time.sleep(delay)
    if last_exc is not None:
        raise last_exc


def fsync_file_with_retry(
    path: Path,
    retries: int = 4,
    delays: tuple[float, ...] = (0.05, 0.1, 0.2, 0.4),
) -> bool:
    """Flush OS write-back cache for a finalized file to physical media (returns True if flushed).

    On Windows, FlushFileBuffers (os.fsync) requires a write-capable handle ('r+b').
    """
    attempts = max(1, int(retries))
    for idx in range(attempts):
        try:
            with path.open("r+b") as fh:
                fh.flush()
                os.fsync(fh.fileno())
            return True
        except OSError as exc:
            if idx + 1 >= attempts or not is_transient_lock_error(exc):
                return False
            delay = delays[min(idx, len(delays) - 1)] if delays else 0.1
            time.sleep(delay)
    return False


def atomic_write_bytes(
    dest_path: Path,
    data: bytes,
    *,
    do_fsync: bool = False,
    retries: int = 6,
) -> None:
    """Write bytes to a sibling .r36tmp file, optionally fsync, then atomically replace dest_path."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = make_tmp_path(dest_path)
    try:
        with tmp_path.open("wb") as fh:
            fh.write(data)
            fh.flush()
            if do_fsync:
                os.fsync(fh.fileno())
        atomic_replace_with_retry(tmp_path, dest_path, retries=retries)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def ensure_parent_dir_safe(
    dest_path: Path,
    made_dirs: set[Path],
    base_root: Optional[Path] = None,
) -> None:
    """Ensure dest_path.parent exists as a directory and detect file-vs-directory conflicts explicitly.

    Raises FileExistsError (instead of opaque WinError 183) if an ancestor is an existing file or if
    dest_path itself already exists as a directory.
    """
    parent = dest_path.parent
    if parent not in made_dirs:
        # Walk up ancestors up to base_root (or drive root) to catch existing files blocking directory creation
        chain: list[Path] = []
        cur = parent
        stop_at = base_root.resolve() if base_root is not None else None
        while True:
            if cur in made_dirs:
                break
            chain.append(cur)
            if stop_at is not None:
                try:
                    if cur.resolve() == stop_at:
                        break
                except OSError:
                    pass
            nxt = cur.parent
            if nxt == cur:
                break
            cur = nxt
        for anc in reversed(chain):
            if anc.is_file():
                raise FileExistsError(
                    f"Conflito arquivo/pasta no destino: '{anc}' já existe como arquivo "
                    f"(não é possível criar pasta para '{dest_path.name}')."
                )
        parent.mkdir(parents=True, exist_ok=True)
        made_dirs.add(parent)

    if dest_path.is_dir():
        raise FileExistsError(
            f"Conflito pasta/arquivo no destino: '{dest_path}' já existe como pasta "
            "(o backup contém um arquivo com o mesmo nome)."
        )


def cleanup_orphan_tmp_files(directories: set[Path]) -> int:
    """Remove leftover *.r36tmp files from the given directories (non-recursive per dir)."""
    removed = 0
    for d in directories:
        if not d.is_dir():
            continue
        try:
            with os.scandir(d) as it:
                for entry in it:
                    if entry.is_file(follow_symlinks=False) and entry.name.endswith(TMP_SUFFIX):
                        try:
                            Path(entry.path).unlink()
                            removed += 1
                        except OSError:
                            pass
        except OSError:
            continue
    return removed


def check_free_space(target_dir: Path, required_bytes: int, margin_bytes: int) -> tuple[bool, int, int]:
    """Return (fits, free_bytes, total_required) checking target_dir (or its nearest existing parent)."""
    probe = target_dir
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    total_req = max(0, int(required_bytes)) + max(0, int(margin_bytes))
    return usage.free >= total_req, int(usage.free), total_req


class MovingAverageSpeed:
    """Thread-safe sliding-window transfer speed calculator."""

    def __init__(self, window_seconds: float = 5.0) -> None:
        self.window_seconds = max(0.5, float(window_seconds))
        self._samples: deque[tuple[float, int]] = deque()
        self._lock = threading.Lock()

    def record(self, total_bytes: int, now: Optional[float] = None) -> int:
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            self._samples.append((ts, int(total_bytes)))
            cutoff = ts - self.window_seconds
            while len(self._samples) > 2 and self._samples[0][0] < cutoff:
                self._samples.popleft()
            if len(self._samples) < 2:
                return 0
            oldest_ts, oldest_bytes = self._samples[0]
            dt = ts - oldest_ts
            if dt <= 0.05:
                return 0
            delta = max(0, int(total_bytes) - oldest_bytes)
            return int(delta / dt)

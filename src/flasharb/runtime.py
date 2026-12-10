"""OS-owned locks are released automatically on process exit, including crashes."""

import os
from pathlib import Path


def worker_status(store):
    """Probe the OS lock without creating a file or trusting a persisted running flag."""
    path = store.path.resolve().with_suffix(".worker.lock")
    running = False
    try:
        handle = path.open("r+b")
    except FileNotFoundError:
        handle = None
    if handle is not None:
        probe = WorkerLock(path)
        # Use the already existing file; acquire() would create missing paths.
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            probe.file = handle
            probe.release()
        except OSError:
            running = True
        finally:
            handle.close()
    mode = store.get_state("mode", "observe")
    return {"running": running, "effective_mode": mode if running else "stopped",
            "stored_mode": mode, "source": "os_worker_lock"}


class WorkerLock:
    def __init__(self, path):
        self.path = Path(path)
        self.file = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                if not handle.read(1):
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise RuntimeError("Another worker is using this database; stop it first") from None
        self.file = handle
        return self

    def release(self):
        if self.file is not None:
            if os.name == "nt":
                import msvcrt

                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.file, fcntl.LOCK_UN)
            self.file.close()
            self.file = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *args):
        self.release()

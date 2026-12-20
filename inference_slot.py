"""One application-local inference slot, optionally shared by private profiles.

The shared file contains no user data. Its directory and inode are provisioned
by the operator, not created or replaced by the gateway.
"""
import asyncio
import os
from pathlib import Path
import stat
from contextlib import suppress


def _open_lock(path):
    # O_NONBLOCK avoids waiting on a special file before fstat. O_NOFOLLOW
    # rejects a symlink at the final component. The service owns neither the
    # lock file nor its directory; only the designated group can open it.
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o007:
            raise ValueError('Unsafe shared inference lock file.')
        return fd
    except BaseException:
        os.close(fd)
        raise


class SharedInferenceSlot:
    def __init__(self, path):
        import fcntl  # Opt-in Linux profile installation only.
        if not Path(path).is_absolute():
            raise ValueError('Shared inference lock path must be absolute.')
        self._flock = fcntl
        self._path = path
        self._local = asyncio.Lock()
        self._held = None
        # Fail startup rather than silently racing the other profile.
        os.close(_open_lock(self._path))

    def locked(self):
        # This reflects only this profile's local queue, never the other
        # profile's activity, model, request ID, or timing.
        return self._local.locked()

    async def acquire(self):
        await self._local.acquire()
        fd = None
        try:
            fd = _open_lock(self._path)
            while True:
                try:
                    self._flock.flock(fd, self._flock.LOCK_EX | self._flock.LOCK_NB)
                    break
                except BlockingIOError:
                    # No blocking thread: cancellation immediately closes
                    # the waiting descriptor and releases the local queue.
                    await asyncio.sleep(.1)
            self._held = fd
            return True
        except BaseException:
            if fd is not None:
                with suppress(OSError):
                    os.close(fd)
            self._local.release()
            raise

    def release(self):
        if self._held is None:
            raise RuntimeError('Inference slot is not acquired.')
        fd, self._held = self._held, None
        try:
            self._flock.flock(fd, self._flock.LOCK_UN)
        finally:
            try:
                os.close(fd)
            finally:
                self._local.release()

    async def __aenter__(self):
        await self.acquire()
        return self

    async def __aexit__(self, *exc):
        self.release()


def create_lock():
    path = os.getenv('CREW_AI_INFERENCE_LOCK')
    return asyncio.Lock() if not path else SharedInferenceSlot(path)

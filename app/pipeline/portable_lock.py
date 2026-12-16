"""Exclusive process locks on a dedicated file. The handle owns the lock."""

try:
    import fcntl
except ImportError:
    import errno
    import os
    import time

    class WindowsLock:
        LOCK_EX = 2
        LOCK_NB = 4

        @classmethod
        def flock(cls, stream, flags):
            import msvcrt

            if flags not in (cls.LOCK_EX, cls.LOCK_EX | cls.LOCK_NB):
                raise ValueError("unsupported lock mode")
            fd = stream.fileno()
            position = os.lseek(fd, 0, os.SEEK_CUR)
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                while True:
                    try:
                        # Windows locks can extend beyond EOF, even for empty leases.
                        return msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    except OSError as exc:
                        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                            raise
                        if flags & cls.LOCK_NB:
                            raise BlockingIOError(errno.EAGAIN, "file locked") from exc
                        time.sleep(0.05)
            finally:
                os.lseek(fd, position, os.SEEK_SET)

    fcntl = WindowsLock

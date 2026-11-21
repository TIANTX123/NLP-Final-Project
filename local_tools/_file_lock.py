"""Cross-process locks for trusted C resource operations; no import-time fcntl."""

from contextlib import contextmanager
import os
import stat
import time


@contextmanager
def resource_lock(directory, name, deadline):
    if os.name == "nt":
        from local_tools._windows_files import task_lock
        with task_lock(directory, name, deadline):
            yield
        return
    import fcntl
    parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            fd = os.open(name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
        except FileExistsError:
            fd = os.open(name, flags, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError("资源锁必须是私有普通文件。")
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("等待资源锁超时。")
                time.sleep(min(.05, max(0, deadline - time.monotonic())))
        yield
    finally:
        os.close(fd)

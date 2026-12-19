"""Windows host files: pin parent directories and reject all reparse points.

No directory-handle emulation using resolve()/exists() checks: open Windows
directory handles without FILE_SHARE_DELETE for the entire operation instead.
The configured storage root and its ancestors belong to trusted application code.
"""

from contextlib import contextmanager, ExitStack
from functools import lru_cache
from heapq import nsmallest
import ctypes
import errno
import os
from pathlib import Path
import time
from uuid import uuid4


class _FileInfo(ctypes.Structure):
    _fields_ = [("attributes", ctypes.c_uint32), ("times", ctypes.c_uint32 * 6),
                ("volume", ctypes.c_uint32), ("size_high", ctypes.c_uint32),
                ("size_low", ctypes.c_uint32), ("links", ctypes.c_uint32),
                ("index_high", ctypes.c_uint32), ("index_low", ctypes.c_uint32)]


def _extended(path):
    path = os.path.abspath(path)
    if path.startswith("\\\\?\\"):
        return path
    return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path


@lru_cache(maxsize=1)
def _api():
    if os.name != "nt":
        raise OSError("Windows file backend requires Windows.")
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, dword = ctypes.c_void_p, ctypes.c_uint32
    api.CreateFileW.argtypes = [ctypes.c_wchar_p, dword, dword, handle, dword, dword, handle]
    api.CreateFileW.restype = handle
    api.CloseHandle.argtypes = [handle]
    api.CloseHandle.restype = ctypes.c_int
    api.GetFileInformationByHandle.argtypes = [handle, ctypes.POINTER(_FileInfo)]
    api.GetFileInformationByHandle.restype = ctypes.c_int
    api.GetFileType.argtypes = [handle]
    api.GetFileType.restype = dword
    return api


def _open(path, *, directory=False, write=False, creation=3, shared_write=False):
    from local_tools.sandbox import AccessDenied
    api = _api()
    # OPEN_REPARSE_POINT opens the link itself, so its attributes can be rejected.
    flags = 0x00200000 | 0x02000000  # BACKUP_SEMANTICS also lets us reject directory leaves
    access = 0x80000000 | (0x40000000 if write else 0)  # GENERIC_READ / WRITE
    share = 1 | (2 if directory or shared_write else 0)  # deliberately no SHARE_DELETE
    handle = api.CreateFileW(_extended(path), access, share, None, creation, flags, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = _FileInfo()
        if not api.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if (api.GetFileType(handle) != 1 or info.attributes & 0x400
                or bool(info.attributes & 0x10) != directory
                or (not directory and info.links != 1)):
            raise AccessDenied("仅允许私有普通文件/目录，禁止链接、重解析点或特殊文件。")
        return handle
    except BaseException:
        api.CloseHandle(handle)
        raise


@contextmanager
def directory_handle(path):
    handle = _open(path, directory=True)
    try:
        yield _extended(path)
    finally:
        _api().CloseHandle(handle)


@contextmanager
def regular_fd(path, *, write=False, creation=3, shared_write=False):
    import msvcrt
    handle = _open(path, write=write, creation=creation, shared_write=shared_write)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_BINARY | os.O_NOINHERIT
                                  | (os.O_RDWR if write else os.O_RDONLY))
    except BaseException:
        _api().CloseHandle(handle)
        raise
    try:
        yield fd
    finally:
        os.close(fd)  # CRT owns the Windows handle after open_osfhandle.


class WindowsFiles:
    def __init__(self, root, agent_key, max_file_bytes):
        self.root, self.agent_key = Path(root), agent_key
        self.max_file_bytes = max_file_bytes
        with directory_handle(self.root):
            pass

    @contextmanager
    def parent(self, path, create=False):
        from local_tools.sandbox import path_parts
        parts = path_parts(path)
        with ExitStack() as stack:
            current = stack.enter_context(directory_handle(self.root))
            for part in (self.agent_key, *parts[:-1]):
                current = os.path.join(current, part)
                if create:
                    try:
                        os.mkdir(current)
                    except FileExistsError:
                        pass
                # Keep every ancestor pinned until the leaf operation finishes.
                stack.enter_context(directory_handle(current))
            yield current, parts[-1]

    def read(self, path):
        with self.parent(path) as (parent, name):
            with regular_fd(os.path.join(parent, name)) as fd:
                chunks, remaining = [], self.max_file_bytes + 1
                while remaining:
                    part = os.read(fd, min(65536, remaining))
                    if not part:
                        break
                    chunks.append(part)
                    remaining -= len(part)
                return b"".join(chunks)

    def write(self, path, content, mode):
        with self.parent(path, create=True) as (parent, name):
            destination = os.path.join(parent, name)
            try:
                with regular_fd(destination):
                    pass
                exists = True
            except FileNotFoundError:
                exists = False
            if mode == "create" and exists:
                raise FileExistsError("文件已存在，请使用 update_file。")
            if mode == "update" and not exists:
                raise FileNotFoundError("文件不存在，请先创建。")
            temporary = os.path.join(parent, ".c-write-" + uuid4().hex)
            try:
                with regular_fd(temporary, write=True, creation=1) as fd:  # CREATE_NEW
                    remaining = memoryview(content)
                    while remaining:
                        count = os.write(fd, remaining[:65536])
                        if count <= 0:
                            raise OSError("文件写入没有取得进展。")
                        remaining = remaining[count:]
                    os.fsync(fd)
                if mode == "create":
                    # Windows rename fails if the destination exists (unlike POSIX).
                    os.rename(temporary, destination)
                else:
                    os.replace(temporary, destination)
            finally:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass

    def delete(self, path):
        with self.parent(path) as (parent, name):
            destination = os.path.join(parent, name)
            with regular_fd(destination):
                pass
            os.unlink(destination)

    def list_entries(self, sentinel, after, count, create):
        from local_tools.sandbox import visible_name
        with self.parent(sentinel, create=create) as (directory, _):
            with os.scandir(directory) as scan:
                names = nsmallest(count, (entry.name for entry in scan
                                         if entry.name > after and visible_name(entry.name)))
            return [(name, os.lstat(os.path.join(directory, name))) for name in names]

    def snapshot(self, prefix=""):
        from local_tools.sandbox import AccessDenied, path_parts
        files, size, entries = {}, 0, 0

        def visit(directory, prefix="", depth=0):
            nonlocal size, entries
            if depth > 32:
                raise ValueError("工作目录嵌套过深。")
            for name in sorted(os.listdir(directory)):
                entries += 1
                if entries > 512:
                    raise ValueError("工作空间条目过多。")
                if name in {".git", "__pycache__"} or name.startswith(".c-write-"):
                    continue
                full, relative = os.path.join(directory, name), prefix + name
                info = os.lstat(full)
                if info.st_file_attributes & 0x400:
                    raise AccessDenied("工作空间快照不能包含重解析点。")
                if info.st_file_attributes & 0x10:
                    with directory_handle(full) as child:
                        visit(child, relative + "/", depth + 1)
                else:
                    path_parts(relative)
                    content = self.read(relative)
                    if len(content) > self.max_file_bytes:
                        raise ValueError("文件超过配置的大小限制。")
                    content.decode("utf-8")
                    size += len(content)
                    if len(files) >= 128 or size > 8 * 1024 * 1024:
                        raise ValueError("工作空间快照超过 128 个文件或 8 MiB。")
                    files[relative] = content

        sentinel = prefix + "/snapshot.txt" if prefix else "snapshot.txt"
        with self.parent(sentinel, create=not prefix) as (directory, _):
            visit(directory, prefix + "/" if prefix else "")
        return files


@contextmanager
def task_lock(directory, name, deadline):
    import msvcrt
    with directory_handle(directory) as parent:
        with regular_fd(os.path.join(parent, name), write=True, creation=4,
                        shared_write=True) as fd:  # OPEN_ALWAYS; never truncate the lock
            while True:
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    if time.monotonic() >= deadline:
                        raise TimeoutError("等待任务 Git 锁超时。") from None
                    time.sleep(min(.05, max(0, deadline - time.monotonic())))
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

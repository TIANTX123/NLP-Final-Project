"""Windows文件操作：固定父目录句柄，拒绝重解析点、硬链接和设备路径。"""

from contextlib import contextmanager, ExitStack
import ctypes
from ctypes import wintypes
import os
from pathlib import Path, PurePosixPath
import re
import stat
from uuid import uuid4

from contracts import ArtifactRef
from local_tools.sandbox import FileWorkspace, AccessDenied, MEDIA_TYPES, path_parts


_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_kernel.CreateFileW.restype = wintypes.HANDLE
_kernel.CloseHandle.argtypes = [wintypes.HANDLE]


class _Info(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD), ("created", wintypes.FILETIME),
                ("accessed", wintypes.FILETIME), ("written", wintypes.FILETIME),
                ("volume", wintypes.DWORD), ("high", wintypes.DWORD),
                ("low", wintypes.DWORD), ("links", wintypes.DWORD),
                ("index_high", wintypes.DWORD), ("index_low", wintypes.DWORD)]


_kernel.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Info)]


@contextmanager
def _pin(path, *, directory=False, read=False):
    # 不共享删除权限：句柄存活期间父目录不能被换成junction或符号链接。
    flags = 0x00200000 | (0x02000000 if directory else 0)  # OPEN_REPARSE_POINT/BACKUP_SEMANTICS
    handle = _kernel.CreateFileW(str(path), 0x80000000 if read else 0,
                                 1 | (2 if directory else 0), None, 3, flags, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = _Info()
        if not _kernel.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if info.attributes & 0x400 or bool(info.attributes & 0x10) != directory:
            raise AccessDenied("路径不能经过重解析点、链接或类型不符的文件。")
        if not directory and info.links != 1:
            raise AccessDenied("不允许硬链接。")
        yield handle
    finally:
        _kernel.CloseHandle(handle)


class WindowsFileWorkspace(FileWorkspace):
    """由FileLocalTools调用；不允许Agent脚本访问宿主机目录。"""

    @contextmanager
    def _parent(self, path, create=False):
        parts = path_parts(path)
        for part in parts:
            if (part.endswith((" ", ".")) or re.search(r'[<>"|?*]', part)
                    or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?", part)):
                raise AccessDenied("Windows路径含保留名称或禁止字符。")
        with ExitStack() as stack:
            # 从磁盘根固定全部父目录，覆盖工作空间根目录被替换的情况。
            current = Path(self._directory.anchor)
            stack.enter_context(_pin(current, directory=True))
            components = (*self._directory.parts[1:], self._key, *parts[:-1])
            for component in components:
                current /= component
                if create:
                    try:
                        current.mkdir()
                    except FileExistsError:
                        pass
                stack.enter_context(_pin(current, directory=True))
            yield current, parts[-1]

    def _read_file(self, path):
        import msvcrt
        with self._parent(path) as (parent, name):
            with _pin(parent / name, read=True) as handle:
                # DuplicateHandle避免fd关闭原句柄两次。
                duplicate = wintypes.HANDLE()
                process = _kernel.GetCurrentProcess()
                _kernel.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                    wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
                    wintypes.BOOL, wintypes.DWORD]
                if not _kernel.DuplicateHandle(process, handle, process, ctypes.byref(duplicate), 0, False, 2):
                    raise ctypes.WinError(ctypes.get_last_error())
                fd = msvcrt.open_osfhandle(duplicate.value, os.O_RDONLY | os.O_BINARY)
                with os.fdopen(fd, "rb") as stream:
                    content = stream.read(self._max_file_bytes + 1)
        self._validate_content(content)
        return content

    def _write(self, db, path, content, mode, task_id=None):
        self._validate_content(content)
        with self._parent(path, create=True) as (parent, name):
            destination = parent / name
            try:
                with _pin(destination):
                    pass
                exists = True
            except FileNotFoundError:
                exists = False
            if mode == "create" and exists:
                raise FileExistsError("文件已存在，请使用update_file。")
            if mode == "update" and not exists:
                raise FileNotFoundError("文件不存在，请先创建。")
            ref = ArtifactRef(uuid4().hex, self.agent_id, path, MEDIA_TYPES[PurePosixPath(path).suffix])
            db.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?)",
                       (ref.artifact_id, ref.owner_agent_id, ref.name, ref.media_type, content, task_id))
            temporary = parent / (".c-write-" + uuid4().hex)
            try:
                with temporary.open("xb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                if mode == "create":
                    os.rename(temporary, destination)  # Windows原子操作，不覆盖已有文件。
                else:
                    os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        return ref

    def _delete(self, path):
        with self._parent(path) as (parent, name):
            with _pin(parent / name):
                pass
            (parent / name).unlink()

    def _snapshot(self):
        files = {}
        size = count = 0
        with self._parent("snapshot.txt", create=True) as (root, _):
            def visit(directory, prefix="", depth=0):
                nonlocal size, count
                if depth > 32:
                    raise ValueError("工作目录嵌套过深。")
                for entry in sorted(directory.iterdir()):
                    count += 1
                    if count > 512:
                        raise ValueError("工作空间条目过多。")
                    if entry.name in {".git", "__pycache__"} or entry.name.startswith(".c-write-"):
                        continue
                    info = entry.lstat()
                    if getattr(info, "st_file_attributes", 0) & 0x400:
                        raise AccessDenied("工作空间不能包含重解析点。")
                    relative = prefix + entry.name
                    if stat.S_ISDIR(info.st_mode):
                        with _pin(entry, directory=True):
                            visit(entry, relative + "/", depth + 1)
                    else:
                        content = self._read_file(relative)
                        size += len(content)
                        if len(files) >= 128 or size > 8 * 1024 * 1024:
                            raise ValueError("工作空间快照超过128个文件或8MiB。")
                        files[relative] = content
            visit(root)
        return files

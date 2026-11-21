"""Agent-bound files and explicit isolated execution through a Docker backend."""

from contextlib import contextmanager
from hashlib import sha256
from heapq import nsmallest
import os
from pathlib import PurePosixPath
import stat
from typing import TYPE_CHECKING
from uuid import uuid4

from contracts import ArtifactRef
from local_tools.storage import Storage
from local_tools.workspace import CommandResult
from local_tools.docker_runner import DockerRunner, SandboxUnavailable

if TYPE_CHECKING:
    from local_tools.git_service import GitService


MEDIA_TYPES = {".md": "text/markdown", ".txt": "text/plain", ".py": "text/x-python",
               ".html": "text/html", ".json": "application/json", ".csv": "text/csv"}


class AccessDenied(PermissionError):
    """Policy rejection, distinct from uncertain operating-system IO failures."""


def relative_parts(path: str) -> tuple[str, ...]:
    if not isinstance(path, str) or not path or len(path) > 1024:
        raise ValueError("需要有效的相对文件路径。")
    if any(char in path for char in '\\:<>"|?*') or any(ord(char) < 32 for char in path):
        raise AccessDenied("路径含有禁止的字符。")
    parts = tuple(path.split("/"))
    if any(part in {"", ".", ".."} or len(part.encode("utf-8")) > 240 for part in parts):
        raise AccessDenied("仅允许工作空间内的规范相对路径。")
    reserved = {"con", "prn", "aux", "nul", "conin$", "conout$"}
    reserved.update(prefix + digit for prefix in ("com", "lpt") for digit in "123456789¹²³")
    if any(part.endswith((".", " ")) or part.split(".", 1)[0].rstrip(" ").casefold() in reserved
           for part in parts):
        raise AccessDenied("路径含 Windows 保留名称或不明确的尾随字符。")
    return parts


def path_parts(path: str) -> tuple[str, ...]:
    parts = relative_parts(path)
    if PurePosixPath(path).suffix not in MEDIA_TYPES:
        raise ValueError("支持 .md、.txt、.html 文档、.json/.csv 数据及 .py 脚本。")
    return parts


def visible_name(name: str) -> bool:
    return name not in {".git", "__pycache__"} and not name.startswith(".c-write-")


class FileWorkspace:
    """Only trusted application code receives this capability, never an agent script."""

    def __init__(self, storage: Storage, agent_id: str, max_file_bytes: int,
                 runner: DockerRunner | None = None,
                 git_service: "GitService | None" = None) -> None:
        self._storage = storage
        self.agent_id = agent_id
        self._max_file_bytes = max_file_bytes
        self._runner = runner
        self._git_service = git_service
        self._directory = storage.root / "workspaces"
        self._directory.mkdir(mode=0o700, exist_ok=True)
        if self._directory.is_symlink():
            raise AccessDenied("工作空间根目录不能是符号链接。")
        self._key = sha256(agent_id.encode("utf-8")).hexdigest()
        self._windows = None
        if os.name == "nt":
            from local_tools._windows_files import WindowsFiles
            self._windows = WindowsFiles(self._directory, self._key, max_file_bytes)

    @contextmanager
    def _parent(self, path: str, create: bool = False):
        parts = path_parts(path)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        descriptor = os.open(self._directory, flags)
        try:
            for component in (self._key, *parts[:-1]):
                if create:
                    try:
                        os.mkdir(component, mode=0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                try:
                    child = os.open(component, flags, dir_fd=descriptor)
                except OSError:
                    # Distinguish missing directories from forbidden link/file parents.
                    try:
                        info = os.stat(component, dir_fd=descriptor, follow_symlinks=False)
                    except FileNotFoundError:
                        raise
                    if not stat.S_ISDIR(info.st_mode):
                        raise AccessDenied("路径不能经过符号链接或普通文件。") from None
                    raise
                os.close(descriptor)
                descriptor = child
            yield descriptor, parts[-1]
        finally:
            os.close(descriptor)

    @staticmethod
    def _regular(parent: int, name: str):
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise AccessDenied("仅允许普通文件，不允许符号链接、硬链接或特殊文件。")
        return info

    def _validate_content(self, content: bytes) -> None:
        if not isinstance(content, bytes):
            raise ValueError("content 必须为 bytes。")
        if len(content) > self._max_file_bytes:
            raise ValueError("文件超过配置的大小限制。")
        try:
            content.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("文档和脚本必须使用 UTF-8 编码。") from None

    def _read_file(self, path: str) -> bytes:
        if self._windows is not None:
            content = self._windows.read(path)
            self._validate_content(content)
            return content
        with self._parent(path) as (parent, name):
            self._regular(parent, name)
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise AccessDenied("禁止读取链接或特殊文件。")
                content = stream.read(self._max_file_bytes + 1)
        self._validate_content(content)
        return content

    def _write(self, db, path: str, content: bytes, mode: str,
               task_id: str | None = None) -> ArtifactRef:
        path_parts(path)
        self._validate_content(content)
        if self._windows is not None:
            self._windows.write(path, content, mode)
            ref = ArtifactRef(uuid4().hex, self.agent_id, path,
                              MEDIA_TYPES[PurePosixPath(path).suffix])
            db.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?)",
                       (ref.artifact_id, ref.owner_agent_id, ref.name,
                        ref.media_type, content, task_id))
            return ref
        with self._parent(path, create=True) as (parent, name):
            try:
                self._regular(parent, name)
                exists = True
            except FileNotFoundError:
                exists = False
            if mode == "create" and exists:
                raise FileExistsError("文件已存在，请使用 update_file。")
            if mode == "update" and not exists:
                raise FileNotFoundError("文件不存在，请先创建。")
            ref = ArtifactRef(uuid4().hex, self.agent_id, path,
                              MEDIA_TYPES[PurePosixPath(path).suffix])
            db.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?)",
                       (ref.artifact_id, ref.owner_agent_id, ref.name,
                        ref.media_type, content, task_id))
            temporary = f".c-write-{uuid4().hex}"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                if mode == "create":
                    # link is an atomic create-if-absent; never clobbers an existing file.
                    os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent,
                            follow_symlinks=False)
                else:
                    os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
            finally:
                try:
                    os.unlink(temporary, dir_fd=parent)
                except FileNotFoundError:
                    pass
        return ref

    def _delete(self, path: str) -> None:
        if self._windows is not None:
            self._windows.delete(path)
            return
        with self._parent(path) as (parent, name):
            self._regular(parent, name)
            os.unlink(name, dir_fd=parent)

    def _read_artifact(self, db, artifact_id: str) -> bytes:
        ref, content, _ = self._storage.artifact(db, artifact_id)
        if ref.owner_agent_id != self.agent_id:
            raise AccessDenied("禁止读取其他 Agent 的私有产物。")
        return content

    def read_artifact(self, artifact_id: str) -> bytes:
        with self._storage.transaction() as db:
            return self._read_artifact(db, artifact_id)

    def write_file(self, relative_path: str, content: bytes) -> ArtifactRef:
        # This interface has no task_id. Task binding is checked at trusted publication.
        with self._storage.transaction() as db:
            return self._write(db, relative_path, content, "upsert")

    def _list_files(self, prefix: str, after: str, limit: int) -> tuple[list[dict], str | None]:
        """One directory per page; never load contents or scan all task trees."""
        if prefix:
            relative_parts(prefix)
        if after and len(relative_parts(after)) != 1:
            raise ValueError("after 必须是上页返回的单个条目名称。")
        sentinel = prefix + "/listing.txt" if prefix else "listing.txt"
        if self._windows is not None:
            entries = self._windows.list_entries(sentinel, after, limit + 1, not prefix)
        else:
            with self._parent(sentinel, create=not prefix) as (directory, _):
                with os.scandir(directory) as scan:
                    names = nsmallest(limit + 1, (entry.name for entry in scan
                                                if entry.name > after and visible_name(entry.name)))
                entries = [(name, os.stat(name, dir_fd=directory, follow_symlinks=False))
                           for name in names]
        items = []
        for name, info in entries[:limit]:
            path = prefix + "/" + name if prefix else name
            relative_parts(path)
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise AccessDenied("文件列表不能包含链接或重解析点。")
            if stat.S_ISDIR(info.st_mode):
                items.append({"path": path, "kind": "directory"})
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                path_parts(path)
                items.append({"path": path, "kind": "file", "size_bytes": info.st_size,
                              "media_type": MEDIA_TYPES[PurePosixPath(path).suffix]})
            else:
                raise AccessDenied("文件列表不能包含硬链接或特殊文件。")
        return items, entries[limit - 1][0] if len(entries) > limit else None

    def run_command(self, argv: tuple[str, ...], timeout_seconds: float) -> CommandResult:
        if (not isinstance(argv, tuple) or not 2 <= len(argv) <= 128
                or any(not isinstance(arg, str) or "\x00" in arg or len(arg) > 4096 for arg in argv)):
            raise ValueError("argv 必须是长度受限、无 NUL 字符的参数元组。")
        if argv[0] == "git" and self._git_service is not None:
            return self._git_service.execute(self, argv, timeout_seconds)
        if argv[0] not in {"python", "python3"} or argv[1].startswith("-"):
            raise AccessDenied("当前命令后端只允许 python/python3 加工作空间内的脚本路径。")
        path_parts(argv[1])
        if not argv[1].endswith(".py"):
            raise ValueError("Python 入口必须是 .py 文件。")
        if self._runner is None:
            raise SandboxUnavailable("未配置 DockerRunner，无法运行脚本。")
        with self._storage.transaction():
            files = self._execution_snapshot(argv[1])
        if argv[1] not in files:
            raise FileNotFoundError("脚本不存在。")
        # Generic commands return stdout/stderr only. Host write-back is explicit
        # through run_script's selected output or WorkspaceAccess.write_file().
        return self._runner.run(files, {"mode": "command", "argv": list(argv)},
                                timeout_seconds=timeout_seconds,
                                max_file_bytes=self._max_file_bytes).command

    def _execution_snapshot(self, script: str, required=(), files=None, output=None) -> dict[str, bytes]:
        """Default to the script's task tree, or an explicitly selected file set."""
        parts = path_parts(script)
        prefix = "/".join(parts[:2]) if len(parts) >= 3 and parts[0] == "tasks" else ""
        selected = self._snapshot(prefix) if files is None else {}
        for path in dict.fromkeys((script, *required, *(files or ()))):
            if path not in selected:
                selected[path] = self._read_file(path)
            self._check_snapshot(selected)
        if output is not None and output not in selected:
            try:
                selected[output] = self._read_file(output)
            except FileNotFoundError:
                pass
        self._check_snapshot(selected)
        return selected

    @staticmethod
    def _check_snapshot(files):
        if len(files) > 128 or sum(map(len, files.values())) > 8 * 1024 * 1024:
            raise ValueError("工作空间快照超过 128 个文件或 8 MiB。")

    def _snapshot(self, prefix: str = "") -> dict[str, bytes]:
        """Take a bounded, link-free snapshot; never mount the host workspace."""
        if self._windows is not None:
            return self._windows.snapshot(prefix)
        files = {}
        size = entries = 0
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

        def visit(directory, prefix="", depth=0):
            nonlocal size, entries
            if depth > 32:
                raise ValueError("工作目录嵌套过深。")
            for name in sorted(os.listdir(directory)):
                entries += 1
                if entries > 512:
                    raise ValueError("工作空间条目过多。")
                if not visible_name(name):
                    continue
                relative = prefix + name
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    child = os.open(name, flags, dir_fd=directory)
                    try:
                        visit(child, relative + "/", depth + 1)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    path_parts(relative)
                    content = self._read_file(relative)
                    size += len(content)
                    if len(files) >= 128 or size > 8 * 1024 * 1024:
                        raise ValueError("工作空间快照超过 128 个文件或 8 MiB。")
                    files[relative] = content
                else:
                    raise AccessDenied("工作空间快照不能包含链接或特殊文件。")

        # _parent creates the Agent directory without creating a real sentinel file.
        sentinel = prefix + "/snapshot.txt" if prefix else "snapshot.txt"
        with self._parent(sentinel, create=not prefix) as (directory, _):
            visit(directory, prefix + "/" if prefix else "")
        return files

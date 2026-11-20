"""No-mount, no-network Docker backend for Python execution."""

import base64
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import time
import threading
from uuid import uuid4

from local_tools.workspace import CommandResult


class SandboxUnavailable(OSError):
    """Execution cannot start with the configured backend."""


@dataclass(frozen=True)
class Execution:
    command: CommandResult
    outputs: dict[str, bytes] = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)


def _communicate_bounded(argv, payload, timeout, limit):
    """Bound Docker CLI output too: compromised child output must not exhaust host RAM."""
    if os.name == "nt":
        return _communicate_windows(argv, payload, timeout, limit)
    started = time.monotonic()
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, start_new_session=True)
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    timed_out = overflow = False
    remaining = memoryview(payload)
    try:
        with selectors.DefaultSelector() as selector:
            for stream, event, label in ((process.stdin, selectors.EVENT_WRITE, "stdin"),
                                         (process.stdout, selectors.EVENT_READ, "stdout"),
                                         (process.stderr, selectors.EVENT_READ, "stderr")):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, event, label)
            while selector.get_map():
                if time.monotonic() - started > timeout:
                    timed_out = True
                    break
                for key, _ in selector.select(timeout=0.1):
                    stream, label = key.fileobj, key.data
                    if label == "stdin":
                        try:
                            written = os.write(stream.fileno(), remaining[:65536]) if remaining else 0
                            remaining = remaining[written:]
                        except BrokenPipeError:
                            remaining = memoryview(b"")
                        if not remaining:
                            selector.unregister(stream)
                            stream.close()
                    else:
                        chunk = os.read(stream.fileno(), 65536)
                        if not chunk:
                            selector.unregister(stream)
                            continue
                        space = limit - len(buffers[label])
                        buffers[label].extend(chunk[:space])
                        if len(chunk) > space:
                            overflow = True
                            break
                if overflow:
                    break
            if not timed_out and not overflow:
                try:
                    process.wait(timeout=max(0.01, timeout - (time.monotonic() - started)))
                except subprocess.TimeoutExpired:
                    timed_out = True
    finally:
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait()
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()
    return process.returncode, bytes(buffers["stdout"]), bytes(buffers["stderr"]), timed_out, overflow


def _communicate_windows(argv, payload, timeout, limit):
    """Windows管道不支持POSIX selector；线程有界收集，超时后由调用方清理容器。"""
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    overflow = threading.Event()

    def read(stream, label):
        try:
            while True:
                chunk = stream.read1(65536)
                if not chunk:
                    break
                space = limit - len(buffers[label])
                buffers[label].extend(chunk[:space])
                if len(chunk) > space:
                    overflow.set()
                    break
        except OSError:
            pass

    def write():
        try:
            process.stdin.write(payload)
            process.stdin.flush()
        except (OSError, ValueError):
            pass
        finally:
            process.stdin.close()

    threads = [threading.Thread(target=read, args=(process.stdout, "stdout"), daemon=True),
               threading.Thread(target=read, args=(process.stderr, "stderr"), daemon=True),
               threading.Thread(target=write, daemon=True)]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        while process.poll() is None:
            if overflow.wait(.02):
                break
            if time.monotonic() >= deadline:
                timed_out = True
                break
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        for thread in threads:
            thread.join(timeout=2)
        process.stdout.close()
        process.stderr.close()
    return process.returncode, bytes(buffers["stdout"]), bytes(buffers["stderr"]), timed_out, overflow.is_set()


class DockerRunner:
    def __init__(self, image: str = "python:3.12-slim", *, timeout_seconds: float = 15,
                 max_timeout_seconds: float = 60, docker_executable: str = "docker") -> None:
        if not isinstance(image, str) or not image or image.startswith("-"):
            raise ValueError("需要有效的 Docker 镜像名称。")
        for value in (timeout_seconds, max_timeout_seconds):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError("超时必须为有限正数。")
        if timeout_seconds > max_timeout_seconds:
            raise ValueError("默认超时不能超过最大超时。")
        self.image = image
        self.timeout_seconds = timeout_seconds
        self.max_timeout_seconds = max_timeout_seconds
        self.docker = docker_executable
        self._image_id = None

    def _resolve_image(self):
        if self._image_id is None:
            try:
                result = subprocess.run([self.docker, "image", "inspect", self.image, "--format", "{{.Id}}"],
                                        capture_output=True, text=True, timeout=10)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise SandboxUnavailable(f"Docker 不可用：{error}") from error
            if result.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", result.stdout.strip()):
                raise SandboxUnavailable("Docker 服务或本地镜像不可用；请先启动 Docker 并下载配置的镜像。")
            self._image_id = result.stdout.strip()
        return self._image_id

    def run(self, files: dict[str, bytes], config: dict, *, output_paths=(),
            timeout_seconds=None, max_file_bytes=2 * 1024 * 1024) -> Execution:
        timeout = self.timeout_seconds if timeout_seconds is None else timeout_seconds
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout) or not 0 < timeout <= self.max_timeout_seconds):
            raise ValueError("执行超时必须为配置范围内的有限正数。")
        if len(files) > 128 or sum(map(len, files.values())) > 8 * 1024 * 1024:
            raise ValueError("工作空间快照超过 128 个文件或 8 MiB。")
        image = self._resolve_image()
        name = "nlp-c-" + uuid4().hex
        payload = json.dumps({"files": {path: base64.b64encode(content).decode("ascii")
                                       for path, content in files.items()},
                              "config": config, "outputs": list(output_paths), "timeout": timeout,
                              "log_limit": 65536, "file_limit": max_file_bytes}).encode()
        bootstrap = Path(__file__).with_name("_container_bootstrap.py").read_text()
        argv = [self.docker, "run", "--rm", "--pull=never", "--name", name,
                "--label", "nlp.c.sandbox=true", "--network=none", "--read-only",
                "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
                "--pids-limit=64", "--memory=256m", "--memory-swap=256m", "--cpus=1",
                "--ulimit", "nofile=64:64", "--ulimit", "fsize=8388608:8388608",
                "--user=65534:65534", "--init", "--log-driver=none",
                "--tmpfs", "/workspace:rw,nosuid,nodev,noexec,size=32m,mode=1777",
                "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=24m,mode=1777",
                "--workdir=/workspace", "--entrypoint=python", "-i", image,
                "-I", "-B", "-u", "-c", bootstrap]
        try:
            code, stdout, stderr, timed_out, overflow = _communicate_bounded(
                argv, payload, timeout + 10, max(1024 * 1024, max_file_bytes * 2 + 262144))
        except OSError as error:
            raise SandboxUnavailable(f"无法启动 Docker：{error}") from error
        finally:
            # Killing the CLI alone does not stop the container. Confirm removal;
            # a failed cleanup leaves an uncertain operation for A to reconcile.
            try:
                removed = subprocess.run([self.docker, "rm", "--force", name],
                                         capture_output=True, text=True, timeout=10)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise OSError("无法确认沙箱已停止。") from error
            if removed.returncode and "No such container" not in removed.stderr:
                raise OSError("无法确认沙箱已停止：" + removed.stderr[:500])
        if timed_out:
            return Execution(CommandResult(None, "", "容器执行超时并已清理。", True))
        if overflow:
            return Execution(CommandResult(None, "", "容器协议输出超过限制，已终止。", False))
        if code != 0:
            return Execution(CommandResult(code, "", stderr.decode("utf-8", errors="replace")[:65536], False))
        try:
            response = json.loads(stdout)
            if (type(response["exit_code"]) is not int or type(response["timed_out"]) is not bool
                    or not isinstance(response["stdout"], str) or not isinstance(response["stderr"], str)
                    or not isinstance(response["outputs"], dict) or not isinstance(response["metadata"], dict)):
                raise ValueError("invalid result types")
            if len(response["stdout"]) > 131072 or len(response["stderr"]) > 131072:
                raise ValueError("invalid log sizes")
            outputs = {}
            if set(response["outputs"]) - set(output_paths):
                raise ValueError("unexpected output")
            for path, value in response["outputs"].items():
                content = base64.b64decode(value, validate=True)
                if len(content) > max_file_bytes:
                    raise ValueError("output too large")
                content.decode("utf-8")
                outputs[path] = content
            result = CommandResult(response["exit_code"], response["stdout"], response["stderr"], response["timed_out"])
            return Execution(result, outputs, response["metadata"])
        except (KeyError, TypeError, ValueError) as error:
            return Execution(CommandResult(None, "", f"容器未返回有效执行结果：{error}", False))

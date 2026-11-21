"""Trusted Git workers; only explicitly configured remote operations get a network."""

from hashlib import sha256
import json
import math
from pathlib import Path
import re
import subprocess
from uuid import uuid4

from local_tools.docker_runner import DockerRunner, SandboxUnavailable, _communicate_bounded
from local_tools.workspace import CommandResult
from local_tools.git_remote import GitRemote


class DockerGitRunner:
    def __init__(self, image: str = "nlp-c-git:local", *, max_timeout_seconds: float = 60,
                 docker_executable: str = "docker", remote: GitRemote | None = None) -> None:
        if remote is not None and not isinstance(remote, GitRemote):
            raise ValueError("remote 必须是可信 GitRemote 配置。")
        self._remote = remote
        self._runtime = DockerRunner(image, timeout_seconds=max_timeout_seconds,
                                     max_timeout_seconds=max_timeout_seconds,
                                     docker_executable=docker_executable)
        self.docker = docker_executable
        self.max_timeout_seconds = max_timeout_seconds

    @property
    def remote(self):
        return self._remote

    def validate_timeout(self, timeout):
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout) or not 0 < timeout <= self.max_timeout_seconds):
            raise ValueError("Git 超时必须为配置范围内的有限正数。")

    def _volume(self, volume, token, create):
        if not re.fullmatch(r"nlp-c-git-[0-9a-f]{32}", volume):
            raise ValueError("无效的内部 Git 卷标识。")
        labels = {"nlp.c.git": "true", "nlp.c.git.binding": sha256(token.encode()).hexdigest()}

        def inspect():
            return subprocess.run([self.docker, "volume", "inspect", volume],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)

        found = inspect()
        if found.returncode:
            if not create or "no such volume" not in found.stderr.lower():
                raise OSError("Git 持久卷不可用；不会自动重建已登记的仓库。")
            args = [self.docker, "volume", "create"]
            for key, value in labels.items():
                args.extend(["--label", f"{key}={value}"])
            created = subprocess.run([*args, volume], capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", timeout=10)
            if created.returncode:
                raise OSError("无法创建 Git 私有卷。")
            found = inspect()
        try:
            info, = json.loads(found.stdout)
            if (found.returncode or info["Name"] != volume or info["Driver"] != "local"
                    or info.get("Options") or any((info.get("Labels") or {}).get(k) != v
                                                for k, v in labels.items())):
                raise ValueError("volume identity mismatch")
        except (ValueError, KeyError, TypeError):
            raise OSError("Git 卷身份或配置不符。") from None

    def execute(self, volume: str, token: str, operation: str, payload: dict,
                timeout_seconds: float) -> CommandResult:
        self.validate_timeout(timeout_seconds)
        if operation not in {"init", "create", "verify", "push", "remote"}:
            raise ValueError("Git 后端不支持此操作。")
        remote_operation = operation in {"push", "remote"}
        if remote_operation and self.remote is None:
            raise ValueError("未配置 Git 远端。")
        remote_config = self.remote.worker_config() if remote_operation else None
        try:
            image = self._runtime._resolve_image()
            self._volume(volume, token, operation == "init")
        except subprocess.TimeoutExpired as error:
            raise SandboxUnavailable("Docker Git 准备阶段超时。") from error
        name = "nlp-c-git-run-" + uuid4().hex
        request = json.dumps({"operation": operation, "token": token, "payload": payload,
                              "timeout": timeout_seconds, "remote": remote_config}, ensure_ascii=True).encode()
        if len(request) > 12 * 1024 * 1024:
            raise ValueError("Git 输入超过限制。")
        bootstrap = Path(__file__).with_name("_git_bootstrap.py").read_text(encoding="utf-8")
        if remote_operation:
            bootstrap = Path(__file__).with_name("_git_network.py").read_text(encoding="utf-8") + "\n" + bootstrap
        argv = [self.docker, "run", "--rm", "--pull=never", "--name", name,
                "--label", "nlp.c.git.execution=true",
                "--network=" + (self.remote.network if remote_operation else "none"), "--read-only",
                "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
                "--pids-limit=64", "--memory=256m", "--memory-swap=256m", "--cpus=1",
                "--ulimit", "nofile=64:64", "--ulimit", "fsize=16777216:16777216",
                "--user=65534:65534", "--init", "--log-driver=none",
                "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=32m,mode=1777",
                "--mount", f"type=volume,src={volume},dst=/state",
                "--workdir=/tmp", "--entrypoint=python", "-i", image,
                "-I", "-B", "-u", "-c", bootstrap]
        try:
            code, stdout, stderr, timed_out, overflow = _communicate_bounded(
                argv, request, timeout_seconds + 5, 512 * 1024)
        finally:
            try:
                removed = subprocess.run([self.docker, "rm", "--force", name],
                                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise OSError("无法确认 Git 容器已停止；请核查后恢复。") from error
            if removed.returncode and "No such container" not in removed.stderr:
                raise OSError("无法确认 Git 容器已停止；请核查后恢复。")
        if timed_out or overflow:
            return CommandResult(None, "", "Git 执行中断；需要核查冻结的候选。", timed_out)
        try:
            response = json.loads(stdout)
            if type(response.get("ok")) is not bool:
                raise ValueError("invalid response")
            if code == 0 and response["ok"] and isinstance(response.get("result"), dict):
                return CommandResult(0, json.dumps(response["result"], sort_keys=True,
                                                  separators=(",", ":")), "", False)
            if code == 1 and response["ok"] is False and isinstance(response.get("error"), str):
                if response.get("timed_out") is True:
                    return CommandResult(None, "", response["error"][:2048], True)
                return CommandResult(1, "", response["error"][:2048], False)
        except (ValueError, TypeError, AttributeError):
            pass
        # Raw daemon or child output is not trusted as a definitive execution result.
        return CommandResult(None, "", "Git 容器未返回有效结果；请核查后恢复。", False)

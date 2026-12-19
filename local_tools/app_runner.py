"""Opt-in, local Docker applications with retained private data volumes."""

import base64
import http.client
import json
import os
import re
import time
from uuid import uuid4

from local_tools._process import communicate_bounded
from local_tools.docker_runner import DockerRunner, SandboxUnavailable


class DockerAppRunner:
    def __init__(self, image="nlp-c-app:local", *, docker_executable="docker",
                 startup_timeout_seconds=15, max_apps_per_agent=4):
        if (type(startup_timeout_seconds) not in (int, float)
                or not 1 <= startup_timeout_seconds <= 60):
            raise ValueError("应用启动等待必须在 1–60 秒内。")
        if type(max_apps_per_agent) is not int or not 1 <= max_apps_per_agent <= 16:
            raise ValueError("每个 Agent 的应用数量必须为 1–16。")
        self.runtime = DockerRunner(image, docker_executable=docker_executable)
        self.docker = docker_executable
        self.startup_timeout = startup_timeout_seconds
        self.max_apps = max_apps_per_agent

    def _call(self, args, payload=b"", timeout=15, limit=1024 * 1024, check=True):
        try:
            code, out, err, timed_out, overflow = communicate_bounded(
                [self.docker, *args], payload, timeout, limit)
        except OSError as error:
            raise SandboxUnavailable("无法调用本地 Docker 应用后端。") from error
        if timed_out or overflow:
            raise OSError("Docker 应用操作结果不确定，请用 app_status 核查。")
        if check and code:
            raise OSError("Docker 应用操作未确认完成：" + err.decode("utf-8", errors="replace")[:1000])
        return code, out, err

    def image_id(self):
        # A local URL must refer to this machine, never a remote Docker daemon.
        context = os.environ.get("DOCKER_CONTEXT")
        endpoint = None if context else os.environ.get("DOCKER_HOST")
        if not endpoint:
            args = ["context", "inspect", *([context] if context else [])]
            endpoint = json.loads(self._call(args)[1])[0]["Endpoints"]["docker"]["Host"]
        if not (endpoint.startswith("unix:///") or endpoint.startswith("npipe:////./pipe/")):
            raise ValueError("应用 URL 仅支持本机 Docker socket / Windows named pipe。")
        if self._call(["info", "--format", "{{.OSType}}"])[1].strip() != b"linux":
            raise ValueError("应用后端需要 Linux 容器。")
        return self.runtime._resolve_image()

    @staticmethod
    def names(resource):
        if not re.fullmatch(r"[0-9a-f]{32}", resource):
            raise ValueError("无效的应用资源编号。")
        base = "nlp-c-app-" + resource
        return {"container": base, "data": base + "-data", "bundle": base + "-code",
                "network": base + "-net"}

    @staticmethod
    def labels(resource, role):
        return ["--label", "nlp.c.application=" + resource, "--label", "nlp.c.app.role=" + role]

    def inspect(self, kind, name, resource, role):
        code, out, err = self._call([kind, "inspect", name], check=False)
        if code:
            message = err.decode("utf-8", errors="replace").lower()
            if "no such" in message or f"{kind} {name} not found" in message:
                return None
            raise OSError("无法核查应用资源。")
        info = json.loads(out)[0]
        labels = (info["Config"].get("Labels") if kind == "container" else info.get("Labels")) or {}
        if labels.get("nlp.c.application") != resource or labels.get("nlp.c.app.role") != role:
            raise PermissionError("应用资源归属不符，拒绝操作。")
        if kind == "volume" and (info.get("Driver") != "local" or info.get("Options")):
            raise PermissionError("应用数据卷配置不符。")
        if kind == "network" and info.get("Driver") != "bridge":
            raise PermissionError("应用网络配置不符。")
        return info

    def ensure_volumes(self, row):
        names, resource = self.names(row["resource_id"]), row["resource_id"]
        for role in ("data", "bundle"):
            info = self.inspect("volume", names[role], resource, role)
            if info is None:
                if row["initialized"]:
                    raise ValueError("已登记的应用卷缺失，拒绝创建空数据替代历史记录。")
                self._call(["volume", "create", *self.labels(resource, role), names[role]])
                if self.inspect("volume", names[role], resource, role) is None:
                    raise OSError("未能确认应用卷已创建。")

    @staticmethod
    def limits():
        return ["--pull=never", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
                "--pids-limit=64", "--memory=256m", "--memory-swap=256m", "--cpus=1",
                "--ulimit", "nofile=128:128", "--ulimit", "fsize=16777216:16777216",
                "--user=65534:65534", "--init",
                "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=32m,mode=1777"]

    def helper(self, row, operation, payload, limit=1024 * 1024):
        names = self.names(row["resource_id"])
        name = "nlp-c-app-helper-" + uuid4().hex
        role = "bundle" if operation == "prepare" else "data"
        mount = f"type=volume,src={names[role]},dst=/{role}"
        if role == "data":
            mount += ",readonly"
        args = ["run", "--rm", "--name", name, *self.labels(row["resource_id"], "helper"),
                *self.limits(), "--network=none", "--log-driver=none", "--mount", mount,
                "-i", row["image_id"], operation]
        try:
            code, out, _ = self._call(args, json.dumps(payload, ensure_ascii=True).encode(),
                                     timeout=20, limit=limit, check=False)
        finally:
            removed, _, error = self._call(["rm", "--force", name], check=False)
            if removed and b"No such container" not in error:
                raise OSError("无法确认应用辅助容器已清理。")
        try:
            result = json.loads(out)
        except (ValueError, TypeError):
            raise OSError("应用辅助容器未返回有效结果。") from None
        if code or result.get("ok") is not True:
            raise ValueError(str(result.get("error", "应用辅助操作失败。"))[:2048])
        return result

    def container(self, row):
        names = self.names(row["resource_id"])
        info = self.inspect("container", names["container"], row["resource_id"], "service")
        if info is not None:
            host = info["HostConfig"]
            mounts = {m["Destination"]: m for m in info["Mounts"] if m["Type"] == "volume"}
            ports = host.get("PortBindings") or {}
            if (info["Image"] != row["image_id"] or not host["ReadonlyRootfs"] or host["Privileged"]
                    or host["NetworkMode"] != names["network"]
                    or set(ports) != {"8080/tcp"} or len(ports["8080/tcp"]) != 1
                    or ports["8080/tcp"][0]["HostIp"] != "127.0.0.1"
                    or info["Config"].get("Cmd") != ["serve"]
                    or info["Config"].get("Entrypoint") !=
                    ["python", "-I", "-B", "-u", "/usr/local/lib/nlp_c_app_worker.py"]
                    or "ALL" not in (host.get("CapDrop") or [])
                    or "no-new-privileges:true" not in (host.get("SecurityOpt") or [])
                    or mounts.get("/data", {}).get("Name") != names["data"]
                    or mounts.get("/bundle", {}).get("Name") != names["bundle"]
                    or mounts["/bundle"]["RW"] or any(m["Type"] == "bind" for m in info["Mounts"])):
                raise PermissionError("应用容器配置与登记记录不符。")
        return info

    @staticmethod
    def ready_url(info):
        bindings = info["NetworkSettings"].get("Ports", {}).get("8080/tcp") or []
        if not bindings:
            return None  # Docker can report Running during a restart transition.
        if len(bindings) != 1 or bindings[0]["HostIp"] != "127.0.0.1":
            raise PermissionError("应用必须只绑定本机回环地址。")
        port = int(bindings[0]["HostPort"])
        if not 1 <= port <= 65535:
            raise ValueError("无效应用端口。")
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=.5)
        try:
            connection.request("GET", "/")
            response = connection.getresponse()
            if 200 <= response.status < 300:
                return f"http://127.0.0.1:{port}/"
        except (OSError, http.client.HTTPException):
            pass
        finally:
            connection.close()
        return None

    def status(self, row):
        names = self.names(row["resource_id"])
        data = self.inspect("volume", names["data"], row["resource_id"], "data") is not None
        info = self.container(row)
        result = {"app_id": row["app_id"], "state": "missing", "url": None,
                  "data_retained": data, "source_task_id": row["source_task_id"]}
        if info is not None:
            result.update(state=info["State"]["Status"], exit_code=info["State"]["ExitCode"])
            if info["State"]["Running"] and not info["State"]["Restarting"]:
                result["url"] = self.ready_url(info)
                result["state"] = "running" if result["url"] else "starting"
        return result

    def start(self, row, spec):
        names, resource = self.names(row["resource_id"]), row["resource_id"]
        info = self.container(row)
        if info is not None and info["State"]["Running"]:
            if info["Config"]["Labels"].get("nlp.c.app.fingerprint") != row["fingerprint"]:
                raise ValueError("应用正在运行其他代码版本，请先 stop_app。")
        else:
            if info is not None:
                self._call(["rm", names["container"]])
            if self.inspect("network", names["network"], resource, "network") is None:
                self._call(["network", "create", "--driver=bridge", *self.labels(resource, "network"), names["network"]])
            self.helper(row, "prepare", spec)
            self._call(["run", "-d", "--name", names["container"], *self.labels(resource, "service"),
                        "--label", "nlp.c.app.fingerprint=" + row["fingerprint"], *self.limits(),
                        "--restart=unless-stopped", "--network=" + names["network"],
                        "--publish", "127.0.0.1::8080", "--log-driver=local",
                        "--log-opt", "max-size=1m", "--log-opt", "max-file=2",
                        "--tmpfs", "/workspace:rw,nosuid,nodev,noexec,size=32m,mode=1777",
                        "--mount", f"type=volume,src={names['bundle']},dst=/bundle,readonly",
                        "--mount", f"type=volume,src={names['data']},dst=/data", row["image_id"], "serve"])
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            result = self.status(row)
            if result["state"] == "running":
                return result
            time.sleep(.15)
        self.stop(row)
        _, logs, errors = self._call(["logs", "--tail", "15", names["container"]], limit=32768, check=False)
        raise ValueError("应用未在启动期限内就绪，已停止并保留数据：" + (logs + errors).decode("utf-8", errors="replace")[-2048:])

    def stop(self, row):
        info = self.container(row)
        if info is not None:
            self._call(["stop", "--time", "5", self.names(row["resource_id"])["container"]])
            info = self.container(row)
            if info is not None and (info["State"]["Running"] or info["State"]["Restarting"]):
                raise OSError("无法确认应用已停止。")
        result = self.status(row)
        result.update(state="stopped", url=None)
        return result

    def export(self, row, path, limit):
        info = self.container(row)
        if info is not None and (info["State"]["Running"] or info["State"]["Restarting"]):
            raise ValueError("请先 stop_app，再导出一致的数据快照；导出后可重新 start_app。")
        self.ensure_volumes(row)
        result = self.helper(row, "export", {"path": path, "limit": limit}, limit=limit * 2 + 4096)
        content = base64.b64decode(result["content"], validate=True)
        if len(content) > limit:
            raise ValueError("应用数据导出超过限制。")
        content.decode("utf-8")
        return content

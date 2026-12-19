"""Standalone trusted worker, injected into the isolated Git container only."""

import base64
import fcntl
from hashlib import sha1, sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import stat
import tempfile
import time


REPO = "/state/repo.git"
ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp/empty-home", "LANG": "C.UTF-8",
       "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_SYSTEM": "/dev/null",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
       "GIT_ATTR_NOSYSTEM": "1"}


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def git(*args, data=None, env=None):
    remaining = DEADLINE - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Git worker deadline exceeded")
    result = subprocess.run(["git", "--git-dir=" + REPO,
                             "-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never",
                             "-c", "core.attributesFile=/dev/null", "-c", "gc.auto=0",
                             *args], input=data, capture_output=True,
                            env={**ENV, **(env or {})}, timeout=remaining)
    if result.returncode:
        # No arbitrary stderr (which can include file data) is returned to the host.
        raise ValueError("Git 对象操作失败或仓库已损坏：" + args[0])
    return result.stdout


def initialize(token, create):
    marker = Path("/state/identity.json")
    if not marker.exists():
        if not create or any(p.name != "worker.lock" for p in Path("/state").iterdir()):
            raise ValueError("Git 卷标记缺失；拒绝覆盖。")
        with marker.open("x", encoding="utf-8") as stream:
            stream.write(canonical({"version": 1, "token": token}))
            stream.flush()
            os.fsync(stream.fileno())
    if marker.is_symlink() or json.loads(marker.read_text()) != {"version": 1, "token": token}:
        raise ValueError("Git 卷身份不符。")
    if Path(REPO).is_symlink():
        raise ValueError("Git 仓库路径不能是链接。")
    if create:
        git("init", "--bare", "--template=", "--object-format=sha1",
            "--initial-branch=unpublished", REPO)
    if git("rev-parse", "--is-bare-repository").strip() != b"true":
        raise ValueError("Git 仓库未初始化。")


def decode_candidate(payload):
    spec = payload["spec"]
    fingerprint = sha256(canonical(spec).encode()).hexdigest()
    if fingerprint != payload["fingerprint"]:
        raise ValueError("Git 候选摘要不符。")
    files = {}
    total = 0
    for entry in spec["files"]:
        path = entry["path"]
        parts = path.split("/")
        if (not path or len(path) > 1024 or "\\" in path or ":" in path
                or any(ord(c) < 32 or ord(c) == 127 for c in path)
                or any(p in {"", ".", "..", ".git"} or len(p.encode()) > 240 for p in parts)
                or PurePosixPath(path).suffix not in {".md", ".txt", ".py", ".html", ".json", ".csv"} or path in files):
            raise ValueError("无效的 Git 候选路径。")
        content = base64.b64decode(payload["contents"][path], validate=True)
        content.decode("utf-8")
        total += len(content)
        if len(content) != entry["size"] or sha256(content).hexdigest() != entry["sha256"]:
            raise ValueError("Git 候选内容摘要不符。")
        files[path] = content
    if not 1 <= len(files) <= 120 or total > 8 * 1024 * 1024:
        raise ValueError("Git 候选大小超限。")
    if set(payload["contents"]) != set(files):
        raise ValueError("Git 文件清单不符。")
    return spec, fingerprint, files


def check_object(kind, oid, content):
    digest = sha1(kind.encode() + b" " + str(len(content)).encode() + b"\x00" + content).hexdigest()
    if digest != oid:
        raise ValueError("Git 对象摘要不符。")


def verify(oid, tree, spec, files, identity):
    raw = git("cat-file", "commit", oid)
    expected = (f"tree {tree}\nauthor {identity}\ncommitter {identity}\n\n"
                + spec["message"] + "\n").encode()
    if raw != expected:
        raise ValueError("Git 提交身份、历史或信息不符。")
    check_object("commit", oid, raw)
    check_object("tree", tree, git("cat-file", "tree", tree))
    entries = git("ls-tree", "-r", "-t", "-z", "--full-tree", tree).split(b"\x00")
    observed = {}
    for row in filter(None, entries):
        meta, name = row.split(b"\t", 1)
        mode, kind, blob = meta.split(b" ")
        path = name.decode("utf-8")
        if mode == b"040000" and kind == b"tree":
            if not any(name.startswith(path + "/") for name in files):
                raise ValueError("Git 树包含非预期目录。")
            check_object("tree", blob.decode("ascii"), git("cat-file", "tree", blob.decode("ascii")))
            continue
        if mode != b"100644" or kind != b"blob" or path not in files or path in observed:
            raise ValueError("Git 树包含非预期文件。")
        content = git("cat-file", "blob", blob.decode("ascii"))
        if content != files[path]:
            raise ValueError("Git 对象内容不符。")
        check_object("blob", blob.decode("ascii"), content)
        observed[path] = content
    if set(observed) != set(files):
        raise ValueError("Git 树文件不完整。")


def candidate(payload, create):
    spec, fingerprint, files = decode_candidate(payload)
    identity = f'{spec["author_name"]} <{spec["author_email"]}> {payload["timestamp"]} +0000'
    ref = "refs/candidates/" + fingerprint
    if create:
        # Only this trusted worker touches the volume. The host also holds a task lock.
        # Temporary index and loose objects allow deterministic recovery after interruption.
        size = sum(p.stat().st_size for p in Path(REPO).rglob("*") if p.is_file())
        if size > 384 * 1024 * 1024:
            raise ValueError("Git 私有仓库超过容量限制。")
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            env = {"GIT_INDEX_FILE": directory + "/index"}
            git("read-tree", "--empty", env=env)
            rows = []
            for path, content in files.items():
                oid = git("hash-object", "--no-filters", "-w", "--stdin", data=content).strip()
                rows.append(b"100644 " + oid + b"\t" + path.encode() + b"\x00")
            git("update-index", "-z", "--index-info", data=b"".join(rows), env=env)
            tree = git("write-tree", env=env).decode().strip()
        date = str(payload["timestamp"]) + " +0000"
        commit_env = {"GIT_AUTHOR_NAME": spec["author_name"], "GIT_AUTHOR_EMAIL": spec["author_email"],
                      "GIT_COMMITTER_NAME": spec["author_name"], "GIT_COMMITTER_EMAIL": spec["author_email"],
                      "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
        oid = git("commit-tree", tree, data=(spec["message"] + "\n").encode(),
                  env=commit_env).decode().strip()
        verify(oid, tree, spec, files, identity)
        # A candidate ref is immutable. Recovery may find the exact same object.
        found = subprocess.run(["git", "--git-dir=" + REPO, "show-ref", "--verify", "--hash", ref],
                               capture_output=True, env=ENV, timeout=max(.01, DEADLINE - time.monotonic()))
        if found.returncode == 0:
            if found.stdout.decode().strip() != oid:
                raise ValueError("Git 候选引用冲突。")
        else:
            git("update-ref", ref, oid, "0" * 40)
    else:
        oid = git("rev-parse", "--verify", ref).decode().strip()
        tree = git("rev-parse", "--verify", oid + "^{tree}").decode().strip()
        verify(oid, tree, spec, files, identity)
    if not re.fullmatch("[0-9a-f]{40}", oid) or not re.fullmatch("[0-9a-f]{40}", tree):
        raise ValueError("Git 返回无效的对象编号。")
    return {"version": 1, "commit_id": oid, "tree_id": tree,
            "manifest_sha256": sha256(canonical(spec["files"]).encode()).hexdigest(),
            "files": spec["files"]}


if __name__ == "__main__":
    try:
        request = json.loads(sys.stdin.buffer.read(12 * 1024 * 1024 + 1))
        DEADLINE = time.monotonic() + request["timeout"]
        op = request["operation"]
        if op not in {"init", "create", "verify", "push", "remote"}:
            raise ValueError("未知的 Git 操作。")
        # A host process can die while Docker is still running. This volume lock
        # also serializes recovery against a worker left by that process.
        descriptor = os.open("/state/worker.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "r+b") as lock:
            info = os.fstat(lock.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Git worker 锁不是私有普通文件。")
            while True:
                try:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= DEADLINE:
                        raise TimeoutError("Git worker lock deadline exceeded")
                    time.sleep(.01)
            initialize(request["token"], op == "init")
            if op in {"push", "remote"}:
                result = network_operation(request["remote"], request["payload"], op)
            else:
                result = {"initialized": True} if op == "init" else candidate(request["payload"], op == "create")
        print(canonical({"ok": True, "result": result}))
    except Exception as error:
        message = str(error) if isinstance(error, ValueError) else "Git 执行中断或持久状态不可用。"
        print(canonical({"ok": False, "error": message[:2048],
                         "timed_out": isinstance(error, (TimeoutError, subprocess.TimeoutExpired))}))
        sys.exit(1)

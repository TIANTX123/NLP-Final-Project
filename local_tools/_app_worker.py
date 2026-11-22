"""Trusted Linux container entry point; never executed on the host.

The immutable image owns this driver. Generated code only receives its own
workspace and data volume, never Docker credentials or the C metadata database.
"""

import base64
import ctypes
import errno
import json
import os
from pathlib import Path
import platform
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from urllib.parse import quote


def no_outbound_connections():
    """Stack an inherited filter on Docker's default seccomp policy.

    TCP accept/replies remain available. connect, destination-address sendto,
    sendmsg/sendmmsg, and io_uring cannot create an outbound path. Unknown ABIs
    fail closed. Little-endian 64-bit x86 and ARM are supported.
    """
    architectures = {"x86_64": (0xC000003E, 41, 42, 44, 46, 307),
                     "aarch64": (0xC00000B7, 198, 203, 206, 211, 269)}
    if platform.machine() not in architectures or sys.byteorder != "little":
        raise RuntimeError("Unsupported application isolation architecture")
    arch, socket, connect, sendto, sendmsg, sendmmsg = architectures[platform.machine()]
    class Filter(ctypes.Structure):
        _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte),
                    ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint32)]
    class Program(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ushort), ("filters", ctypes.POINTER(Filter))]
    deny, allow = 0x00050000 | errno.EPERM, 0x7FFF0000
    rules = [(0x20, 0, 0, 4), (0x15, 1, 0, arch), (0x06, 0, 0, 0x80000000),
             (0x20, 0, 0, 0), (0x35, 0, 1, 0x40000000), (0x06, 0, 0, deny)]
    # Only IPv4/IPv6 TCP sockets. This also prevents alternative protocols such
    # as SCTP from initiating connections through setsockopt rather than connect.
    socket_rules = [(0x20, 0, 0, 16), (0x15, 2, 0, 2), (0x15, 1, 0, 10),
                    (0x06, 0, 0, deny), (0x20, 0, 0, 24), (0x54, 0, 0, 15),
                    (0x15, 1, 0, 1), (0x06, 0, 0, deny), (0x20, 0, 0, 32),
                    (0x15, 2, 0, 0), (0x15, 1, 0, 6), (0x06, 0, 0, deny),
                    (0x06, 0, 0, allow)]
    rules.extend([(0x15, 0, len(socket_rules), socket), *socket_rules])
    for number in (connect, sendmsg, sendmmsg, 425, 426, 427):
        rules.extend([(0x15, 0, 1, number), (0x06, 0, 0, deny)])
    # seccomp_data.args[4] is sendto's destination pointer, at byte offset 48.
    rules.extend([(0x15, 0, 6, sendto), (0x20, 0, 0, 48), (0x15, 1, 0, 0),
                  (0x06, 0, 0, deny), (0x20, 0, 0, 52), (0x15, 1, 0, 0),
                  (0x06, 0, 0, deny), (0x06, 0, 0, allow)])
    filters = (Filter * len(rules))(*(Filter(*rule) for rule in rules))
    program = Program(len(rules), filters)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) or libc.prctl(22, 2, ctypes.byref(program), 0, 0):
        raise OSError(ctypes.get_errno(), "Cannot install application network filter")


def parts(path):
    if (not isinstance(path, str) or not path or len(path) > 1024
            or any(c in path for c in "\\:\x00")
            or any(part in ("", ".", "..") for part in path.split("/"))):
        raise ValueError("Invalid relative data path")
    return path.split("/")


def prepare():
    payload = sys.stdin.buffer.read(12 * 1024 * 1024 + 1)
    if len(payload) > 12 * 1024 * 1024:
        raise ValueError("Application snapshot too large")
    spec = json.loads(payload)
    decoded = {name: base64.b64decode(value, validate=True) for name, value in spec["files"].items()}
    if len(decoded) > 128 or sum(map(len, decoded.values())) > 8 * 1024 * 1024:
        raise ValueError("Application snapshot too large")
    for name, content in decoded.items():
        parts(name)
        content.decode("utf-8")
    if not spec["script"].endswith(".py") or spec["script"] not in decoded:
        raise ValueError("Missing Python application entry")
    # Only the trusted helper mounts /bundle writable. The application gets it ro.
    with open("/bundle/payload.new", "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace("/bundle/payload.new", "/bundle/payload.json")
    print('{"ok":true}')


def data_usage_ok():
    total = count = 0
    pending = [(Path("/data"), 0)]
    while pending:
        directory, depth = pending.pop()
        if depth > 32:
            return False
        with os.scandir(directory) as entries:
            for entry in entries:
                count += 1
                if count > 1024:
                    return False
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    pending.append((Path(entry.path), depth + 1))
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    total += info.st_size
                    if total > 64 * 1024 * 1024:
                        return False
                else:
                    return False
    return True


def serve():
    spec = json.loads(Path("/bundle/payload.json").read_text(encoding="utf-8"))
    for name, encoded in spec["files"].items():
        parts(name)
        target = Path("/workspace") / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(encoded, validate=True))
    no_outbound_connections()  # Installed before any generated code or import.
    if not data_usage_ok():
        raise ValueError("Application data exceeds limits or contains links/special files")
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1", "PORT": "8080", "NLP_APP_PORT": "8080",
           "DATA_DIR": "/data", "NLP_APP_DATA_DIR": "/data"}
    process = subprocess.Popen([sys.executable, "-B", "-u", "-s", "./" + spec["script"]],
                               cwd="/workspace", env=env, stdin=subprocess.DEVNULL,
                               start_new_session=True)
    stopping = False
    def stop(signum, frame):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        while process.poll() is None and not stopping:
            if not data_usage_ok():
                print("Application data limit reached", file=sys.stderr, flush=True)
                stopping = True
                break
            time.sleep(.5)
    finally:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        except ProcessLookupError:
            pass
    return process.returncode if not stopping else 0


def export():
    request = json.load(sys.stdin)
    path, limit = request["path"], request["limit"]
    names = parts(path)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open("/data", flags)
    try:
        for name in names[:-1]:
            child = os.open(name, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(names[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Data export requires a regular private file")
            if path.endswith(".sqlite3"):
                # Caller stops the app before SQLite export; no application writer
                # can replace this path or race the WAL/snapshot in this operation.
                uri = "file:" + quote(f"/proc/self/fd/{parent}/{names[-1]}", safe="/") + "?mode=ro"
                db = sqlite3.connect(uri, uri=True, timeout=2)
                try:
                    db.execute("PRAGMA trusted_schema=OFF")
                    db.execute("PRAGMA query_only=ON")
                    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, limit)
                    deadline = time.monotonic() + 5
                    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
                    db.execute("BEGIN")
                    tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                        "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
                    if len(tables) > 32:
                        raise ValueError("Too many data tables")
                    result = {"format": "sqlite-tables-v1", "tables": {}}
                    for (name,) in tables:
                        cursor = db.execute('SELECT * FROM "' + name.replace('"', '""') + '"')
                        rows, size = [], 0
                        for values in cursor:
                            size += len(json.dumps(values, ensure_ascii=True, allow_nan=False,
                                                   default=lambda b: {"base64": base64.b64encode(b).decode()}).encode())
                            if len(rows) >= 10000 or size > limit:
                                raise ValueError("Data export exceeds row/size limit")
                            rows.append(values)
                        result["tables"][name] = {"columns": [c[0] for c in cursor.description],
                                                  "rows": rows}
                        # Bound output and refuse truncation instead of dropping records.
                        content = json.dumps(result, ensure_ascii=True, allow_nan=False,
                                             default=lambda b: {"base64": base64.b64encode(b).decode()}).encode()
                        if len(content) > limit:
                            raise ValueError("Data export exceeds size limit")
                    content = json.dumps(result, ensure_ascii=True, allow_nan=False,
                                         default=lambda b: {"base64": base64.b64encode(b).decode()}).encode()
                finally:
                    db.close()
            else:
                content = stream.read(limit + 1)
            if len(content) > limit:
                raise ValueError("Data export exceeds size limit")
            content.decode("utf-8")
            if path.endswith(".json"):
                json.loads(content)
            print(json.dumps({"ok": True, "content": base64.b64encode(content).decode("ascii")}))
    finally:
        os.close(parent)


if __name__ == "__main__":
    try:
        operation = sys.argv[1]
        if operation == "serve":
            sys.exit(serve())
        elif operation == "prepare":
            prepare()
        elif operation == "export":
            export()
        else:
            raise ValueError("Unknown worker operation")
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)[:2048]}))
        sys.exit(1)

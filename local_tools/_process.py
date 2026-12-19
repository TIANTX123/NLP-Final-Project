"""Bounded pipe I/O on both Windows and POSIX; no selectors on Windows pipes."""

import os
import signal
import subprocess
import threading
import time


def communicate_bounded(argv, payload, timeout, limit):
    started = time.monotonic()
    job = process = None
    threads, errors = [], []
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    overflow = threading.Event()
    timed_out = False

    def read(stream, label):
        try:
            while True:
                data = stream.read(65536)
                if not data:
                    break
                space = limit - len(buffers[label])
                buffers[label].extend(data[:space])
                if len(data) > space:
                    overflow.set()
                    break
        except OSError as error:
            errors.append(error)
        finally:
            stream.close()

    def write(stream):
        try:
            remaining = memoryview(payload)
            while remaining:
                count = stream.write(remaining[:65536])
                if not count:
                    raise OSError("Docker 输入管道未取得进展。")
                remaining = remaining[count:]
        except BrokenPipeError:
            pass
        except OSError as error:
            errors.append(error)
        finally:
            stream.close()

    try:
        options = {"start_new_session": True}
        if os.name == "nt":
            from local_tools._windows_job import WindowsJob
            job = WindowsJob()
            options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, bufsize=0, **options)
        if job is not None:
            job.attach(process)
        threads = [threading.Thread(target=read, args=(process.stdout, "stdout"), daemon=True),
                   threading.Thread(target=read, args=(process.stderr, "stderr"), daemon=True),
                   threading.Thread(target=write, args=(process.stdin,), daemon=True)]
        for thread in threads:
            thread.start()
        while True:
            if overflow.is_set() or errors:
                break
            if process.poll() is not None and not any(t.is_alive() for t in threads):
                break
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                timed_out = True
                break
            overflow.wait(min(.01, remaining))
    finally:
        # Close the job/group even if the CLI exited: descendants can retain pipes.
        # DockerRunner/GitRunner separately remove the container via Docker.
        try:
            if job is not None:
                job.close()
            elif process is not None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
                end = time.monotonic() + 5
                for thread in threads:
                    if thread.ident is not None:
                        thread.join(max(0, end - time.monotonic()))
                if any(t.is_alive() for t in threads):
                    raise OSError("无法确认 Docker 管道线程已结束。")
                for stream in (process.stdin, process.stdout, process.stderr):
                    stream.close()
    if errors:
        raise OSError("Docker 管道读写失败。") from errors[0]
    return process.returncode, bytes(buffers["stdout"]), bytes(buffers["stderr"]), timed_out, overflow.is_set()

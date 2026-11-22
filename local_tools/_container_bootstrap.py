"""Standalone standard-library runner sent to the container, never run on the host."""

import base64
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys


WORKER = r'''
import json, pathlib, runpy, sys, types, unittest
config = json.loads(sys.argv[1])
sys.path.insert(0, "/workspace")
sys.path.insert(0, str(pathlib.Path(config["script"]).parent.resolve()))
if config["mode"] == "clean":
    clean = runpy.run_path(config["script"])["clean"]
    text = pathlib.Path(config["path"]).read_text(encoding="utf-8")
    output = clean(text)
    if not isinstance(output, str):
        raise TypeError("clean(text) must return str")
    destination = pathlib.Path(config["output"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(output, encoding="utf-8")
else:
    if config.get("test_file"):
        module = types.ModuleType("c_user_tests")
        module.__dict__.update(runpy.run_path(config["test_file"]))
        suite = unittest.defaultTestLoader.loadTestsFromModule(module)
    else:
        clean = runpy.run_path(config["script"])["clean"]
        raw = pathlib.Path(config["path"]).read_text(encoding="utf-8")
        class CleaningContract(unittest.TestCase):
            def test_blank_lines(self):
                self.assertEqual(clean(" A \n\nB\n"), "a\nb\n")
            def test_whitespace_and_case(self):
                self.assertEqual(clean(" BeTa \n GAMMA "), "beta\ngamma\n")
            def test_empty_input(self):
                self.assertEqual(clean(""), "\n")
            def test_actual_input(self):
                expected = "\n".join(line.strip().lower() for line in raw.splitlines() if line.strip()) + "\n"
                self.assertEqual(clean(raw), expected)
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(CleaningContract)
    result = unittest.TextTestRunner(stream=sys.stderr, verbosity=2).run(suite)
    passed = result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped) - len(result.expectedFailures) - len(result.unexpectedSuccesses)
    metadata = dict(tests_run=result.testsRun, tests_passed=max(0, passed),
                    tests_failed=len(result.failures), tests_errors=len(result.errors),
                    tests_skipped=len(result.skipped),
                    expected_failures=len(result.expectedFailures),
                    unexpected_successes=len(result.unexpectedSuccesses))
    pathlib.Path("/tmp/c-test-result.json").write_text(json.dumps(metadata), encoding="utf-8")
    sys.exit(0 if result.wasSuccessful() and passed > 0 else 1)
'''


def read_regular(root, name, limit):
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("invalid output path")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        leaf = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(leaf, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("output must be a regular file, not a link")
            value = stream.read(limit + 1)
            if len(value) > limit:
                raise ValueError("output exceeds size limit")
            return value
    finally:
        os.close(fd)


def main():
    payload = json.load(sys.stdin)
    for name, encoded in payload["files"].items():
        if any(part in ("", ".", "..") for part in name.split("/")):
            raise ValueError("invalid input path")
        destination = Path("/workspace") / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(base64.b64decode(encoded, validate=True))
    config = payload["config"]
    if config["mode"] == "command":
        command = [sys.executable, "-B", "-u", "-s", "./" + config["argv"][1], *config["argv"][2:]]
    elif config["mode"] == "cli":
        command = [sys.executable, "-B", "-u", "-s", "./" + config["script"], config["path"], config["output"]]
    else:
        command = [sys.executable, "-I", "-B", "-u", "-c", WORKER, json.dumps(config)]
    timed_out = False
    # Bounded tmpfs + RLIMIT_FSIZE bound log disk use, rather than buffering arbitrary
    # child output in RAM. Only a fixed prefix is returned to the host.
    with open("/tmp/c-stdout", "w+b") as stdout, open("/tmp/c-stderr", "w+b") as stderr:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                   start_new_session=True, cwd="/workspace",
                                   env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp",
                                        "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"})
        try:
            process.wait(timeout=payload["timeout"])
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            # Also stop children that kept running after the main script exited.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        streams = []
        truncated = False
        for stream in (stdout, stderr):
            stream.seek(0)
            raw = stream.read(payload["log_limit"] + 1)
            truncated |= len(raw) > payload["log_limit"]
            text = raw[:payload["log_limit"]].decode("utf-8", errors="replace")
            if len(raw) > payload["log_limit"]:
                text += "\n[output truncated]"
            streams.append(text)
    response = {"exit_code": process.returncode, "stdout": streams[0], "stderr": streams[1],
                "timed_out": timed_out, "truncated": truncated, "outputs": {}, "metadata": {}}
    if not timed_out:
        try:
            if config["mode"] == "test":
                response["metadata"] = json.loads(read_regular("/tmp", "c-test-result.json", 4096))
            if process.returncode == 0:
                for name in payload["outputs"]:
                    value = read_regular("/workspace", name, payload["file_limit"])
                    value.decode("utf-8")
                    response["outputs"][name] = base64.b64encode(value).decode("ascii")
        except (OSError, ValueError, UnicodeError) as error:
            response["exit_code"] = 1
            response["outputs"] = {}
            response["stderr"] += "\nInvalid or missing output/test result: " + str(error)
    print(json.dumps(response, ensure_ascii=True))


if __name__ == "__main__":
    main()

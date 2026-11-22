"""Opt-in real local HTTP, retained data, Docker isolation and restart tests."""

from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from contracts import Subtask, TaskRun, ToolRecord, ToolRequest
from local_tools import DockerAppRunner, FileLocalTools
from app_fixture import BOOKING_APP, DASHBOARD_APP


@unittest.skipUnless(os.environ.get("NLP_C_APP_TESTS") == "1", "opt-in real application integration")
class AppIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = DockerAppRunner(startup_timeout_seconds=4)
        cls.runner.image_id()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "runtime"
        self.local = self.new_local()
        self.records = []
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.cleanup_resources)
        self.ws = self.local.workspace_for("writer")
        self.ws.write_file("tasks/t1/app.py", BOOKING_APP.encode())

    def new_local(self):
        return FileLocalTools(self.root, ("writer", "reader"), app_runner=self.runner)

    def rows(self):
        with self.local._storage.transaction() as db:
            return [dict(r) for r in db.execute("SELECT * FROM applications")]

    def cleanup_resources(self):
        # Only UUID resources from this test's private database are removed.
        for row in self.rows():
            names = self.runner.names(row["resource_id"])
            for kind, role in (("container", "container"), ("network", "network"),
                               ("volume", "bundle"), ("volume", "data")):
                command = ["docker", kind, "rm", *(["--force"] if kind == "container" else []), names[role]]
                result = subprocess.run(command, capture_output=True, timeout=15)
                if (result.returncode and b"no such" not in result.stderr.lower()
                        and f"{kind} {names[role]} not found".encode() not in result.stderr.lower()):
                    raise AssertionError(result.stderr.decode())
        leaked = subprocess.run(["docker", "ps", "-aq", "--filter", "label=nlp.c.app.role=helper"],
                                capture_output=True, check=True, timeout=10)
        self.assertFalse(leaked.stdout.strip(), "application helper leaked")

    def call(self, name, arguments, task="t1", agent="writer"):
        request = ToolRequest(task, "step-" + agent, uuid4().hex, agent, name, arguments)
        result = self.local.execute(request)
        now = datetime.now(timezone.utc)
        self.records.append(ToolRecord(request, result, now, now))
        return result

    def start(self, app_id="rooms", script="tasks/t1/app.py", task="t1"):
        result = self.call("start_app", {"app_id": app_id, "script": script}, task)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(result.data["state"], "running", result)
        self.assertTrue(result.data["url"].startswith("http://127.0.0.1:"))
        return result

    def http(self, url, path="/", body=None):
        target = urlsplit(url)
        connection = http.client.HTTPConnection(target.hostname, target.port, timeout=3)
        try:
            connection.request("POST" if body is not None else "GET", path,
                               json.dumps(body).encode() if body is not None else None,
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            content = response.read(65536)
            self.assertEqual(response.status, 200, content)
            return content
        finally:
            connection.close()

    def test_booking_cancel_restart_export_and_task2_dashboard(self):
        first = self.start()
        url = first.data["url"]
        self.http(url, "/reserve", {"id": "booking-1", "room": "会议室A"})
        self.http(url, "/reserve", {"id": "booking-2", "room": "会议室B"})
        self.http(url, "/cancel", {"id": "booking-1"})
        expected = json.loads(self.http(url))
        self.assertEqual(len(expected["events"]), 3)
        self.assertEqual(expected["bookings"][0][2], "cancelled")
        self.local = self.new_local()
        self.assertEqual(self.call("app_status", {"app_id": "rooms"}, "t2").data["url"], url)
        self.assertEqual(self.call("stop_app", {"app_id": "rooms"}).status, "succeeded")
        # Explicitly recreate the container, retaining its named data volume.
        row = self.rows()[0]
        subprocess.run(["docker", "rm", self.runner.names(row["resource_id"])["container"]],
                       check=True, capture_output=True, timeout=10)
        second = self.start(task="t2")
        self.assertEqual(json.loads(self.http(second.data["url"])), expected)
        self.call("stop_app", {"app_id": "rooms"}, "t2")
        exported = self.call("export_app_data", {"app_id": "rooms", "path": "bookings.sqlite3",
                                                "output": "tasks/t2/bookings.json"}, "t2")
        self.assertEqual(exported.status, "succeeded", exported)
        ref = exported.artifacts[0]
        snapshot = json.loads(self.ws.read_artifact(ref.artifact_id))
        self.assertEqual(ref.media_type, "application/json")
        self.assertEqual(len(snapshot["tables"]["events"]["rows"]), 3)
        now = datetime.now(timezone.utc)
        step = Subtask("step-writer", "t2", None, "user", "writer", "dashboard", (), "completed")
        run = TaskRun("t2", "dashboard", "completed", now, now, now, 0., (), (step,),
                      tuple(r for r in self.records if r.request.task_id == "t2"),
                      (ref,), "done", None, (), (), ())
        self.local.publish_run(run)
        self.assertEqual(json.loads(self.local.read_evidence("t2", ref.artifact_id)), snapshot)
        shared = self.call("share_artifact", {"artifact_id": ref.artifact_id, "receiver": "reader"}, "t2")
        self.assertEqual(shared.status, "succeeded", shared)
        self.ws.write_file("tasks/t2/dashboard.py", DASHBOARD_APP.encode())
        dashboard = self.start("dashboard", "tasks/t2/dashboard.py", "t2")
        page = self.http(dashboard.data["url"]).decode()
        self.assertIn("预约数:2", page)
        self.assertIn("记录数:3", page)
        self.assertIn("取消数:1", page)

    def test_isolation_network_filter_and_duplicate_start(self):
        result = self.start()
        request = self.records[-1].request
        self.assertEqual(self.local.execute(request), result)
        duplicate = self.start()
        self.assertEqual(duplicate.data["url"], result.data["url"])
        self.assertEqual(len(self.rows()), 1)
        row = self.rows()[0]
        info = self.runner.container(row)
        self.assertTrue(info["HostConfig"]["ReadonlyRootfs"])
        self.assertEqual(info["Config"]["User"], "65534:65534")
        self.assertTrue(all(m["Type"] != "bind" for m in info["Mounts"]))
        checks = json.loads(self.http(result.data["url"], "/probe"))
        self.assertEqual(checks, {"tcp": 1, "udp": 1, "sendmsg": 1, "child_blocked": True})
        for name, args in (("app_status", {"app_id": "rooms"}), ("stop_app", {"app_id": "rooms"}),
                           ("export_app_data", {"app_id": "rooms", "path": "bookings.sqlite3", "output": "x.json"})):
            self.assertEqual(self.call(name, args, agent="reader").status, "denied")

    def test_startup_failure_is_stopped_and_data_retained(self):
        self.ws.write_file("tasks/t1/app.py", b"raise RuntimeError('invalid app')\n")
        result = self.call("start_app", {"app_id": "broken", "script": "tasks/t1/app.py"})
        self.assertEqual(result.status, "failed", result)
        status = self.call("app_status", {"app_id": "broken"})
        self.assertNotIn(status.data["state"], {"running", "starting"})
        self.assertIsNone(status.data["url"])
        self.assertTrue(status.data["data_retained"])

    def test_running_code_change_and_live_export_require_explicit_stop(self):
        result = self.start()
        self.http(result.data["url"], "/reserve", {"id": "keep", "room": "A"})
        self.ws.write_file("tasks/t1/app.py", (BOOKING_APP + "\n# changed").encode())
        changed = self.call("start_app", {"app_id": "rooms", "script": "tasks/t1/app.py"})
        self.assertEqual(changed.status, "failed", changed)
        export = self.call("export_app_data", {"app_id": "rooms", "path": "bookings.sqlite3", "output": "x.json"})
        self.assertEqual(export.status, "failed", export)
        self.assertEqual(self.call("app_status", {"app_id": "rooms"}).data["url"], result.data["url"])
        self.call("stop_app", {"app_id": "rooms"})
        updated = self.start()
        self.assertEqual(json.loads(self.http(updated.data["url"]))["bookings"], [["keep", "A", "reserved"]])

    def mutate_data_fixture(self, row, code):
        name = self.runner.names(row["resource_id"])["data"]
        subprocess.run(["docker", "run", "--rm", "--network=none", "--read-only", "--cap-drop=ALL",
                        "--security-opt=no-new-privileges:true", "--user=65534:65534",
                        "--mount", f"type=volume,src={name},dst=/data", "--entrypoint=python",
                        row["image_id"], "-I", "-B", "-c", code], check=True, capture_output=True, timeout=10)

    def test_json_csv_exports_limits_and_link_rejection(self):
        self.start()
        self.call("stop_app", {"app_id": "rooms"})
        row = self.rows()[0]
        self.mutate_data_fixture(row, "from pathlib import Path\nimport os\n"
                                 "Path('/data/state.json').write_text('{\"cancelled\":1}')\n"
                                 "Path('/data/events.csv').write_text('id,status\\n1,cancelled\\n')\n"
                                 "Path('/data/escape.json').symlink_to('/etc/passwd')\n"
                                 "os.link('/data/state.json','/data/hard.json')\n")
        csv = self.call("export_app_data", {"app_id": "rooms", "path": "events.csv", "output": "events.csv"})
        self.assertEqual(csv.status, "succeeded", csv)
        self.assertEqual(self.ws.read_artifact(csv.artifacts[0].artifact_id), b"id,status\n1,cancelled\n")
        for path in ("escape.json", "hard.json", "../secret.json"):
            result = self.call("export_app_data", {"app_id": "rooms", "path": path, "output": "denied.json"})
            self.assertIn(result.status, {"failed", "denied"}, result)
            self.assertFalse(result.artifacts)
        self.mutate_data_fixture(row, "from pathlib import Path\nPath('/data/hard.json').unlink()\n")
        data = self.call("export_app_data", {"app_id": "rooms", "path": "state.json", "output": "state.json"})
        self.assertEqual(data.status, "succeeded", data)
        self.assertEqual(json.loads(self.ws.read_artifact(data.artifacts[0].artifact_id)), {"cancelled": 1})
        self.local = FileLocalTools(self.root, ("writer",), max_file_bytes=4, app_runner=self.runner)
        limited = self.call("export_app_data", {"app_id": "rooms", "path": "state.json", "output": "small.json"})
        self.assertEqual(limited.status, "failed", limited)

    def test_missing_retained_volume_never_becomes_empty_history(self):
        self.start()
        self.call("stop_app", {"app_id": "rooms"})
        row = self.rows()[0]
        names = self.runner.names(row["resource_id"])
        subprocess.run(["docker", "rm", names["container"]], check=True, capture_output=True, timeout=10)
        subprocess.run(["docker", "volume", "rm", names["data"]], check=True, capture_output=True, timeout=10)
        result = self.call("start_app", {"app_id": "rooms", "script": "tasks/t1/app.py"})
        self.assertEqual(result.status, "failed", result)
        self.assertIn("卷缺失", result.error)
        status = self.call("app_status", {"app_id": "rooms"})
        self.assertFalse(status.data["data_retained"])
        self.assertEqual(status.data["state"], "missing")


if __name__ == "__main__":
    unittest.main()

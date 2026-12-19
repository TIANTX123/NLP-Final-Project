"""Application authorization, crash journal, schema migration and concurrency."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from contracts import ToolRequest
from local_tools import DockerAppRunner, FileLocalTools, create_services


class AppServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "runtime"
        self.runner = Mock(spec=DockerAppRunner)
        self.runner.max_apps = 1
        self.runner.image_id.return_value = "sha256:" + "1" * 64
        self.runner.container.return_value = None
        self.runner.start.return_value = {"app_id": "rooms", "state": "running", "url": "http://127.0.0.1:12345/"}
        self.runner.status.return_value = {"app_id": "rooms", "state": "stopped", "url": None}
        self.runner.stop.return_value = self.runner.status.return_value
        self.local = FileLocalTools(self.root, ("writer", "reader"), app_runner=self.runner)
        self.ws = self.local.workspace_for("writer")
        self.ws.write_file("tasks/t1/app.py", b"print('app')")

    def request(self, name="start_app", arguments=None, agent="writer", task="t1"):
        return ToolRequest(task, "step-" + agent, uuid4().hex, agent, name,
                           arguments if arguments is not None else {"app_id": "rooms", "script": "tasks/t1/app.py"})

    def test_opt_in_tools_and_public_assembly(self):
        disabled = create_services(Path(self.tmp.name) / "disabled", ("writer",))
        enabled = create_services(Path(self.tmp.name) / "enabled", ("writer",), app_runner=self.runner)
        self.assertNotIn("start_app", {s.name for s in disabled.local_tools.list_tools()})
        self.assertIn("start_app", {s.name for s in enabled.local_tools.list_tools()})
        self.assertNotIn("run_script", {s.name for s in enabled.local_tools.list_tools()})
        self.assertEqual(disabled.local_tools.execute(self.request()).status, "failed")

    def test_task_snapshot_is_frozen_and_initialized_before_start(self):
        self.ws.write_file("tasks/old/private.txt", b"history")
        result = self.local.execute(self.request())
        self.assertEqual(result.status, "succeeded", result)
        row, spec = self.runner.start.call_args.args
        self.assertEqual(set(spec["files"]), {"tasks/t1/app.py"})
        self.assertEqual(row["initialized"], 1)
        with self.local._storage.transaction() as db:
            saved = dict(db.execute("SELECT * FROM applications").fetchone())
        self.assertEqual(json.loads(saved["spec_json"]), spec)
        self.assertEqual(saved["source_task_id"], "t1")

    def test_unknown_start_retains_intent_and_is_not_blindly_replayed(self):
        self.runner.start.side_effect = OSError("lost Docker reply")
        request = self.request()
        result = self.local.execute(request)
        self.assertEqual(result.status, "unknown", result)
        self.assertIn("app_status", result.error)
        self.assertEqual(self.local.execute(request).status, "unknown")
        self.runner.start.assert_called_once()
        status = self.local.execute(self.request("app_status", {"app_id": "rooms"}))
        self.assertEqual(status.status, "succeeded", status)

    def test_successful_start_action_is_idempotent(self):
        request = self.request()
        result = self.local.execute(request)
        self.assertEqual(self.local.execute(request), result)
        self.runner.start.assert_called_once()
        self.assertEqual(self.local.execute(replace(request, arguments={"app_id": "other", "script": "tasks/t1/app.py"})).status, "denied")

    def test_missing_or_other_agent_apps_are_denied(self):
        self.local.execute(self.request())
        for name, arguments in (("stop_app", {"app_id": "rooms"}), ("app_status", {"app_id": "rooms"}),
                                ("export_app_data", {"app_id": "rooms", "path": "x.json", "output": "x.json"})):
            self.assertEqual(self.local.execute(self.request(name, arguments, "reader")).status, "denied")
        self.runner.stop.assert_not_called()
        self.runner.export.assert_not_called()

    def test_invalid_entry_ids_and_unexpected_fields_never_start(self):
        for arguments in ({"app_id": "../bad", "script": "tasks/t1/app.py"},
                          {"app_id": "rooms", "script": "tasks/t1/app.py", "port": 80},
                          {"app_id": "rooms", "script": "tasks/t1/app.py", "volume": "other"},
                          {"app_id": "rooms", "script": "tasks/t1/app.py", "files": ["../bad.txt"]},
                          {"app_id": "rooms", "script": "x.html"}):
            self.assertIn(self.local.execute(self.request(arguments=arguments)).status, {"failed", "denied"})
        self.runner.start.assert_not_called()

    def test_quota_is_enforced_across_concurrent_service_instances(self):
        other = FileLocalTools(self.root, ("writer",), app_runner=self.runner)
        requests = [self.request(arguments={"app_id": app, "script": "tasks/t1/app.py"}) for app in ("one", "two")]
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(local.execute, req) for local, req in zip((self.local, other), requests)]
            results = [f.result(timeout=5) for f in futures]
        self.assertEqual(sorted(r.status for r in results), ["failed", "succeeded"])
        self.runner.start.assert_called_once()

    def test_export_binds_new_task_and_does_not_overwrite(self):
        self.local.execute(self.request())
        self.runner.export.return_value = b'{"bookings":[{"status":"cancelled"}]}'
        args = {"app_id": "rooms", "path": "state.json", "output": "tasks/t2/state.json"}
        result = self.local.execute(self.request("export_app_data", args, task="t2"))
        self.assertEqual(result.status, "succeeded", result)
        ref = result.artifacts[0]
        self.assertEqual(ref.media_type, "application/json")
        with self.local._storage.transaction() as db:
            self.assertEqual(self.local._storage.artifact(db, ref.artifact_id)[2], "t2")
        repeated = self.local.execute(self.request("export_app_data", args, task="t2"))
        self.assertEqual(repeated.status, "failed")
        self.runner.export.assert_called_once()

    def test_export_validates_paths_extensions_and_concurrent_create(self):
        self.local.execute(self.request())
        for path, output in (("../secret.json", "x.json"), ("bookings.sqlite3", "x.txt"),
                             ("secret.py", "x.py"), ("state.csv", "../x.csv")):
            result = self.local.execute(self.request("export_app_data", {"app_id": "rooms", "path": path, "output": output}))
            self.assertIn(result.status, {"failed", "denied"}, result)
        self.runner.export.assert_not_called()
        def export(*unused):
            self.ws.write_file("x.json", b'{"newer":true}')
            return b"{}"
        self.runner.export.side_effect = export
        result = self.local.execute(self.request("export_app_data", {"app_id": "rooms", "path": "x.json", "output": "x.json"}))
        self.assertEqual(result.status, "failed", result)
        self.assertEqual(self.ws._read_file("x.json"), b'{"newer":true}')

    def test_schema_four_upgrade_preserves_artifacts(self):
        ref = self.ws.write_file("state.csv", b"id,status\n1,cancelled\n")
        with self.local._storage.transaction() as db:
            db.execute("DROP TABLE applications")
            db.execute("PRAGMA user_version=4")
        restarted = FileLocalTools(self.root, ("writer",), app_runner=self.runner)
        self.assertEqual(restarted.workspace_for("writer").read_artifact(ref.artifact_id), b"id,status\n1,cancelled\n")
        with restarted._storage.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM applications").fetchone()[0], 0)


class AppRunnerContractTests(unittest.TestCase):
    def test_invalid_configuration_is_rejected(self):
        for timeout in (0, True, float("nan"), float("inf"), 61):
            with self.assertRaises(ValueError):
                DockerAppRunner(startup_timeout_seconds=timeout)
        for limit in (0, True, 17):
            with self.assertRaises(ValueError):
                DockerAppRunner(max_apps_per_agent=limit)

    def test_remote_docker_endpoint_is_rejected_before_launch(self):
        runner = DockerAppRunner()
        with patch.dict("os.environ", {"DOCKER_HOST": "tcp://remote:2375", "DOCKER_CONTEXT": ""}), \
             patch.object(runner, "_call") as call:
            with self.assertRaises(ValueError):
                runner.image_id()
            call.assert_not_called()

    def test_resource_owner_and_volume_driver_are_verified(self):
        runner = DockerAppRunner()
        resource = "a" * 32
        good = {"Labels": {"nlp.c.application": resource, "nlp.c.app.role": "data"},
                "Driver": "local", "Options": None}
        with patch.object(runner, "_call", return_value=(0, json.dumps([good]).encode(), b"")):
            self.assertEqual(runner.inspect("volume", "data", resource, "data"), good)
            with self.assertRaises(PermissionError):
                runner.inspect("volume", "data", "b" * 32, "data")
        good["Options"] = {"device": "/host"}
        with patch.object(runner, "_call", return_value=(0, json.dumps([good]).encode(), b"")):
            with self.assertRaises(PermissionError):
                runner.inspect("volume", "data", resource, "data")

    def test_missing_resource_differs_from_daemon_failure(self):
        runner = DockerAppRunner()
        with patch.object(runner, "_call", return_value=(1, b"", b"network test-net not found")):
            self.assertIsNone(runner.inspect("network", "test-net", "a" * 32, "network"))
        with patch.object(runner, "_call", return_value=(1, b"", b"daemon unavailable")):
            with self.assertRaises(OSError):
                runner.inspect("network", "test-net", "a" * 32, "network")

    def test_restart_without_port_is_pending_but_wildcard_binding_is_denied(self):
        self.assertIsNone(DockerAppRunner.ready_url({"NetworkSettings": {"Ports": {}}}))
        with self.assertRaises(PermissionError):
            DockerAppRunner.ready_url({"NetworkSettings": {"Ports": {"8080/tcp": [
                {"HostIp": "0.0.0.0", "HostPort": "12345"}]}}})


if __name__ == "__main__":
    unittest.main()

"""聊天附件、角色提取校验和保留团队上下文的检查。"""

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agents.roles import RoleConfig, ScenarioPack
from contracts import Finish
from tests import test_runtime as runtime_tests
from workflow.bootstrap import Runtime, update_team
from workflow.intake import message_text, interpret_message


class Upload(BytesIO):
    def __init__(self, name, content):
        super().__init__(content)
        self.name = name


class IntakeTests(unittest.TestCase):
    def test_paste_and_file_only_and_multiple_files(self):
        self.assertEqual(message_text("完整角色文字"), ("完整角色文字", []))
        text, names = message_text(SimpleNamespace(text="", files=[Upload("roles.md", "# 角色\n完整职责".encode())]))
        self.assertIn("完整职责", text)
        self.assertEqual(names, ["roles.md"])
        text, names = message_text(SimpleNamespace(text="继续完成任务", files=[
            Upload("roles.txt", "角色说明".encode("utf-16")), Upload("task.md", b"# Next task")]))
        self.assertIn("继续完成任务", text)
        self.assertIn("角色说明", text)
        self.assertIn("# Next task", text)
        self.assertEqual(len(names), 2)

    def test_invalid_uploads_are_rejected(self):
        for file in (Upload("bad.pdf", b"x"), Upload("large.txt", b"x" * (1024 * 1024 + 1)),
                     Upload("binary.txt", b"a\0b")):
            with self.assertRaises(ValueError):
                message_text(SimpleNamespace(text="", files=[file]))

    def test_model_configuration_and_bad_output(self):
        raw = '{"intent":"configure","task":"","reply":"", "team":{"coordinator_id":"lead", "roles":[' \
              '{"agent_id":"lead","role":"协调","prompt":"负责协调"},' \
              '{"agent_id":"dev","role":"开发","prompt":"负责开发"}]}}'
        with patch("workflow.intake.DeepSeekClient.from_env") as client:
            client.return_value.chat.return_value = raw
            intent, pack, task, _ = interpret_message("负责协调；负责开发")
            self.assertEqual(intent, "configure")
            self.assertEqual(pack.roles[1].prompt, "负责开发")
            self.assertFalse(task)
            client.return_value.chat.return_value = '{"intent":"invalid"}'
            with self.assertRaises(ValueError):
                interpret_message("input")

    def test_team_changes_preserve_conversation_artifacts_and_old_memory_access(self):
        case = runtime_tests.RuntimeTests();case.setUp()
        try:
            workflow, group = case.workflow(lambda context: Finish("completed", "已有任务完成"))
            pack = ScenarioPack.from_roles(tuple(RoleConfig(name, name, "旧职责")
                for name in ("lead", "writer", "reviewer")), coordinator_id="lead")
            from evaluation.service import RealEvaluator
            runtime = Runtime(Path(case.temp.name), pack, workflow.agents, case.services,
                              workflow, RealEvaluator(), group, {})
            runtime.agents.load_pack = lambda value: None
            runtime.agents.list_agents = lambda: new_pack.specs()
            ref = case.services.local_tools.workspace_for("writer").write_file("previous.md", b"original")
            workflow.send_message(group, "user", "历史消息")
            update = workflow.start_task(group, "user", "已有任务", "lead")
            new_pack = ScenarioPack.from_roles((RoleConfig("lead", "协调", "新职责"),
                RoleConfig("writer", "写作", "继续写作"), RoleConfig("analyst", "分析", "新增分析")), coordinator_id="lead")
            with self.assertRaises(ValueError):
                update_team(runtime, new_pack)
            case.finish(workflow, update)
            update_team(runtime, new_pack)
            self.assertEqual(runtime.group_id, group)
            self.assertIn(update.task_id, workflow.runs)
            self.assertIn("历史消息", [m.text for m in workflow.read_messages(group, "user")])
            self.assertEqual(runtime.services.local_tools.workspace_for("writer").read_artifact(ref.artifact_id), b"original")
            self.assertIn("analyst", workflow.directory)
            self.assertNotIn("reviewer", workflow.directory)
            self.assertEqual(runtime.services.memory.recall("reviewer", "旧职责"), ())
        finally:
            case.doCleanups()


if __name__ == "__main__":
    unittest.main()

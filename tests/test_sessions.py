"""会话保存、并发保护、中断恢复和分享策略回归。"""
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import patch

from agents.roles import RoleConfig, ScenarioPack
from contracts import CallTool, Finish, HumanReply, ToolRequest
from tests import test_runtime
from workflow.bootstrap import Runtime
from evaluation.service import RealEvaluator
from workflow.sessions import save_session, load_session
from workflow.sharing import sharing_permission


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.case = test_runtime.RuntimeTests(); self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.workflow, group = self.case.workflow(lambda c: Finish("completed", "完成"))
        self.pack = ScenarioPack.from_roles(tuple(RoleConfig(name, name, "负责协作")
            for name in ("lead", "writer", "reviewer")), coordinator_id="lead")
        self.runtime = Runtime(Path(self.case.temp.name), self.pack, self.workflow.agents,
            self.case.services, self.workflow, RealEvaluator(), group, {})
        import json
        (self.runtime.root / "team.json").write_text(json.dumps({"coordinator_id":"lead",
            "roles":[dict(agent_id=r.agent_id,role=r.role,prompt=r.prompt) for r in self.pack.roles]}))

    def load(self):
        with patch("workflow.bootstrap.DeepSeekClient.from_env"), patch("workflow.bootstrap.docker_status", return_value=(False,"offline")):
            return load_session(self.runtime.root)

    def test_completed_conversation_and_private_messages_roundtrip(self):
        chat = self.workflow.direct_conversation("user", "writer")
        self.workflow.send_message(chat.conversation_id, "user", "私聊内容")
        u = self.workflow.start_task(self.runtime.group_id,"user","任务","lead")
        self.case.finish(self.workflow,u)
        save_session(self.runtime,{"delivery":u.task_id})
        restored = self.load()
        self.assertEqual(restored.workflow.get_run(u.task_id).status,"completed")
        self.assertEqual(restored.deliveries["delivery"],u.task_id)
        self.assertEqual(restored.workflow.read_messages(chat.conversation_id,"user")[0].text,"私聊内容")
        self.assertIn("writer",restored.workflow.private_sources)
        next_task = restored.workflow.start_task(restored.group_id,"user","下一任务","lead")
        self.assertEqual(len(restored.workflow.runs),2)
        self.assertTrue(restored.workflow.internal_message_ids)

    def test_stale_page_cannot_overwrite_newer_snapshot(self):
        save_session(self.runtime)
        restored = self.load()
        save_session(self.runtime)
        with self.assertRaises(RuntimeError):
            save_session(restored)

    def test_approval_not_automatically_replayed(self):
        self.workflow.agents.callback=lambda c:CallTool("create_file",{"path":"x.txt","text":"x"},"确认写入")
        u=self.case.finish(self.workflow,self.workflow.start_task(self.runtime.group_id,"user","任务","lead"))
        q,=u.pending_requests
        self.workflow.submit_reply(HumanReply(u.task_id,q.request_id,q.conversation_id,"user","approve"))
        save_session(self.runtime)
        restored=self.load();run=restored.workflow.runs[u.task_id]
        self.assertFalse(run.approved)
        self.assertEqual(run.status,"waiting_for_user")
        self.assertTrue(run.waiting)
        with self.assertRaises(FileNotFoundError):
            restored.workflow.local.workspace_for("lead")._read_file("x.txt")

    def test_unknown_effect_is_held_for_confirmation(self):
        u=self.workflow.start_task(self.runtime.group_id,"user","任务","lead")
        root=self.workflow.runs[u.task_id].root_id
        self.workflow.pending_effect=ToolRequest(u.task_id,root,"inflight","lead","create_file",{"path":"x.txt","text":"x"})
        save_session(self.runtime)
        restored=self.load();run=restored.workflow.get_run(u.task_id)
        self.assertEqual(run.tool_records[-1].result.status,"unknown")
        self.assertEqual(run.status,"waiting_for_user")
        self.assertIsNone(restored.workflow.pending_effect)

    def test_team_share_ignores_model_approval_prompt_but_private_share_waits(self):
        local=self.case.services.local_tools
        ref=local.workspace_for("lead").write_file("team.txt",b"team")
        self.workflow.artifact_scopes[ref.artifact_id]="team"
        actions=iter([CallTool("share_artifact",{"artifact_id":ref.artifact_id,"receiver":"writer"},"请批准普通转发"),Finish("completed","完成")])
        self.workflow.agents.callback=lambda c:next(actions)
        u=self.case.finish(self.workflow,self.workflow.start_task(self.runtime.group_id,"user","交接","lead"))
        self.assertEqual(u.status,"completed")
        self.assertEqual(self.workflow.get_run(u.task_id).tool_records[0].result.status,"succeeded")
        self.workflow.artifact_scopes[ref.artifact_id]="restricted"
        self.workflow.agents.callback=lambda c:CallTool("share_artifact",{"artifact_id":ref.artifact_id,"receiver":"writer"})
        u=self.case.finish(self.workflow,self.workflow.start_task(self.runtime.group_id,"user","交接私有文件","lead"))
        self.assertEqual(u.status,"waiting_for_user")
        self.assertIn("writer",u.pending_requests[0].prompt)

    def test_scope_and_ownership_cannot_be_bypassed(self):
        ref=self.case.services.local_tools.workspace_for("lead").write_file("x.txt",b"x")
        self.workflow.artifact_scopes[ref.artifact_id]="team"
        u=self.workflow.start_task(self.runtime.group_id,"user","任务","lead")
        run=self.workflow.runs[u.task_id]
        for sender,receiver in (("writer","reviewer"),("lead","outsider")):
            with self.assertRaises(PermissionError):
                sharing_permission(self.workflow,run,ToolRequest(u.task_id,run.root_id,"a",sender,"share_artifact",
                    {"artifact_id":ref.artifact_id,"receiver":receiver}))


if __name__=="__main__":
    unittest.main()

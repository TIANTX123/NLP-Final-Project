"""检查正式Streamlit页面与真实A/C接口；测试中替换B决策以保证可重复。"""

from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from agents.roles import RoleConfig, ScenarioPack
from contracts import AskHuman, CallTool, Finish, SendDirectMessage, SendMessage
from evaluation.service import RealEvaluator
from tests.test_runtime import RuntimeTests
from workflow.bootstrap import Runtime


def main():
    case = RuntimeTests()
    case.setUp()
    intake = patch("workflow.intake.interpret_message", side_effect=lambda text, runtime=None:
                   ("task", None, text, ""))
    intake.start()
    try:
        def decide(context):
            if context.active_subtask is None:
                chat = context.conversations[0]
                return SendMessage(chat.conversation_id, "已收到私聊消息")
            if "澄清" in context.goal and not context.human_replies:
                direct = next((chat for chat in context.conversations if chat.kind == "direct"), None)
                if direct is None:
                    return SendDirectMessage("user", "请在私聊确认标题")
                return AskHuman(direct.conversation_id, "user", "请确认报告标题")
            if not context.tool_records:
                return CallTool("create_file", {"path": f"tasks/{context.task_id}/report.html",
                    "text": "<html><body>真实文件交付</body></html>"},
                    "是否允许写入文件？" if "授权" in context.goal else None)
            result = context.tool_records[-1].result
            return Finish("completed" if result.status == "succeeded" else "partial", "任务交付",
                          result.artifacts)
        workflow, group = case.workflow(decide)
        pack = ScenarioPack.from_roles(tuple(RoleConfig(name, name, "测试角色")
            for name in ("lead", "writer", "reviewer")), coordinator_id="lead")
        runtime = Runtime(Path(case.temp.name), pack, workflow.agents, case.services, workflow,
                          RealEvaluator(), group, {"测试环境": "真实A/C与可重复决策来源"})
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), default_timeout=30)
        app.session_state.runtime = runtime
        app.session_state.active_task = None
        app.session_state.chat = "group"
        app.session_state.auto_run = False
        app.session_state.completed = set()
        app.session_state.evaluations = {}
        def verify():
            assert not app.exception, [item.message for item in app.exception]
        def click(label):
            next(button for button in app.button if button.label == label).click().run()
            verify()
        app.run(); verify()
        app.chat_input[0].set_value("澄清任务").run(); verify()
        assert app.session_state.active_task.status == "waiting_for_user"
        click("前往待回复会话")
        assert app.session_state.chat == "lead"
        next(area for area in app.text_area if area.label == "回复内容").set_value("标题为测试报告")
        click("提交回复")
        assert app.session_state.active_task.status == "completed"
        # 私聊不展示群聊交付物；返回群聊后可下载真实HTML。
        assert not app.get("download_button")
        next(item for item in app.radio if item.key == "chat").set_value("group").run(); verify()
        assert len(app.get("download_button")) >= 2
        first = app.session_state.active_task.task_id
        app.chat_input[0].set_value("需要授权的任务").run(); verify()
        assert app.session_state.active_task.status == "waiting_for_user"
        click("拒绝")
        assert app.session_state.active_task.status == "partial"
        assert len(workflow.runs) == 2
        assert case.services.local_tools.read_evidence(first, workflow.get_run(first).artifacts[0].artifact_id)
        blocks = list(app.chat_message)
        first_delivery = next(i for i, block in enumerate(blocks) if block.get("download_button"))
        second_request = next(i for i, block in enumerate(blocks)
                              if any(item.value == "需要授权的任务" for item in block.markdown))
        assert first_delivery < second_request, "前一任务的交付必须位于后一任务消息之前"
        assert any(item.label == "预览" for item in app.tabs)
        assert not any("前序任务记录（非新指令）" in item.value for item in app.markdown)
        # 切换私聊后，普通消息仍通过正式advance_chat。
        next(item for item in app.radio if item.key == "chat").set_value("writer").run(); verify()
        app.chat_input[0].set_value("私聊测试").run(); verify()
        assert any("已收到私聊消息" in item.value for item in app.markdown)
        app.chat_input[0].set_value("附件：task.md\n---\n# 很大的标题\n正文\n---").run(); verify()
        assert any(item.label == "📄 task.md" for item in app.expander)
        print("PASS: production UI, private clarification navigation/resume, actual HTML download, inline rejection, same-team tasks and private chat")
    finally:
        intake.stop()
        case.doCleanups()


if __name__ == "__main__":
    main()

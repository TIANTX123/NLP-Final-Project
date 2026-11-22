"""真实页面故障检查：只重试保存不重新调用模型或执行工具。"""
from pathlib import Path
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from contracts import CallTool, Finish
from tests import test_sessions
from workflow import sessions


def main():
    for fail_at in (2,3):
        case=test_sessions.SessionTests();case.setUp()
        try:
            workflow=case.workflow
            decisions=[]
            def decide(context):
                decisions.append(context)
                if not context.tool_records:return CallTool("create_file",{"path":"once.txt","text":"real bytes"})
                return Finish("completed","已交付",context.tool_records[-1].result.artifacts)
            workflow.agents.callback=decide
            app=AppTest.from_file(str(Path(__file__).resolve().parents[1]/'streamlit_app.py'),default_timeout=30)
            app.session_state.runtime=case.runtime
            app.run()
            original=sessions.replace_snapshot
            count=0
            def failing(src,dst):
                nonlocal count
                count+=1
                if count==fail_at:raise PermissionError("file blocked")
                return original(src,dst)
            with patch("workflow.intake.interpret_message",return_value=("task",None,"任务","")),patch("workflow.sessions.replace_snapshot",side_effect=failing):
                app.chat_input[0].set_value("执行任务").run()
            assert not app.exception,[e.message for e in app.exception]
            assert app.session_state.save_error
            assert not app.session_state.auto_run
            update=app.session_state.active_task
            recorded=len(workflow.get_run(update.task_id).tool_records)
            called=len(decisions)
            next(b for b in app.button if b.label=='重试保存').click().run()
            assert not app.exception,[e.message for e in app.exception]
            assert len(decisions)==called
            assert len(workflow.get_run(update.task_id).tool_records)==recorded
            assert not app.session_state.auto_run
            next(b for b in app.button if b.label=='继续执行').click().run()
            assert not app.exception,[e.message for e in app.exception]
            run=workflow.get_run(update.task_id)
            assert run.status=='completed'
            assert len(run.tool_records)==1 and run.tool_records[0].result.status=='succeeded'
            assert workflow.local.read_evidence(run.task_id,run.artifacts[0].artifact_id)==b'real bytes'
        finally:case.doCleanups()
    print('PASS: pre/post-tool save errors pause UI without failure; retry-save makes zero model/tool calls; continue executes only once.')


if __name__=='__main__':main()

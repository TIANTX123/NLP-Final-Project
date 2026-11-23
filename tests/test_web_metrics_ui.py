"""Read-only metrics UI: automatic checks without manual acceptance or extra calls."""
from dataclasses import replace
from datetime import datetime,timezone
from pathlib import Path
import unittest

from agents.roles import RoleConfig,ScenarioPack
from contracts import Finish,ToolRecord,ToolRequest,ToolResult
from evaluation.service import RealEvaluator
from evaluation.metrics import collect_metrics
from streamlit.testing.v1 import AppTest
from tests import test_runtime
from workflow.bootstrap import Runtime


class MetricsFormTests(unittest.TestCase):
    def test_metrics_have_no_manual_verdict_controls_or_model_calls(self):
        case=test_runtime.RuntimeTests();case.setUp();self.addCleanup(case.doCleanups)
        workflow,group=case.workflow(lambda ctx:Finish('completed','done'))
        task=workflow.start_task(group,'user','goal','lead').task_id
        workflow.run_until_blocked(task,'user');run=workflow.runs[task]
        root=run.steps[run.root_id]
        run.steps['child']=replace(root,subtask_id='child',parent_subtask_id=root.subtask_id,goal='generated page',assignee_id='writer',status='completed')
        request=ToolRequest(task,run.root_id,'observation','lead','web_readiness',{'app_id':'local-test'})
        now=datetime.now(timezone.utc)
        run.operations.append(ToolRecord(request,ToolResult(task,'observation','unknown',{'browser':{'status':'unverified','reason':'browser unavailable'}}),now,now))
        workflow.acceptance[task]=[dict(description='User checked booking',rule='manual',expected=None)]
        pack=ScenarioPack.from_roles(tuple(RoleConfig(x,x,'role') for x in ('lead','writer','reviewer')),coordinator_id='lead')
        runtime=Runtime(Path(case.temp.name),pack,workflow.agents,case.services,workflow,RealEvaluator(),group,{})
        source='''import streamlit as st
from streamlit_app import show_metrics
rt=st.session_state.runtime
show_metrics(rt,rt.workflow.get_run(st.session_state.task))
'''
        app=AppTest.from_string(source,default_timeout=20)
        app.session_state.runtime=runtime;app.session_state.task=task;app.session_state.deliveries={}
        workflow.verification_overrides[task]={'child':True}
        from unittest.mock import patch
        with patch('agents.llm_client.DeepSeekClient.chat',side_effect=AssertionError('No extra model request')), patch('evaluation.browser_checks.browser_check',side_effect=AssertionError('No browser rerun')), patch.object(workflow,'run_until_blocked',side_effect=AssertionError('No task replay')):
            app.run();self.assertFalse(app.exception)
            self.assertEqual(len(app.selectbox),0)
            self.assertFalse(any(b.label=='保存验收结果' for b in app.button))
            self.assertTrue(any(m.label=='任务完成率 · 程序检查' for m in app.metric))
            app.run();self.assertFalse(app.exception)
            report=collect_metrics(runtime,task)
        self.assertEqual(report['subtasks_passed'],0)
        self.assertEqual(report['assessment_method'],'local_rules')
        self.assertEqual(report['goal_status'],'unverified')
        self.assertEqual(workflow.verification_overrides[task],{'child':True})
        self.assertTrue(any(c['status']=='unverified' and c['description']=='实际网页检查' for c in report['checks']))



if __name__=='__main__':unittest.main()

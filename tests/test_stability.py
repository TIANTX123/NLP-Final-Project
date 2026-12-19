"""网络截断、Windows快照占用、保存失败不重做的回归。"""
from http.client import IncompleteRead
from pathlib import Path
import json
import os
import unittest
from unittest.mock import patch

from agents.llm_client import DeepSeekClient, LLMError
from agents.service import DeepSeekAgentService
from agents.tests.test_service_guards import base_context
from contracts import CallTool, Finish, Subtask
from tests import test_sessions
from workflow.errors import SessionSaveError
from workflow.sessions import save_session


def blocked():
    error = PermissionError("temporarily open")
    error.winerror = 5
    return error


class StabilityTests(unittest.TestCase):
    def setUp(self):
        self.case = test_sessions.SessionTests();self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def test_truncated_response_retries_whole_request(self):
        class Response:
            count = 0
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self):
                self.count += 1
                if self.count == 1:raise IncompleteRead(b"partial JSON")
                return json.dumps({"choices":[{"message":{"content":json.dumps({"action":"finish","outcome":"completed","summary":"完整结果","artifacts":[]})}}]}).encode()
        context=base_context(task_id="t",goal="纯文字结果",active_subtask=Subtask("s","t",None,"user","coordinator","任务",(),"running"))
        with patch("agents.llm_client.urllib.request.urlopen",return_value=Response()) as http:
            result=DeepSeekAgentService(llm=DeepSeekClient("test-key"),max_retries=1,strict=True).decide(context)
        self.assertEqual(http.call_count,2)
        self.assertEqual(result.summary,"完整结果")

    def test_all_network_attempts_fail_as_controlled_error(self):
        with patch("agents.llm_client.urllib.request.urlopen",side_effect=IncompleteRead(b"partial")):
            with self.assertRaises(LLMError):
                DeepSeekClient("test-key").chat([])

    def test_snapshot_retry_delays_and_bound(self):
        runtime=self.case.runtime
        import os
        real=os.replace
        calls=0
        def transient(src,dst):
            nonlocal calls
            calls+=1
            if calls<3:raise blocked()
            return real(src,dst)
        with patch("workflow.sessions.os.replace",side_effect=transient),patch("workflow.sessions.time.sleep") as sleep:
            save_session(runtime)
        self.assertEqual(calls,3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list],[.05,.1])
        old=(runtime.root/'session.json').read_bytes();revision=runtime.revision
        with patch("workflow.sessions.os.replace",side_effect=blocked()) as replace,patch("workflow.sessions.time.sleep") as sleep:
            with self.assertRaises(SessionSaveError):save_session(runtime)
        self.assertEqual(replace.call_count,4)
        self.assertEqual([call.args[0] for call in sleep.call_args_list],[.05,.1,.2])
        self.assertEqual((runtime.root/'session.json').read_bytes(),old)
        self.assertEqual(runtime.revision,revision)

    def test_other_filesystem_errors_do_not_loop(self):
        with patch("workflow.sessions.os.replace",side_effect=OSError("disk error")) as replace,patch("workflow.sessions.time.sleep") as sleep:
            with self.assertRaises(SessionSaveError):save_session(self.case.runtime)
        self.assertEqual(replace.call_count,1)
        sleep.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows file sharing test")
    def test_real_windows_file_handle_temporarily_blocks_replacement(self):
        import ctypes
        from ctypes import wintypes
        import threading
        import time
        runtime=self.case.runtime
        save_session(runtime)
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.CreateFileW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
        kernel.CreateFileW.restype=wintypes.HANDLE
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]
        handle=kernel.CreateFileW(str(runtime.root/'session.json'),0x80000000,3,None,3,128,None)
        self.assertNotEqual(handle,wintypes.HANDLE(-1).value)
        released=threading.Event()
        def release():
            kernel.CloseHandle(handle);released.set()
        timer=threading.Timer(.08,release);timer.start()
        try:
            started=time.perf_counter()
            save_session(runtime)
            self.assertGreater(time.perf_counter()-started,.04)
            self.assertEqual(runtime.revision,2)
            self.assertEqual(json.loads((runtime.root/'session.json').read_text())['revision'],2)
        finally:
            timer.join()

    def exercise_checkpoint_failure(self, fail_at):
        workflow=self.case.workflow
        def decide(context):
            if not context.tool_records:return CallTool("create_file",{"path":"actual.txt","text":"once"})
            return Finish("completed","交付",context.tool_records[-1].result.artifacts)
        workflow.agents.callback=decide
        update=workflow.start_task(self.case.runtime.group_id,"user","执行","lead")
        checkpoints=0
        def checkpoint():
            nonlocal checkpoints
            checkpoints+=1
            if checkpoints==fail_at:raise SessionSaveError("save blocked")
        workflow.on_checkpoint=checkpoint
        with self.assertRaises(SessionSaveError):workflow.run_until_blocked(update.task_id,"user")
        self.assertNotEqual(workflow.runs[update.task_id].steps[workflow.runs[update.task_id].root_id].status,"failed")
        record_count=len(workflow.get_run(update.task_id).tool_records)
        workflow.on_checkpoint=None
        save_session(self.case.runtime) # 只保存，不执行。
        self.assertEqual(len(workflow.get_run(update.task_id).tool_records),record_count)
        self.case.case.finish(workflow,update)
        run=workflow.get_run(update.task_id)
        self.assertEqual(run.status,"completed")
        self.assertEqual(len(run.tool_records),1)
        self.assertEqual(run.tool_records[0].result.status,"succeeded")

    def test_save_before_tool_failure_does_not_execute_until_continue(self):
        self.exercise_checkpoint_failure(1)

    def test_save_after_tool_failure_does_not_repeat_tool(self):
        self.exercise_checkpoint_failure(2)


if __name__=="__main__":unittest.main()

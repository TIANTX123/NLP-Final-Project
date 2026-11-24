"""Document metrics: batching, actual evidence, one-shot persistence and fail-closed boundaries."""
from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import patch
import unittest

from contracts import Finish, ToolRequest, ToolRecord, ToolResult
from evaluation.metrics import collect_metrics, save_metrics
from tests import test_v2


class ReviewClient:
    model = 'offline-review'

    def __init__(self, status='passed', mutate=None, error=None):
        self.calls = 0
        self.status = status
        self.mutate = mutate
        self.error = error

    def chat(self, messages):
        self.calls += 1
        if self.error: raise self.error
        self.payload = json.loads(messages[1]['content'])
        entries = []
        for step in self.payload['subtasks']:
            artifact = step['artifacts'][0]
            entries.append(dict(subtask_id=step['subtask_id'], checks=[dict(requirement=step['goal'], status=self.status,
                reason='已核对交付内容和委派要求。', citations=[dict(artifact_id=artifact['artifact_id'], quote=artifact['text'][:30])])]))
        result = dict(subtasks=entries)
        if self.mutate: self.mutate(result)
        return json.dumps(result, ensure_ascii=False)


class DocumentReviewTests(unittest.TestCase):
    def setUp(self):
        fixture = test_v2.V2MetricsTests(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        self.rt = fixture.make_runtime(lambda ctx: Finish('completed', 'done'))
        self.task = self.rt.workflow.start_task(self.rt.group_id, 'user', '分别提交研究报告和风险说明。', 'lead').task_id
        self.rt.workflow.run_until_blocked(self.task, 'user')
        self.state = self.rt.workflow.runs[self.task]
        self.root = self.state.steps[self.state.root_id]
        self.add_document('research', 'writer', '撰写研究报告，说明分析依据。')
        self.add_document('risk', 'reviewer', '撰写风险说明，解释局限和风险。')

    def add_document(self, key, agent, goal, text=None):
        text = text if text is not None else '这份报告明确说明分析依据、适用范围和风险局限，结论仅依据本次提供的信息。'
        request = ToolRequest(self.task, key, 'create-' + key, agent, 'create_file',
                              dict(path=f'tasks/{self.task}/{key}.md', text=text))
        result = self.rt.services.local_tools.execute(request)
        self.assertEqual(result.status, 'succeeded')
        self.state.steps[key] = replace(self.root, subtask_id=key, parent_subtask_id=self.root.subtask_id,
                                       assignee_id=agent, goal=goal, artifacts=result.artifacts, status='completed')
        self.state.operations.append(ToolRecord(request, result, self.state.ended_at, self.state.ended_at))
        return result.artifacts[0]

    def review(self, client):
        with patch('agents.llm_client.DeepSeekClient.from_env', return_value=client):
            return save_metrics(self.rt, self.task, review_documents=True)[0]

    def test_batch_reviews_all_documents_once_and_refresh_never_calls_model(self):
        client = ReviewClient()
        report = self.review(client)
        self.assertEqual(client.calls, 1)
        self.assertEqual(len(client.payload['subtasks']), 2)
        self.assertEqual(report['subtask_completion_rate'], 1)
        self.assertEqual(report['assessment_method'], 'program_and_model')
        self.assertEqual(report['goal_status'], 'unverified')  # Subtasks do not certify the whole goal.
        with patch('agents.llm_client.DeepSeekClient.from_env', side_effect=AssertionError('repeat model')):
            self.assertEqual(collect_metrics(self.rt, self.task)['subtasks_passed'], 2)
            save_metrics(self.rt, self.task)
            save_metrics(self.rt, self.task, review_documents=True)
        record = next((self.rt.root / 'tasks' / self.task).glob('document-review-*.json'))
        self.assertIn('citations', record.read_text(encoding='utf-8'))

    def test_failed_or_unknown_model_verdicts_keep_denominator(self):
        for status in ('failed', 'unverified'):
            with self.subTest(status=status):
                self.state.steps['risk'] = replace(self.state.steps['risk'], goal='风险检查-' + status)
                report = self.review(ReviewClient(status))
                self.assertEqual(report['subtasks_passed'], 0)
                self.assertEqual(report['subtasks_total'], 2)
                self.assertEqual(report['subtasks_unverified'], 2 if status == 'unverified' else 0)

    def test_timeout_does_not_fail_task_or_retry_on_refresh(self):
        client = ReviewClient(error=TimeoutError('secret must not be recorded'))
        report = self.review(client)
        self.assertEqual(report['subtasks_unverified'], 2)
        self.assertEqual(report['document_review_status'], 'unavailable')
        self.assertEqual(self.state.status, 'completed')
        self.review(client)
        self.assertEqual(client.calls, 1)
        self.assertNotIn('secret', next((self.rt.root / 'tasks' / self.task).glob('document-review-*.json')).read_text())

    def test_missing_duplicate_forged_or_unsupported_evidence_never_passes(self):
        mutations = [
            lambda d: d['subtasks'].pop(),
            lambda d: d['subtasks'].append(d['subtasks'][0]),
            lambda d: d['subtasks'][0].update(subtask_id='invented'),
            lambda d: d['subtasks'][0]['checks'][0].update(citations=[]),
            lambda d: d['subtasks'][0]['checks'][0]['citations'][0].update(quote='不存在于交付文件中的伪造原文证据'),
            lambda d: d['subtasks'][0]['checks'][0]['citations'][0].update(artifact_id='another-step-file'),
            lambda d: d['subtasks'][0]['checks'][0].update(status='perfect'),
        ]
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                self.state.steps['risk'] = replace(self.state.steps['risk'], goal='case' + str(index))
                report = self.review(ReviewClient(mutate=mutate))
                self.assertEqual(report['subtasks_passed'], 0)
                self.assertEqual(report['document_review_status'], 'unavailable')

    def test_local_content_failure_cannot_be_overridden(self):
        ref = self.state.steps['research'].artifacts[0]
        self.rt.workflow.acceptance[self.task] = [dict(description='exact text', rule='artifact_contains', expected={'name':ref.name, 'text':'required-but-missing'})]
        client = ReviewClient(); report = self.review(client)
        self.assertEqual([s['subtask_id'] for s in client.payload['subtasks']], ['risk'])
        verdict = {s['subtask_id']:s['status'] for s in report['subtask_checks']}
        self.assertEqual(verdict, {'research':'failed', 'risk':'passed'})
        self.assertEqual(report['goal_status'], 'failed')

    def test_empty_unreadable_wrong_owner_documents_cannot_pass(self):
        self.state.steps.pop('research'); self.state.steps.pop('risk')
        self.add_document('empty', 'writer', 'document', '')
        self.add_document('missing', 'reviewer', 'document')
        self.state.steps['missing'] = replace(self.state.steps['missing'], artifacts=(replace(self.state.steps['missing'].artifacts[0], artifact_id='missing'),))
        self.add_document('wrong-owner', 'writer', 'document')
        self.state.steps['wrong-owner'] = replace(self.state.steps['wrong-owner'], assignee_id='reviewer')
        with patch('agents.llm_client.DeepSeekClient.from_env', side_effect=AssertionError('no eligible docs')):
            report = save_metrics(self.rt, self.task, review_documents=True)[0]
        self.assertEqual(report['subtasks_passed'], 0)
        self.assertEqual(report['subtasks_unverified'], 2)

    def test_real_software_tests_remain_local(self):
        self.state.steps.pop('risk')
        request = ToolRequest(self.task, 'research', 'test', 'writer', 'test_script', {'script':'app.py'})
        result = ToolResult(self.task, 'test', 'succeeded', dict(tests_run=2, tests_passed=2, tests_failed=0, tests_errors=0))
        self.state.operations.append(ToolRecord(request, result, self.state.ended_at, self.state.ended_at))
        with patch('agents.llm_client.DeepSeekClient.from_env', side_effect=AssertionError('software needs no model')):
            report = save_metrics(self.rt, self.task, review_documents=True)[0]
        self.assertEqual(report['subtasks_passed'], 1)
        self.assertEqual(report['assessment_method'], 'local_rules')

    def test_changed_document_or_goal_invalidates_cached_verdict_without_refresh_call(self):
        self.review(ReviewClient())
        self.state.steps['risk'] = replace(self.state.steps['risk'], goal='新的要求，旧评审不适用。')
        with patch('agents.llm_client.DeepSeekClient.chat', side_effect=AssertionError('read only')):
            report = collect_metrics(self.rt, self.task)
        self.assertEqual(report['subtasks_passed'], 0)
        self.assertEqual(report['document_review_status'], 'not_run')

    def test_corrupt_or_pending_cache_never_replays_a_request(self):
        self.review(ReviewClient())
        path = next((self.rt.root / 'tasks' / self.task).glob('document-review-*.json'))
        for content in ('{', json.dumps(dict(version=1, fingerprint=path.stem.removeprefix('document-review-'), status='pending', results={}))):
            path.write_text(content, encoding='utf-8')
            with patch('agents.llm_client.DeepSeekClient.chat', side_effect=AssertionError('no retry')):
                report = save_metrics(self.rt, self.task, review_documents=True)[0]
            self.assertEqual(report['subtasks_passed'], 0)

    def test_oversize_is_not_silently_truncated_and_reviewed(self):
        with patch('evaluation.document_review.MAX_REQUEST_CHARS', 20), patch('agents.llm_client.DeepSeekClient.from_env', side_effect=AssertionError('no truncated request')):
            report = save_metrics(self.rt, self.task, review_documents=True)[0]
        self.assertEqual(report['subtasks_passed'], 0)
        self.assertEqual(report['document_review_status'], 'unavailable')

    def test_not_finished_never_starts_review(self):
        self.state.status = 'running'
        with patch('agents.llm_client.DeepSeekClient.from_env', side_effect=AssertionError('not finished')):
            report = save_metrics(self.rt, self.task, review_documents=True)[0]
        self.assertEqual(report['document_review_status'], 'not_run')

    def test_cached_quote_is_checked_again_and_cannot_be_replaced_with_fabricated_evidence(self):
        self.review(ReviewClient())
        path = next((self.rt.root / 'tasks' / self.task).glob('document-review-*.json'))
        data = json.loads(path.read_text(encoding='utf-8'))
        data['results']['research']['checks'][0]['citations'][0]['quote'] = '伪造的引用不能够冒充已经交付的报告'
        path.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(collect_metrics(self.rt, self.task)['subtasks_passed'], 0)

    def test_document_metrics_display_cached_review_without_network_or_task_replay(self):
        self.review(ReviewClient())
        from streamlit.testing.v1 import AppTest
        source = "import streamlit as st\nfrom streamlit_app import show_metrics\nshow_metrics(st.session_state.runtime,st.session_state.runtime.workflow.get_run(st.session_state.task))"
        app = AppTest.from_string(source, default_timeout=30)
        app.session_state.runtime = self.rt; app.session_state.task = self.task
        with patch('agents.llm_client.DeepSeekClient.chat', side_effect=AssertionError('no repeated model')), patch.object(self.rt.workflow, 'run_until_blocked', side_effect=AssertionError('no task replay')):
            app.run()
            self.assertFalse(app.exception)
            self.assertTrue(any(m.label == '任务完成率 · 综合评测' and m.value == '100%' for m in app.metric))
            app.run(); self.assertFalse(app.exception)


if __name__ == '__main__': unittest.main()

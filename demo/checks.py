"""检查两条演示链及异常分支。运行 python -m demo.checks。"""

from dataclasses import replace

from contracts import HumanReply, ToolRequest
from demo.evaluate import DemoEvaluator
from demo.scenarios import CLEAN, COMPARE, FOLLOW_UP, USER, build_demo, make_case, open_group, publish_run


def reply_to(question, kind, text=None):
    return HumanReply(question.task_id, question.request_id, question.conversation_id, USER, kind, text)


def start(workflow, group, goal):
    update = workflow.start_task(group.conversation_id, USER, goal, "coordinator")
    update = workflow.run_until_blocked(update.task_id, USER)
    assert update.status == "waiting_for_user", (update, workflow.get_run(update.task_id))
    question, = update.pending_requests
    return question


def answer(workflow, reply):
    workflow.submit_reply(reply)
    workflow.run_until_blocked(reply.task_id, USER)
    return publish_run(workflow, reply.task_id)


def must_raise(error, operation, *args):
    try:
        operation(*args)
    except error:
        return
    raise AssertionError(f"预期抛出 {error.__name__}。")


def comparison():
    workflow = build_demo()
    group = open_group(workflow)
    workflow.send_message(group.conversation_id, USER, "大家好")
    assert len(workflow.advance_chat(group.conversation_id, USER)) == 3
    assert not workflow.advance_chat(group.conversation_id, USER)
    direct = workflow.direct_conversation(USER, "researcher")
    workflow.send_message(direct.conversation_id, USER, "私聊标记")
    assert len(workflow.advance_chat(direct.conversation_id, USER)) == 1
    must_raise(PermissionError, workflow.read_messages, direct.conversation_id, "writer")

    question = start(workflow, group, COMPARE)
    assert question.kind == "clarification" and question.conversation_id == direct.conversation_id
    must_raise(PermissionError, workflow.submit_reply, replace(reply_to(question, "answer", "Linux"), sender_id="writer"))
    must_raise(ValueError, workflow.submit_reply, reply_to(question, "approve"))
    workflow.submit_reply(reply_to(question, "answer", "macOS"))
    follow_up = workflow.run_until_blocked(question.task_id, USER).pending_requests[0]
    assert follow_up.request_id != question.request_id
    run = answer(workflow, reply_to(follow_up, "answer", "Linux"))
    assert run.status == "completed", run
    assert any(message.text.startswith("request_changes") for message in run.messages)
    assert any(step.delegator_id == "writer" and step.assignee_id == "researcher" for step in run.subtasks)
    assert [row.result.status for row in run.tool_records if row.request.tool_name == "download"] == ["failed", "succeeded"]
    for context in workflow.agents.contexts:
        if context.agent_id != "researcher":
            assert all(message.conversation_id != direct.conversation_id for message in context.visible_messages)
    assert all(message.conversation_id != direct.conversation_id for message in run.messages)
    evidence = workflow.local.read_evidence
    evaluator = DemoEvaluator()
    assert evaluator.evaluate_case(make_case(COMPARE, "linux"), run, evidence).goal_passed
    assert not evaluator.evaluate_case(make_case(COMPARE, "windows"), run, evidence).goal_passed

    original = next(row.result.artifacts[0] for row in run.tool_records
                    if row.request.tool_name == "download" and row.result.status == "succeeded")
    request = ToolRequest(run.task_id, run.subtasks[0].subtask_id, "unauthorized", "writer",
                          "read_artifact", {"artifact_id": original.artifact_id})
    assert workflow.local.execute(request).status == "denied"
    must_raise(PermissionError, evidence, run.task_id, original.artifact_id)
    cancelled = answer(workflow, reply_to(start(workflow, group, COMPARE), "cancel"))
    assert cancelled.status == "failed"
    assert not evaluator.evaluate_case(make_case(COMPARE), cancelled, evidence).goal_passed
    print("通过：群聊、私聊权限、委派协商、再委派、澄清、来源回退、文件交接、错误产物和失败评测")


def cleanup():
    workflow = build_demo()
    group = open_group(workflow)
    question = start(workflow, group, CLEAN)
    assert question.kind == "approval" and not workflow.external.pushes
    pending = workflow.get_run(question.task_id)
    commit = next(row.result.data["commit_id"] for row in pending.tool_records
                  if row.request.tool_name == "git_commit")
    approved = reply_to(question, "approve")
    workflow.submit_reply(approved)
    assert not workflow.external.pushes
    must_raise(ValueError, workflow.submit_reply, approved)
    workflow.run_until_blocked(question.task_id, USER)
    run = publish_run(workflow, question.task_id)
    assert run.status == "completed" and len(workflow.external.pushes) == 1
    assert workflow.external.pushes[0].action_id == question.action_id
    assert workflow.external.pushes[0].arguments["commit_id"] == commit
    assert [row.result.status for row in run.tool_records if row.request.tool_name == "test_script"] == ["failed", "succeeded"]
    assert workflow.local.workspace_for("writer").read_file(run.task_id, "input.txt") == b" ALPHA \n\n BETA\n"
    must_raise(KeyError, workflow.local.workspace_for("researcher").read_file, run.task_id, "input.txt")
    assert [row.request.tool_name for row in run.tool_records if row.request.agent_id == "researcher"] == [
        "create_file", "read_file", "update_file", "delete_file",
    ]
    next_run = answer(workflow, reply_to(start(workflow, group, FOLLOW_UP), "reject"))
    writer_tools = [row for row in next_run.tool_records if row.request.agent_id == "writer"]
    assert [row.request.tool_name for row in writer_tools[:3]] == ["create_file", "inspect_input", "create_file"]
    assert [row.result.status for row in writer_tools if row.request.tool_name == "test_script"] == ["succeeded"]
    assert next_run.recalled_memory_ids and len(workflow.external.pushes) == 1
    assert not workflow.memory.recall("researcher", FOLLOW_UP)
    assert next_run.status == "partial" and {ref.name for ref in next_run.artifacts} == {"cleaned.txt", "clean.py"}
    workflow.agents.push_failure = True
    failed_push = answer(workflow, reply_to(start(workflow, group, CLEAN), "approve"))
    assert failed_push.status == "partial" and failed_push.artifacts
    assert failed_push.tool_records[-1].result.status == "failed"
    evaluator = DemoEvaluator()
    results = tuple(
        evaluator.evaluate_case(make_case(record.goal), record, workflow.local.read_evidence)
        for record in (run, next_run, failed_push)
    )
    assert all(result.elapsed_seconds is not None for result in results)
    summary = evaluator.summarize(results)
    assert summary.goal_completion_rate == 1 / 3 and summary.subtask_completion_rate == 1
    print("通过：独立空间、增删改查、脚本失败重试、批准与拒绝、重复答复、推送失败和记忆复用")


def batch():
    workflow = build_demo()
    summary = DemoEvaluator().run_suite(
        tuple(make_case(goal) for goal in (COMPARE, CLEAN, FOLLOW_UP)),
        workflow, workflow.local.read_evidence,
        lambda question: reply_to(question, "answer", "Windows")
        if question.kind == "clarification" else reply_to(question, "approve"),
    )
    assert len(summary.cases) == 3 and summary.goal_completion_rate == summary.subtask_completion_rate == 1
    print("通过：批量任务评测、总体目标与子任务完成率、执行时间")


if __name__ == "__main__":
    comparison()
    cleanup()
    batch()

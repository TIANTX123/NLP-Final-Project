"""显式执行的真实联调检查；调用DeepSeek和Docker，会产生API费用。

python -X utf8 -m tests.live_runtime_check [--env-file 本地.env路径]
不会在unittest自动发现时执行，也不使用FakeLLM或Demo服务。
"""

import argparse
import os
from pathlib import Path

from contracts import HumanReply
from evaluation.service import Criterion, EvaluationCase
from workflow.bootstrap import build_runtime, pack_from_dict, role_presets, USER
from workflow.records import save_run
from workflow.runtime import FINISHED_TASKS


def advance(runtime, goal):
    workflow = runtime.workflow
    update = workflow.start_task(runtime.group_id, USER, goal, runtime.pack.coordinator_id)
    workflow.on_update = lambda run: print("progress", run.task_id[:6],
        [(step.assignee_id, step.status) for step in run.subtasks],
        [(record.request.tool_name, record.result.status) for record in run.tool_records[-1:]], flush=True)
    for _ in range(20):
        update = workflow.run_until_blocked(update.task_id, USER)
        if update.status in FINISHED_TASKS:
            break
        for question in update.pending_requests:
            # 仅用于这条明确约定的联调任务；正式页面由用户实际回答。
            assert question.kind == "clarification", "测试不允许自动批准外部操作。"
            workflow.submit_reply(HumanReply(question.task_id, question.request_id,
                question.conversation_id, USER, "answer", "确认，n=5，按任务描述继续执行。"))
    run = workflow.get_run(update.task_id)
    save_run(runtime.root, run)
    print("RESULT", run.status, run.error, run.summary, flush=True)
    assert run.status == "completed", (run.status, run.error, run.summary)
    return run


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path)
    args = parser.parse_args()
    if args.env_file:
        for line in args.env_file.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                if key.strip() in {"DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL"}:
                    os.environ[key.strip()] = value.strip().strip('"').strip("'")
    runtime = build_runtime(pack_from_dict(role_presets()[0]))
    print("Runtime", runtime.root, runtime.capabilities["脚本测试与运行"], flush=True)
    goal = """这是一次真实后端联调。lead将下面的小任务委派给dev，dev完成后lead直接汇总交付，不再重复委派。qa和release本次无需参与。
dev先在群聊ask_human确认输入n是否为5，收到答复后继续。所有新文件放tasks/<当前task_id>/下。
创建input.txt内容为5，main.py提供sum_to(n)函数计算1到n的和；作为脚本运行时从sys.argv[1]读取n，向sys.argv[2]写入求和结果与换行。
创建test_main.py，用unittest至少测试sum_to(5)==15和sum_to(0)==0；用runpy.run_path加载完整路径的main.py，避免包导入问题。
使用test_script并显式传入test_file，随后使用run_script(mode=cli,output=tasks/<当前task_id>/result.txt)。
dev和lead都在finish.artifacts中交付main.py、input.txt、test_main.py和result.txt的真实引用。不要调用Git或网络。"""
    first = advance(runtime, goal)
    result = next(ref for ref in first.artifacts if ref.name.endswith("/result.txt"))
    assert runtime.services.local_tools.read_evidence(first.task_id, result.artifact_id) == b"15\n"
    assert any(record.request.tool_name == "test_script" and record.result.data.get("tests_passed", 0) >= 2
               for record in first.tool_records)
    assert any(message.text.startswith("确认，n=5") for message in first.messages)
    assert not first.memory_errors, first.memory_errors
    case = EvaluationCase("live-sum", first.goal, (
        Criterion("output", "真实求和结果", "goal", "artifact_equals", {"name": result.name, "text": "15\n"}),
        Criterion("tests", "真实测试通过", "code", "tool_succeeded", "test_script"),
        Criterion("execution", "真实脚本执行", "code", "tool_succeeded", "run_script")))
    assert runtime.evaluator.evaluate_case(case, first, runtime.services.local_tools.read_evidence).goal_passed
    second = advance(runtime, f"继续同一团队的前序任务。lead只委派给dev：读取你拥有的前序产物{result.artifact_id}（{result.name}），"
        "将读到的数字写入当前tasks/<task_id>/followup.md，文字必须包含‘前序结果为15’；"
        "不得重跑或重写main.py。dev交付followup.md，lead汇总交付。无需提问或调用网络。")
    followup = next(ref for ref in second.artifacts if ref.name.endswith("/followup.md"))
    assert "前序结果为15" in runtime.services.local_tools.read_evidence(second.task_id, followup.artifact_id).decode()
    assert any(record.request.tool_name == "read_artifact" and record.request.arguments.get("artifact_id") == result.artifact_id
               for record in second.tool_records)
    assert not second.memory_errors, second.memory_errors
    print("PASS: real DeepSeek, configured four roles, delegation, clarification/resume, real files, Docker tests/execution, C publication/memory, D evaluation and same-team Task2.", flush=True)


if __name__ == "__main__":
    main()

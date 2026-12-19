"""evaluation 自检：离线验证用例驱动、四种判定规则、指标口径与异常隔离。

运行（仓库根目录）：
    conda run -n NLPmultiAgents python -m evaluation.test_evaluator
也兼容 pytest 收集。全部用例离线：workflow 用假实现，不发网络请求。
"""

import json
import os
import random
import sys
import tempfile
import types
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from contracts import (
    AgentSpec, ArtifactRef, Conversation, HumanReply, HumanRequest, Message, Participant,
    TaskRun, TaskUpdate, ToolRecord, ToolRequest, ToolResult,
)
from evaluation.auto_criteria import auto_case
from evaluation.mid_test import load_mid_test
from evaluation.panel import program_check_summary
from evaluation.quality import evaluate_quality, load_quality, quality_status_html
from evaluation.quality_input import (
    SEPARATOR_TOKENS, ArtifactText, allocate, artifact_sections, dedupe, estimate_tokens, execution_records,
)
from evaluation.service import (
    AGENT_IDS, COORDINATOR_ID, USER_ID, CaseResult, Criterion, EvaluationCase, RealEvaluator,
)


class FakeWorkflow:
    """最小假工作流：每条用例一轮 run_until_blocked，可选先挂起一次审批。"""

    def __init__(self, pending_first=False, tool_records=(), artifacts=(),
                 final_status="completed", with_output=True, error=None,
                 agents=None, start_error=None):
        self.replies = []
        self.questions = []
        self.conversations = []   # (conversation_id, participant_ids)
        self.starts = []          # (conversation_id, coordinator_id)
        self._agents_by_conv = {}
        self._counter = 0
        self._runs = {}
        self._pending_first = pending_first
        self._tool_records = tuple(tool_records)
        self._artifacts = tuple(artifacts)
        self._final_status = final_status
        self._with_output = with_output
        self._error = error
        self.agents = agents      # 模拟 B 的名单服务；None 表示不可用，走兜底名单
        self._start_error = start_error

    def open_conversation(self, creator_id, kind, participants):
        self._counter += 1
        assert kind == "group" and creator_id == USER_ID
        conversation_id = f"conv-{self._counter}"
        ids = tuple(p.participant_id for p in participants)
        self.conversations.append((conversation_id, ids))
        self._agents_by_conv[conversation_id] = tuple(
            p.participant_id for p in participants if p.kind == "agent"
        )
        return Conversation(conversation_id, kind, participants)

    def start_task(self, conversation_id, user_id, goal, coordinator_id):
        assert coordinator_id in self._agents_by_conv[conversation_id]
        self.starts.append((conversation_id, coordinator_id))
        if self._start_error is not None:
            raise self._start_error
        self._counter += 1
        task_id = f"task-{self._counter}"
        self._runs[task_id] = {
            "goal": goal,
            "rounds": 0,
            "assigned_at": datetime(2026, 11, 15, 10, 0, 0),
        }
        return TaskUpdate(task_id, "running", (), None, ())

    def run_until_blocked(self, task_id, user_id):
        run = self._runs[task_id]
        run["rounds"] += 1
        if self._pending_first and run["rounds"] == 1:
            question = HumanRequest(
                task_id, "sub-1", f"req-{task_id}", "conv-1", USER_ID,
                "approval", "批准 git_push？", "action-1",
            )
            self.questions.append(question)
            return TaskUpdate(task_id, "waiting_for_user", (question,), None, ())
        run["status"] = self._final_status
        if self._with_output:
            run["final_output_at"] = run["assigned_at"] + timedelta(seconds=12)
        return TaskUpdate(
            task_id, run["status"], (), "完成" if self._with_output else None, self._artifacts,
        )

    def submit_reply(self, reply):
        self.replies.append(reply)
        return TaskUpdate(reply.task_id, "running", (), None, ())

    def get_run(self, task_id):
        run = self._runs[task_id]
        return TaskRun(
            task_id=task_id, goal=run["goal"], status=run.get("status", "running"),
            assigned_at=run["assigned_at"], final_output_at=run.get("final_output_at"),
            ended_at=None, human_wait_seconds=1.5, messages=(), subtasks=(),
            tool_records=self._tool_records, artifacts=self._artifacts,
            summary="完成" if self._with_output else None, error=self._error,
            recalled_memory_ids=(), memory_updates=(), memory_errors=(),
        )


def make_download_record():
    request = ToolRequest("t", "s", "a", "researcher", "download", {"source": "https://x"})
    result = ToolResult("t", "a", "succeeded", {"source": "https://x"})
    return ToolRecord(
        request, result, datetime(2026, 11, 15, 10, 0, 1), datetime(2026, 11, 15, 10, 0, 2),
    )


def make_artifacts():
    return (ArtifactRef("art-1", "writer", "report.md", "text/markdown"),)


def read_from(store):
    def read_evidence(task_id, artifact_id):
        return store[artifact_id]
    return read_evidence


def approve(question):
    return HumanReply(
        question.task_id, question.request_id, question.conversation_id,
        USER_ID, "approve", None,
    )


def test_participant_conventions():
    assert USER_ID == "user"
    assert COORDINATOR_ID == "coordinator"
    assert AGENT_IDS == ("coordinator", "researcher", "writer")


def test_run_suite_answers_and_completes():
    workflow = FakeWorkflow(pending_first=True, tool_records=(make_download_record(),))
    asked = []

    def answer(question):
        asked.append(question)
        return approve(question)

    case = EvaluationCase("c1", "目标", (
        Criterion("push", "下载成功", "goal", "tool_succeeded", "download"),
    ))
    summary = RealEvaluator().run_suite((case,), workflow, read_from({}), answer)
    assert len(asked) == 1 and asked[0].kind == "approval"
    assert len(workflow.replies) == 1 and workflow.replies[0].kind == "approve"
    result = summary.cases[0]
    assert result.goal_passed and result.task_id == "task-2"  # conv 占 1 号，任务从 2 号起
    assert result.elapsed_seconds == 12.0
    assert result.human_wait_seconds == 1.5
    assert summary.goal_completion_rate == 1.0


class FakeAgentService:
    """模拟 B 的名单服务：list_agents 返回 AgentSpec 目录。"""

    def __init__(self, specs):
        self._specs = tuple(specs)

    def list_agents(self):
        return self._specs


def make_case(case_id):
    return EvaluationCase(case_id, "目标", (
        Criterion("a", "产物存在", "s", "artifact_exists", {"name": "report.md"}),
    ))


def test_rosters_explicit_groups():
    # 名单不同的相邻用例各开新群；同群续作复用同一 conversation，协调者取名单首位。
    workflow = FakeWorkflow(artifacts=make_artifacts())
    cases = (make_case("s1t1"), make_case("s1t2"), make_case("s2t1"))
    rosters = {
        "s1t1": ("lead", "dev", "qa", "release"),
        "s1t2": ("lead", "dev", "qa", "release"),
        "s2t1": ("chief_editor", "reporter", "fact_checker", "editor"),
    }
    summary = RealEvaluator().run_suite(cases, workflow, read_from({}), approve, rosters=rosters)
    assert len(workflow.conversations) == 2
    assert workflow.conversations[0][1] == (USER_ID, "lead", "dev", "qa", "release")
    assert workflow.conversations[1][1] == (USER_ID, "chief_editor", "reporter", "fact_checker", "editor")
    assert [conv_id for conv_id, _ in workflow.starts] == [
        workflow.conversations[0][0], workflow.conversations[0][0], workflow.conversations[1][0],
    ]
    assert [coord for _, coord in workflow.starts] == ["lead", "lead", "chief_editor"]
    assert summary.goal_completion_rate == 1.0


def test_roster_fallback_chain():
    # 显式参数缺项 → workflow.agents.list_agents(...)；两者都不可用 → 旧三角色兜底。
    case = make_case("c1")
    agent_workflow = FakeWorkflow(artifacts=make_artifacts(), agents=FakeAgentService((
        AgentSpec("alpha", "A", ()), AgentSpec("beta", "B", ()),
    )))
    RealEvaluator().run_suite((case,), agent_workflow, read_from({}), approve)
    assert agent_workflow.conversations[0][1] == (USER_ID, "alpha", "beta")
    assert agent_workflow.starts[0][1] == "alpha"

    plain_workflow = FakeWorkflow(artifacts=make_artifacts())
    RealEvaluator().run_suite((case,), plain_workflow, read_from({}), approve)
    assert plain_workflow.conversations[0][1] == (USER_ID, *AGENT_IDS)
    assert plain_workflow.starts[0][1] == COORDINATOR_ID


def test_start_failure_preserves_denominator():
    # 任务启动失败：子任务总数按测试标准保留，全部计为未完成（不丢分母）。
    workflow = FakeWorkflow(start_error=ValueError("任务启动失败"))
    case = EvaluationCase("c1", "目标", (
        Criterion("a", "产物存在", "s1", "artifact_exists", {"name": "r.md"}),
        Criterion("b", "总体", "goal", "artifact_exists", {"name": "r.md"}),
    ))
    summary = RealEvaluator().run_suite((case,), workflow, read_from({}), approve)
    result = summary.cases[0]
    assert result.task_id == "" and not result.goal_passed
    assert result.subtasks_passed == 0 and result.subtasks_total == 1
    assert "任务启动失败" in result.failure_reason
    assert summary.goal_completion_rate == 0.0 and summary.subtask_completion_rate == 0.0


def test_suite_isolates_arbitrary_exception_types():
    # 未来引擎抛出元组外的任意异常类型时，单条用例隔离仍生效，套件不中断。
    class EngineCrash(Exception):
        pass

    class CrashFirstTask(FakeWorkflow):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._crashed = False

        def start_task(self, conversation_id, user_id, goal, coordinator_id):
            if not self._crashed:
                self._crashed = True
                self.starts.append((conversation_id, coordinator_id))
                raise EngineCrash("引擎内部崩溃")
            return super().start_task(conversation_id, user_id, goal, coordinator_id)

    workflow = CrashFirstTask(artifacts=make_artifacts())
    criterion = Criterion("a", "产物存在", "s", "artifact_exists", {"name": "report.md"})
    summary = RealEvaluator().run_suite(
        (EvaluationCase("bad", "目标", (criterion,)),
         EvaluationCase("ok", "目标", (criterion,))),
        workflow, read_from({}), approve,
    )
    assert summary.cases[0].task_id == "" and not summary.cases[0].goal_passed
    assert "引擎内部崩溃" in summary.cases[0].failure_reason
    assert summary.cases[0].subtasks_total == 1
    assert summary.cases[1].goal_passed  # 崩溃用例之后，后续用例继续执行
    assert summary.goal_completion_rate == 0.5


def make_fake_mid_test(root, scenarios):
    """构造与课程 Mid_Test 同构的微型目录：每场景一个角色表 + 两个任务文件。"""
    for scenario_name, agents, tasks in scenarios:
        scenario = root / scenario_name
        scenario.mkdir()
        role_lines = "\n".join(f"| `{agent}` | Role |" for agent in agents)
        (scenario / "01_role_initialization.md").write_text(
            f"# Scenario\n\n| Agent ID | Role |\n|---|---|\n{role_lines}\n", encoding="utf-8",
        )
        for number, goal in enumerate(tasks, start=1):
            (scenario / f"0{number + 1}_task_{number}.md").write_text(
                f"# Scenario, Task {number}: {goal}\n\n```text\n{goal}\n```\n", encoding="utf-8",
            )


def test_mid_test_loader():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        make_fake_mid_test(root, (
            ("s_a", ("lead", "dev"), ("Build a room booking system with a dashboard", "Extend it")),
            ("s_b", ("chief", "writer"), ("Produce a news report", "Fact-check the claim")),
        ))
        cases, rosters = load_mid_test(root)
    assert [case.case_id for case in cases] == ["s_a-task1", "s_a-task2", "s_b-task1", "s_b-task2"]
    assert rosters["s_a-task1"] == ("lead", "dev") == rosters["s_a-task2"]
    assert rosters["s_b-task1"] == ("chief", "writer")
    assert cases[0].goal == "Build a room booking system with a dashboard"
    assert all(criterion.scope == "goal" for criterion in cases[0].criteria)
    assert {criterion.rule for criterion in cases[0].criteria} == {"task_completed", "quality_llm"}
    quality = next(criterion for criterion in cases[0].criteria if criterion.rule == "quality_llm")
    assert quality.expected["focus"] == "software"
    quality_news = next(criterion for criterion in cases[2].criteria if criterion.rule == "quality_llm")
    assert quality_news.expected["focus"] == "news"


def test_mid_test_loader_rejects_malformed():
    with tempfile.TemporaryDirectory() as tmp:
        try:
            load_mid_test(Path(tmp) / "missing")
        except ValueError:
            pass
        else:
            raise AssertionError("目录不存在应报错")

        scenario = Path(tmp) / "s"
        scenario.mkdir()
        (scenario / "01_role_initialization.md").write_text("no agent table", encoding="utf-8")
        (scenario / "02_task_1.md").write_text("# T\n\n```text\ngoal\n```\n", encoding="utf-8")
        try:
            load_mid_test(Path(tmp))
        except ValueError:
            pass
        else:
            raise AssertionError("缺少 Agent ID 表应报错")


def test_artifact_rules():
    evaluator = RealEvaluator()
    run = TaskRun(
        task_id="t", goal="目标", status="completed",
        assigned_at=datetime(2026, 11, 15, 10, 0, 0),
        final_output_at=datetime(2026, 11, 15, 10, 0, 5),
        ended_at=None, human_wait_seconds=0.0, messages=(), subtasks=(),
        tool_records=(), artifacts=make_artifacts(), summary="s", error=None,
        recalled_memory_ids=(), memory_updates=(), memory_errors=(),
    )
    criteria = (
        Criterion("eq", "精确匹配", "report", "artifact_equals", {"name": "report.md", "text": "# 报告\n内容"}),
        Criterion("contains", "包含", "report", "artifact_contains", {"name": "report.md", "text": "报告"}),
        Criterion("exists", "存在", "exists", "artifact_exists", {"name": "report.md"}),
        Criterion("missing", "缺失", "bad", "artifact_exists", {"name": "nope.md"}),
        Criterion("wrong", "错误内容", "bad", "artifact_equals", {"name": "report.md", "text": "别的"}),
    )
    result = evaluator.evaluate_case(
        EvaluationCase("c", "目标", criteria), run, read_from({"art-1": "# 报告\n内容".encode("utf-8")}),
    )
    passed = {check.criterion_id: check.passed for check in result.checks}
    assert passed == {"eq": True, "contains": True, "exists": True, "missing": False, "wrong": False}
    assert result.subtasks_passed == 2 and result.subtasks_total == 3  # report/exists 通过，bad 失败
    assert not result.goal_passed  # 有检查项失败
    assert "错误内容" in result.failure_reason


def test_permission_error_degrades():
    def denied(task_id, artifact_id):
        raise PermissionError("该产物未交付给此任务。")

    result = RealEvaluator().evaluate_case(
        EvaluationCase("c", "目标", (
            Criterion("out", "产物", "out", "artifact_equals", {"name": "report.md", "text": "x"}),
        )),
        TaskRun(
            task_id="t", goal="目标", status="completed",
            assigned_at=datetime(2026, 11, 15, 10, 0, 0),
            final_output_at=datetime(2026, 11, 15, 10, 0, 5),
            ended_at=None, human_wait_seconds=0.0, messages=(), subtasks=(),
            tool_records=(), artifacts=make_artifacts(), summary="s", error=None,
            recalled_memory_ids=(), memory_updates=(), memory_errors=(),
        ),
        denied,
    )
    check = result.checks[0]
    assert not check.passed and "产物不可读" in check.evidence
    assert not result.goal_passed and result.failure_reason


def test_unknown_rule_isolated():
    workflow = FakeWorkflow()
    case = EvaluationCase("c", "目标", (
        Criterion("x", "未知规则", "s", "weird_rule", "y"),
    ))
    summary = RealEvaluator().run_suite((case,), workflow, read_from({}), approve)
    result = summary.cases[0]
    assert not result.goal_passed and "未知判定规则" in result.failure_reason
    assert summary.goal_completion_rate == 0.0
    # 子任务总数按测试标准保留为 1，全部计为未完成（不丢分母）。
    assert result.subtasks_total == 1 and summary.subtask_completion_rate == 0.0


def test_goal_requires_completed_status():
    criteria = (Criterion("ok", "通过项", "s", "artifact_exists", {"name": "report.md"}),)
    run = TaskRun(
        task_id="t", goal="目标", status="partial",
        assigned_at=datetime(2026, 11, 15, 10, 0, 0),
        final_output_at=datetime(2026, 11, 15, 10, 0, 5),
        ended_at=None, human_wait_seconds=0.0, messages=(), subtasks=(),
        tool_records=(), artifacts=make_artifacts(), summary="s", error="推送失败",
        recalled_memory_ids=(), memory_updates=(), memory_errors=(),
    )
    result = RealEvaluator().evaluate_case(
        EvaluationCase("c", "目标", criteria), run, read_from({}),
    )
    assert not result.goal_passed
    assert result.failure_reason == "推送失败"
    assert result.subtasks_passed == 1 and result.subtasks_total == 1


def test_missing_final_output():
    criteria = (Criterion("ok", "通过项", "s", "artifact_exists", {"name": "report.md"}),)
    run = TaskRun(
        task_id="t", goal="目标", status="failed",
        assigned_at=datetime(2026, 11, 15, 10, 0, 0), final_output_at=None,
        ended_at=None, human_wait_seconds=0.0, messages=(), subtasks=(),
        tool_records=(), artifacts=(), summary=None, error="任务没有可推进的步骤。",
        recalled_memory_ids=(), memory_updates=(), memory_errors=(),
    )
    result = RealEvaluator().evaluate_case(
        EvaluationCase("c", "目标", criteria), run, read_from({}),
    )
    assert result.elapsed_seconds is None
    assert not result.goal_passed
    assert result.failure_reason == "任务没有可推进的步骤。"


def test_summarize():
    evaluator = RealEvaluator()
    empty = evaluator.summarize(())
    assert empty.goal_completion_rate is None and empty.subtask_completion_rate is None
    results = (
        CaseResult("a", "t1", True, 1, 2, 1.0, 0.0, (), None),
        CaseResult("b", "t2", False, 1, 1, 2.0, 3.0, (), "x"),
    )
    summary = evaluator.summarize(results)
    assert summary.goal_completion_rate == 0.5
    assert abs(summary.subtask_completion_rate - 2 / 3) < 1e-9


def make_completed_run(messages=(), artifacts=(), status="completed", error=None, tool_records=()):
    return TaskRun(
        task_id="t", goal="目标", status=status,
        assigned_at=datetime(2026, 11, 15, 10, 0, 0),
        final_output_at=datetime(2026, 11, 15, 10, 0, 5),
        ended_at=None, human_wait_seconds=0.0, messages=messages, subtasks=(),
        tool_records=tool_records, artifacts=artifacts, summary="完成", error=error,
        recalled_memory_ids=(), memory_updates=(), memory_errors=(),
    )


def make_record(agent_id, tool_name, arguments, status, data, error=None):
    """一条工具记录：action_id 递增，保证记录互不相等且顺序稳定。"""
    make_record.seq += 1
    action = f"action-{make_record.seq}"
    request = ToolRequest("t", "s", action, agent_id, tool_name, arguments)
    result = ToolResult("t", action, status, data, error=error)
    return ToolRecord(
        request, result, datetime(2026, 11, 15, 10, 0, 1), datetime(2026, 11, 15, 10, 0, 2),
    )


make_record.seq = 0


def capture_quality_input(messages=(), tool_records=(), artifacts=(), store=None, **evaluator_options):
    """用捕获型评审跑一次质量检查，返回 (评审收到的产物与背景文本, 用户输入)。"""
    captured = {}

    def judge(goal, user_inputs, artifacts_text, expected):
        captured["user_inputs"] = user_inputs
        captured["artifacts"] = artifacts_text
        return True, "已捕获"

    RealEvaluator(judge=judge, **evaluator_options).evaluate_case(
        EvaluationCase("c", "目标", (
            Criterion("q", "质量评估", "goal", "quality_llm", {"focus": "software"}),
        )),
        make_completed_run(messages=messages, tool_records=tool_records, artifacts=artifacts),
        read_from(store or {}),
    )
    return captured


def test_quality_llm_display_only():
    # 质量检查仅展示：输入为 goal + 用户输入 + 产物全文，结果不参与 goal_passed 与子任务计数。
    captured = {}

    def judge(goal, user_inputs, artifacts, expected):
        captured.update(goal=goal, user_inputs=user_inputs, artifacts=artifacts, expected=expected)
        return False, "质量不达标：缺少来源"

    messages = (
        Message("m1", "conv", USER_ID, "请把报告写清楚"),
        Message("m2", "conv", "writer", "好的"),  # 非 user 输入不传给评审
    )
    evaluator = RealEvaluator(judge=judge)
    result = evaluator.evaluate_case(
        EvaluationCase("c", "目标", (
            Criterion("ok", "产物存在", "s", "artifact_exists", {"name": "report.md"}),
            Criterion("quality", "质量评估", "goal", "quality_llm", {"focus": "news"}),
        )),
        make_completed_run(messages=messages, artifacts=make_artifacts()),
        read_from({"art-1": "报告正文".encode("utf-8")}),
    )
    checks = {check.criterion_id: check.passed for check in result.checks}
    assert checks == {"ok": True, "quality": False}
    assert captured["goal"] == "目标"
    assert captured["user_inputs"] == ["请把报告写清楚"]
    assert "report.md" in captured["artifacts"] and "报告正文" in captured["artifacts"]
    assert captured["expected"] == {"focus": "news"}
    assert result.goal_passed and result.failure_reason is None  # 质量未通过不影响判定
    assert result.subtasks_passed == 1 and result.subtasks_total == 1  # 不污染分母


def test_quality_llm_fail_closed():
    def broken(goal, user_inputs, artifacts, expected):
        raise RuntimeError("未配置 DEEPSEEK_API_KEY，无法执行 LLM 质量评估。")

    result = RealEvaluator(judge=broken).evaluate_case(
        EvaluationCase("c", "目标", (
            Criterion("ok", "产物存在", "s", "artifact_exists", {"name": "report.md"}),
            Criterion("quality", "质量评估", "goal", "quality_llm", {}),
        )),
        make_completed_run(artifacts=make_artifacts()),
        read_from({}),
    )
    assert result.goal_passed  # 机械检查全部通过即通过
    quality = result.checks[1]
    assert not quality.passed and "质量评估未完成" in quality.evidence


def test_task_completed_rule():
    result = RealEvaluator().evaluate_case(
        EvaluationCase("c", "目标", (Criterion("done", "完成", "goal", "task_completed", True),)),
        make_completed_run(status="completed"), read_from({}),
    )
    assert result.goal_passed and result.checks[0].passed
    result = RealEvaluator().evaluate_case(
        EvaluationCase("c", "目标", (Criterion("done", "完成", "goal", "task_completed", True),)),
        make_completed_run(status="partial", error="推送失败"), read_from({}),
    )
    assert not result.goal_passed and "任务状态" in result.checks[0].evidence


def test_auto_case_shape():
    # 自动判据：goal 进 → 判据出，两条 goal-scope 判据，与 Mid_Test 装载器同构。
    case = auto_case("t1", "Build a room booking system with a dashboard")
    assert case.case_id == "t1" and case.goal.startswith("Build a room booking")
    assert {c.rule for c in case.criteria} == {"task_completed", "quality_llm"}
    assert all(c.scope == "goal" for c in case.criteria)
    quality = next(c for c in case.criteria if c.rule == "quality_llm")
    assert quality.expected["focus"] == "software"
    assert quality.expected["title"] == "t1"  # title 缺省取 case_id
    named = auto_case("t2", "Produce a news report", title="Initial News Report")
    quality_named = next(c for c in named.criteria if c.rule == "quality_llm")
    assert quality_named.expected["title"] == "Initial News Report"
    assert quality_named.expected["focus"] == "news"
    assert quality_named.description == "LLM 质量评估：Initial News Report"
    # focus 归类复用 Mid_Test 的关键词表：未命中归 general。
    focuses = {
        "Produce HTML slides for the analysis": "slides",
        "Simulated investment portfolio": "investment",
        "整理会议纪要": "general",
    }
    for goal, focus in focuses.items():
        generated = auto_case("c", goal)
        assert next(c for c in generated.criteria if c.rule == "quality_llm").expected["focus"] == focus


def test_auto_case_end_to_end():
    # 机械完成判定通过即 goal_passed；质量评审仅展示（注入判定失败也不影响）。
    captured = {}

    def judge(goal, user_inputs, artifacts, expected):
        captured.update(goal=goal, expected=expected)
        return False, "质量不达标"

    evaluator = RealEvaluator(judge=judge)
    case = auto_case("t1", "Build a room booking system")
    result = evaluator.evaluate_case(case, make_completed_run(), read_from({}))
    checks = {check.criterion_id: check.passed for check in result.checks}
    assert checks == {"t1-done": True, "t1-quality": False}
    assert result.goal_passed and result.failure_reason is None
    assert result.subtasks_passed == 0 and result.subtasks_total == 0  # 全 goal-scope，不占子任务分母
    assert captured["goal"] == "目标"  # 评审输入取 run.goal
    assert captured["expected"]["focus"] == "software"
    result = evaluator.evaluate_case(
        case, make_completed_run(status="partial", error="推送失败"), read_from({}),
    )
    assert not result.goal_passed and "任务状态" in result.checks[0].evidence


def test_quality_context_artifacts_first():
    # 同群续作的长群聊（含前序任务记录）只作背景：产物优先占预算、全文不截断，历史排在其后。
    captured = {}

    def judge(goal, user_inputs, artifacts, expected):
        captured["artifacts"] = artifacts
        return True, "成稿与目标相符"

    messages = tuple(
        Message(f"m{i}", "conv", "chief_editor",
                f"前序任务已交付 article_main.md 第{i}部分。" + "港科大背景" * 100)
        for i in range(40)
    )
    marker = "TASK2_FINAL_ARTICLE_DETECTOR_FACT_CHECK"
    result = RealEvaluator(judge=judge).evaluate_case(
        EvaluationCase("c", "目标", (
            Criterion("q", "质量评估", "goal", "quality_llm", {"focus": "news"}),
        )),
        make_completed_run(messages=messages, artifacts=make_artifacts()),
        read_from({"art-1": f"# 核查文章\n{marker}\n结论有据可查。".encode("utf-8")}),
    )
    blob = captured["artifacts"]
    assert marker in blob  # 产物全文未被历史挤占截断
    assert blob.index(marker) < blob.index("群聊与工具证据")  # 产物在背景上下文之前
    assert "不属于本任务交付" in blob  # 交付权威性声明在输入中
    history_lines = [line for line in blob.splitlines() if line.startswith("chief_editor:")]
    # 群聊取最近的：只装下最新的几条，每条完整（不再按 200 字符截断），装不下的写明条数。
    assert "第39部分" in history_lines[0] and "第38部分" in history_lines[1]  # 最近的在前
    assert all(len(line) > 250 for line in history_lines) and len(history_lines) < 40
    assert "条更早的消息因长度上限未展示" in blob
    assert result.checks[0].passed  # judge 判定通过（仅展示）
    assert not result.goal_passed  # 无机械检查项时不构成 goal 通过，质量判定不影响


def test_quality_budget_estimates_tokens():
    # token 估算按字符类别计：英文字符约 0.3，中文字符约 0.6。
    assert estimate_tokens("a" * 10) == 3
    assert estimate_tokens("中" * 10) == 6
    assert estimate_tokens("a" * 10 + "中" * 10) == 9
    assert estimate_tokens("") == 0


def test_quality_budget_allocates_fairly():
    assert allocate([10, 100, 100], 500) == [10, 100, 100]  # 放得下：全量
    assert allocate([10, 100, 100], 120) == [10, 55, 55]    # 小文件全量，余额让给大文件
    assert allocate([200, 300], 100) == [50, 50]            # 放不下：在放不下的文件间均分额度
    assert allocate([5, 7], 1) == [0, 0]                    # 额度不足：都不展示
    assert allocate([], 10) == []


def test_quality_input_dedupes_identical_copies():
    # 内容相同的副本只送一次；不可读的产物不参与去重。
    unique = dedupe([
        ArtifactText("tasks/t/app.py", "print(1)"),
        ArtifactText("handoffs/a/app.py", "print(1)"),
        ArtifactText("tasks/t/README.md", "# 说明"),
    ])
    assert [(file.name, copies) for file, copies in unique] == [
        ("tasks/t/app.py", ["handoffs/a/app.py"]), ("tasks/t/README.md", []),
    ]
    unreadable = dedupe([ArtifactText("a.md", None, "拒绝"), ArtifactText("b.md", None, "拒绝")])
    assert [file.name for file, _ in unreadable] == ["a.md", "b.md"]
    assert all(not copies for _, copies in unreadable)


def test_quality_artifacts_sent_in_full_when_they_fit():
    # 回归：单文件不再有 6000 字符上限，放得下就送全文。
    body = "def create_claim():\n    return 409\n" * 700   # 22400 字符
    sections = artifact_sections([ArtifactText("app.py", body)], 48000)
    assert sections == [f"### app.py\n{body}"]


def test_quality_artifacts_clipped_with_notice_when_over_budget():
    # 放不下：小文件全文，大文件按剩余额度截断并写明比例，副本只提一次，总量不超预算。
    big, small = "x" * 30000, "y" * 300
    sections = artifact_sections([
        ArtifactText("big.py", big), ArtifactText("handoffs/a/big.py", big), ArtifactText("small.py", small),
    ], 6000)
    assert f"### small.py\n{small}" in sections
    assert sum("x" * 1000 in section for section in sections) == 1   # 大文件只展示一份
    assert sum("handoffs/a/big.py 与 big.py 内容相同，不重复展示" in section for section in sections) == 1
    clipped = next(section for section in sections if section.startswith("### big.py"))
    assert big not in clipped and "共 30000 字符" in clipped and "不能认定通过" in clipped
    assert sum(estimate_tokens(section) for section in sections) <= 6000


def test_quality_execution_records_keep_last_executed_with_counts():
    # 同一成员、工具、目标只写最后一次实际执行的结果，其余各次以计数注明；被拒不算执行。
    lines = execution_records([
        make_record("dev", "test_browser", {"app_id": "dev-1", "cases": "[]"}, "succeeded",
                    {"browser": {"status": "passed", "cases": []}}),
        make_record("dev", "test_browser", {"app_id": "dev-1", "cases": '[{"name": "r1"}]'}, "denied", {},
                    "每条用例必须包含实际页面断言"),
        make_record("dev", "test_browser", {"app_id": "dev-1", "cases": '[{"name": "r1"}]'}, "failed",
                    {"browser": {"status": "failed", "cases": []}}, "实际页面检查未通过。"),
        make_record("dev", "test_browser", {"app_id": "dev-1", "cases": '[{"name": "r1"}]'}, "succeeded",
                    {"browser": {"status": "passed", "page_errors": [], "request_errors": [],
                                 "cases": [{"status": "passed", "assertions": 2}, {"status": "passed", "assertions": 3}]}}),
        make_record("release", "test_browser", {"app_id": "prod", "cases": '[{"name": "r4"}]'}, "denied", {},
                    "正式实例不允许浏览器动作"),
        make_record("release", "test_browser", {"app_id": "prod", "cases": '[{"name": "r4"}]'}, "denied", {},
                    "正式实例不允许浏览器动作"),
        make_record("qa", "test_script", {"test_file": "test_app.py"}, "failed", {}, "[WinError 2] 找不到文件"),
        make_record("qa", "test_script", {"test_file": "test_app.py"}, "succeeded",
                    {"tests_run": 17, "tests_passed": 17, "tests_failed": 0, "tests_errors": 0}),
    ])
    assert lines == [
        "dev × test_browser × dev-1：成功：页面检查通过，2 个用例，其中 2 个带断言（此前 3 次：只读观察×1、失败×1、被拒×1）",
        "release × test_browser × prod：全部 2 次被拒（未执行）：正式实例不允许浏览器动作",
        "qa × test_script × test_app.py：成功：17/17 项测试通过（此前 1 次：失败×1）",
    ]


def test_quality_records_survive_long_chat():
    # 回归：同群续作的长群聊挤不掉执行记录；执行记录排在群聊之前，装不下的群聊写明条数。
    chat = tuple(Message(f"m{i}", "conv", "qa", "QA 状态：我的工作区仍为空。" * 12) for i in range(40))
    records = (make_record("qa", "test_script", {"test_file": "test_app.py"}, "succeeded",
                           {"tests_run": 17, "tests_passed": 17, "tests_failed": 0, "tests_errors": 0}),)
    blob = capture_quality_input(messages=chat, tool_records=records)["artifacts"]
    assert "qa × test_script × test_app.py：成功：17/17 项测试通过" in blob
    assert blob.index("17/17 项测试通过") < blob.index("qa: QA 状态")  # 执行记录在群聊之前
    assert "条更早的消息因长度上限未展示" in blob


def test_quality_chat_most_recent_first_and_report_whole():
    # 群聊取最近的：协调者的最终报告完整送达（原先每条截 200 字符），更早的消息排在其后；
    # 用户消息已在"用户输入"中全量送出，群聊里不重复。
    report = "已结束：" + "结论有据可查。" * 80   # 484 字符
    captured = capture_quality_input(messages=(
        Message("m0", "conv", USER_ID, "请把报告写清楚"),
        Message("m1", "conv", "dev", "最早的进度"),
        Message("m2", "conv", "lead", report),
    ))
    blob = captured["artifacts"]
    assert report in blob
    assert blob.index(report) < blob.index("dev: 最早的进度")
    assert captured["user_inputs"] == ["请把报告写清楚"]
    assert "user: 请把报告写清楚" not in blob


def test_quality_budget_override():
    # 输入预算：构造参数 > 环境变量 > 默认值；非法值回落默认。
    from evaluation import service
    name = service.QUALITY_BUDGET_ENV
    previous = os.environ.get(name)
    try:
        os.environ[name] = "12345"
        assert RealEvaluator().max_input_tokens == 12345
        assert RealEvaluator(max_input_tokens=999).max_input_tokens == 999
        os.environ[name] = "abc"
        assert RealEvaluator().max_input_tokens == service.QUALITY_MAX_INPUT_TOKENS
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous
    assert RealEvaluator().max_input_tokens == service.QUALITY_MAX_INPUT_TOKENS


def test_quality_input_stays_within_budget():
    # 产物、执行记录、群聊都很长时按预算裁剪：合计不超预算（含小节之间的空行），且三类证据都留有份额。
    records = tuple(
        make_record("dev", "read_file", {"path": f"tasks/t/file{i}.py"}, "succeeded", {"text": "z" * 400})
        for i in range(30)
    )
    chat = tuple(Message(f"m{i}", "conv", "dev", f"progress update {i} " + "detail " * 40) for i in range(60))
    blob = capture_quality_input(
        messages=chat, tool_records=records, artifacts=make_artifacts(),
        store={"art-1": ("x" * 40000).encode("utf-8")}, max_input_tokens=1500,
    )["artifacts"]
    assert estimate_tokens("目标") + estimate_tokens(blob) <= 1500
    assert "### report.md" in blob and "不能认定通过" in blob            # 产物按额度截断并明示
    assert "dev × read_file × tasks/t/file29.py" in blob                 # 最新的执行记录保留
    assert "组更早的执行记录因长度上限未展示" in blob
    assert "dev: progress update 59" in blob and "条更早的消息因长度上限未展示" in blob


def test_quality_input_within_budget_on_random_inputs():
    # 固定种子的随机组合：产物、执行记录、群聊长短不一，预算有大有小，合计始终不超预算（含小节间的空行）。
    # 前提是任务目标与用户输入远小于预算：它们始终全量送出，不参与裁剪。
    rng = random.Random(20261213)
    for budget in (1500, 3000, 48000):
        for _ in range(60):
            artifacts = tuple(ArtifactRef(f"a{index}", "dev", f"f{index}.txt", "text/plain") for index in range(rng.randint(0, 5)))
            store = {ref.artifact_id: (rng.choice(("x", "中", "x中")) * rng.randint(0, 2500)).encode("utf-8") for ref in artifacts}
            records = tuple(
                make_record(rng.choice(("dev", "qa")), rng.choice(("read_file", "test_script")), {"path": f"p{index}"},
                            rng.choice(("succeeded", "failed", "denied")),
                            {"text": "y" * rng.randint(0, 600), "tests_run": 3, "tests_passed": 3})
                for index in range(rng.randint(0, 12))
            )
            chat = tuple(
                Message(f"m{index}", "conv", sender, ("说明" if sender == USER_ID else "detail ") * rng.randint(0, 300))
                for index, sender in enumerate(rng.choice(("dev", "qa", "lead", USER_ID)) for _ in range(rng.randint(0, 30)))
            )
            blob = capture_quality_input(messages=chat, tool_records=records, artifacts=artifacts, store=store,
                                         max_input_tokens=budget)["artifacts"]
            assert estimate_tokens("目标") + estimate_tokens(blob) <= budget, (budget, blob[:200])


def test_quality_artifact_sections_never_exceed_budget():
    # 回归（验证报告 R5）：被截断的文件集合连续增大时，每多一个文件就多一份说明，循环不能设固定轮数。
    files = [ArtifactText("big.py", "x" * 333331), ArtifactText("s2.py", "x" * 664), ArtifactText("s3.py", "x" * 618)]
    for budget in (600, 601, 603, 700, 900, 2000):
        sections = artifact_sections(files, budget)
        assert sum(estimate_tokens(section) + SEPARATOR_TOKENS for section in sections) <= budget, budget
    rng = random.Random(600)
    for _ in range(300):
        random_files = [ArtifactText(f"f{index}.py", "x" * rng.randint(0, 4000)) for index in range(rng.randint(1, 8))]
        budget = rng.randint(200, 3000)
        sections = artifact_sections(random_files + random_files[:1], budget)   # 末尾再放一个副本
        assert sum(estimate_tokens(section) + SEPARATOR_TOKENS for section in sections) <= budget, budget


def test_quality_unused_background_budget_goes_to_artifacts():
    # 执行记录与群聊没用完的额度让给产物：没有记录和群聊时，产物可以用到接近全部预算。
    body = ("x" * 10000).encode("utf-8")   # 约 3000 token
    blob = capture_quality_input(artifacts=make_artifacts(), store={"art-1": body}, max_input_tokens=8000)["artifacts"]
    assert "### report.md\n" + body.decode("utf-8") in blob and "因长度上限" not in blob


def test_quality_large_artifact_reaches_judge_end_to_end():
    # 端到端回归：默认预算下，超过 6000 字符的产物全文送达，执行记录排在长群聊之前。
    body = ("def create_claim():\n    return 409\n" * 700).encode("utf-8")   # 22400 字符
    chat = tuple(Message(f"m{i}", "conv", "qa", "QA 状态：我的工作区仍为空。" * 12) for i in range(40))
    records = (make_record("qa", "test_script", {"test_file": "test_app.py"}, "succeeded",
                           {"tests_run": 17, "tests_passed": 17, "tests_failed": 0, "tests_errors": 0}),)
    blob = capture_quality_input(messages=chat, tool_records=records, artifacts=make_artifacts(), store={"art-1": body})["artifacts"]
    assert "### report.md\n" + body.decode("utf-8") in blob and "因长度上限仅展示前" not in blob
    assert blob.index("17/17 项测试通过") < blob.index("qa: QA 状态")


def test_quality_chat_newest_message_cut_with_notice():
    # 最新一条单独放不下群聊额度时截断并注明；更早的消息省略并写明条数。
    report = "结论有据可查。" * 900   # 6300 字符，约 3800 token，超过群聊额度 2000
    blob = capture_quality_input(messages=(
        Message("m0", "conv", "dev", "最早的进度"), Message("m1", "conv", "lead", report),
    ))["artifacts"]
    assert report not in blob and "（该消息因长度上限截断）" in blob
    assert report[:3000] in blob   # 保留能放下的最长前缀
    assert "（另有 1 条更早的消息因长度上限未展示）" in blob and "dev: 最早的进度" not in blob


def make_quality_runtime(root, evaluator):
    """假 runtime：workflow 只回 make_completed_run，evaluator 可注入，root 为临时目录。"""
    run = make_completed_run(artifacts=make_artifacts())
    return types.SimpleNamespace(
        workflow=types.SimpleNamespace(get_run=lambda task_id: run),
        evaluator=evaluator,
        services=types.SimpleNamespace(
            local_tools=types.SimpleNamespace(
                read_evidence=read_from({"art-1": "报告正文".encode("utf-8")}),
            ),
        ),
        root=Path(root),
    )


def test_program_check_summary():
    # 面板第一行的展示口径：只换算展示，不改 metrics.json 字段。
    assert program_check_summary({"subtask_checks": []}) == dict(
        value="不适用", passed=0, counted=0, unchecked=0, total=0,
    )
    summary = program_check_summary({"subtask_checks": [dict(status="unverified", checks=[]) for _ in range(3)]})
    assert summary["value"] == "无程序核查"
    assert (summary["passed"], summary["counted"], summary["unchecked"], summary["total"]) == (0, 0, 3, 3)
    checked = dict(status="passed", checks=[dict(kind="script_test", status="passed")])
    summary = program_check_summary({"subtask_checks": [
        checked, dict(status="unverified", checks=[]), dict(status="unverified", checks=[]),
    ]})
    assert summary["value"] == "1/1（100%），另 2 项无程序核查"
    summary = program_check_summary({"subtask_checks": [
        dict(status="passed", checks=[dict(kind="x")]),
        dict(status="passed", checks=[dict(kind="x")]),
        dict(status="failed", checks=[dict(kind="x")]),
    ]})
    assert summary["value"] == "2/3（67%）"
    summary = program_check_summary({"subtask_checks": [checked, dict(status="failed", checks=[])]})
    assert summary["value"] == "1/2（50%）"   # failed 子任务即使没有检查项也计入分母
    summary = program_check_summary({"subtask_checks": [checked, dict(status="unverified", checks=[dict(kind="x")])]})
    assert summary["value"] == "1/2（50%）"   # unverified 但有检查项：计入分母、不算无程序核查
    assert summary["counted"] == 2 and summary["unchecked"] == 0 and summary["total"] == 2
    # 传 run：跑过核查类工具但没出结论（checks 为空）的子任务留在分母。
    checked_row = dict(subtask_id="s", agent_id="rel", status="passed", checks=[dict(kind="x")])
    summary = program_check_summary({"subtask_checks": [
        checked_row, dict(subtask_id="s", agent_id="rel", status="unverified", checks=[]),
    ]})
    assert summary["value"] == "1/1（100%），另 1 项无程序核查"   # 不传 run：无法区分，一律按无程序核查
    summary = program_check_summary({"subtask_checks": [
        checked_row, dict(subtask_id="s", agent_id="rel", status="unverified", checks=[]),
    ]}, make_completed_run(tool_records=(
        make_record("rel", "web_readiness", {"app_id": "local-test"}, "succeeded", {"browser": {"status": "unverified"}}),
    )))
    assert summary["value"] == "1/2（50%）"   # web_readiness 返回 unverified：跑过核查，计入分母
    assert summary["unchecked"] == 0 and summary["counted"] == 2
    summary = program_check_summary({"subtask_checks": [
        checked_row, dict(subtask_id="s", agent_id="rel", status="unverified", checks=[]),
    ]}, make_completed_run(tool_records=(
        make_record("rel", "web_readiness", {"app_id": "local-test"}, "succeeded", {"browser": {"status": "passed"}}),
    )))
    assert summary["value"] == "1/2（50%）"   # web_readiness 返回 passed 且 checks 为空：同样计入分母
    summary = program_check_summary({"subtask_checks": [
        checked_row, dict(subtask_id="s", agent_id="rel", status="unverified", checks=[]),
    ]}, make_completed_run(tool_records=(
        make_record("rel", "test_browser", {"app_id": "local-test"}, "succeeded", {"browser": {"status": "passed", "cases": []}}),
    )))
    assert summary["value"] == "1/2（50%）"   # test_browser 没带回 cases：也算跑过核查
    summary = program_check_summary({"subtask_checks": [
        checked_row, dict(subtask_id="s", agent_id="rel", status="unverified", checks=[]),
    ]}, make_completed_run(tool_records=(
        make_record("other", "web_readiness", {"app_id": "local-test"}, "succeeded", {"browser": {"status": "unverified"}}),
    )))
    assert summary["value"] == "1/1（100%），另 1 项无程序核查"   # (subtask_id, agent_id) 不匹配：仍算无程序核查
    summary = program_check_summary({"subtask_checks": [
        checked_row, dict(subtask_id="s", agent_id="rel", status="unverified", checks=[]),
    ]}, make_completed_run(tool_records=(
        make_record("rel", "run_script", {"script": "python app.py"}, "succeeded", {}),
    )))
    assert summary["value"] == "1/1（100%），另 1 项无程序核查"   # run_script 不生成检查项：不算跑过核查


def test_evaluate_quality_records_verdict():
    # 点击时评审一次：描述前缀被去掉，记录落盘 tasks/<task_id>/quality.json，load_quality 读回一致。
    with tempfile.TemporaryDirectory() as tmp:
        captured = {}

        def judge(goal, user_inputs, artifacts, expected):
            captured["goal"] = goal
            return True, "成稿与目标相符"

        runtime = make_quality_runtime(Path(tmp), RealEvaluator(judge=judge))
        record = evaluate_quality(runtime, "t")
        assert record["task_id"] == "t" and record["assessed_at"]
        assert record["status"] == "passed" and record["evidence"] == "成稿与目标相符"
        assert captured["goal"] == runtime.workflow.get_run("t").goal  # 评审输入取 run.goal
        assert (Path(tmp) / "tasks" / "t" / "quality.json").exists()
        assert load_quality(runtime, "t") == record
        runtime = make_quality_runtime(
            Path(tmp), RealEvaluator(judge=lambda *args: (False, "风险结论缺少依据")),
        )
        record = evaluate_quality(runtime, "t")
        assert record["status"] == "failed" and record["evidence"] == "风险结论缺少依据"


def test_evaluate_quality_failures_are_unavailable():
    # 评审器任何失败都降级为 unavailable（fail-soft，不向外抛），仍落盘记录。
    with tempfile.TemporaryDirectory() as tmp:
        def broken(goal, user_inputs, artifacts, expected):
            raise RuntimeError("未配置 DEEPSEEK_API_KEY")

        record = evaluate_quality(make_quality_runtime(Path(tmp), RealEvaluator(judge=broken)), "t")
        assert record["status"] == "unavailable"
        assert record["evidence"].startswith("质量评估未完成：")

        class ExplodingEvaluator:
            def evaluate_case(self, case, run, read_evidence):
                raise ValueError("未知判定规则：quality_llm")

        record = evaluate_quality(make_quality_runtime(Path(tmp), ExplodingEvaluator()), "t")
        assert record["status"] == "unavailable"
        assert record["evidence"].startswith("质量评估未完成：")
        assert "不支持" in record["evidence"]   # 没有 quality_verdict 方法：按不支持质量评审降级

        class BoomingEvaluator:
            def quality_verdict(self, criterion, run, read_evidence):
                raise ValueError("boom")

        record = evaluate_quality(make_quality_runtime(Path(tmp), BoomingEvaluator()), "t")
        assert record["status"] == "unavailable"
        assert record["evidence"].startswith("质量评估未完成：")


def test_evaluate_quality_does_not_infer_status_from_evidence():
    # 三态由 quality_verdict 直接返回：judge 判 failed 时，证据即使以“质量评估未完成：”开头
    # 也保持 failed，原文落盘，不被改判 unavailable 或剥掉前缀。
    with tempfile.TemporaryDirectory() as tmp:
        record = evaluate_quality(make_quality_runtime(
            Path(tmp),
            RealEvaluator(judge=lambda *args: (False, "质量评估未完成：产物被截断，无法判断")),
        ), "t")
        assert record["status"] == "failed"
        assert record["evidence"] == "质量评估未完成：产物被截断，无法判断"


def test_load_quality_rejects_bad_records():
    # 文件不存在、非法 JSON、task_id 不匹配、status 超出词表 → 一律 None。
    with tempfile.TemporaryDirectory() as tmp:
        runtime = make_quality_runtime(
            Path(tmp), RealEvaluator(judge=lambda *args: (True, "成稿与目标相符")),
        )
        directory = Path(tmp) / "tasks" / "t"
        path = directory / "quality.json"
        assert load_quality(runtime, "t") is None   # 文件不存在
        directory.mkdir(parents=True)
        path.write_text("不是 JSON", encoding="utf-8")
        assert load_quality(runtime, "t") is None   # 内容不是合法 JSON
        record = evaluate_quality(runtime, "t")
        path.write_text(json.dumps({**record, "task_id": "other"}, ensure_ascii=False), encoding="utf-8")
        assert load_quality(runtime, "t") is None   # task_id 不匹配
        path.write_text(json.dumps({**record, "status": "maybe"}, ensure_ascii=False), encoding="utf-8")
        assert load_quality(runtime, "t") is None   # status 不在词表
        path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        assert load_quality(runtime, "t") == record


def test_quality_status_html():
    # 状态 HTML 只含固定词表与颜色，不含评审证据。
    record = dict(task_id="t", status="passed", evidence="不该出现在状态里的依据",
                  assessed_at="2026-11-15T10:00:00+00:00")
    html = quality_status_html(record)
    assert "通过" in html and "#1f8f4e" in html
    assert "不该出现在状态里的依据" not in html


def main():
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"evaluation 自检全部通过：{len(tests)} 项")
    return 0




if __name__ == "__main__":
    raise SystemExit(main())

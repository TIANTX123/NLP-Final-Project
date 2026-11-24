"""evaluation 自检：离线验证用例驱动、四种判定规则、指标口径与异常隔离。

运行（仓库根目录）：
    conda run -n NLPmultiAgents python -m evaluation.test_evaluator
也兼容 pytest 收集。全部用例离线：workflow 用假实现，不发网络请求。
"""

import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from contracts import (
    AgentSpec, ArtifactRef, Conversation, HumanReply, HumanRequest, Message, Participant,
    TaskRun, TaskUpdate, ToolRecord, ToolRequest, ToolResult,
)
from evaluation.auto_criteria import auto_case
from evaluation.mid_test import load_mid_test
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


def make_completed_run(messages=(), artifacts=(), status="completed", error=None):
    return TaskRun(
        task_id="t", goal="目标", status=status,
        assigned_at=datetime(2026, 11, 15, 10, 0, 0),
        final_output_at=datetime(2026, 11, 15, 10, 0, 5),
        ended_at=None, human_wait_seconds=0.0, messages=messages, subtasks=(),
        tool_records=(), artifacts=artifacts, summary="完成", error=error,
        recalled_memory_ids=(), memory_updates=(), memory_errors=(),
    )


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
    assert history_lines and all(len(line) <= 250 for line in history_lines)  # 每条历史已截断
    assert result.checks[0].passed  # judge 判定通过（仅展示）
    assert not result.goal_passed  # 无机械检查项时不构成 goal 通过，质量判定不影响


def main():
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"evaluation 自检全部通过：{len(tests)} 项")
    return 0




if __name__ == "__main__":
    raise SystemExit(main())

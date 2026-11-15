# 自动评测模块说明（成员 D）

> **具体实现类为 `RealEvaluator`**——本目录的 `Evaluator` 只是 `typing.Protocol` 接口本体（方法体为 `...`）。评测入口（`main.py`、`streamlit_app.py`、课程评测）必须传入 `evaluation/service.py:RealEvaluator()` 的**实例**；误传 Protocol 类本身，运行期只会得到空方法。契约文档以接口名指称，未写明具体类名，装配时认准 `RealEvaluator`。

职责：运行证据核验与批量指标。五个 dataclass（`Criterion` / `EvaluationCase` / `CheckResult` / `CaseResult` / `EvaluationSummary`）属于契约，不要改动。

## 三个方法

| 方法 | 职责 |
| --- | --- |
| `run_suite(cases, workflow, read_evidence, answer_request)` | 打开群聊（参与者常量见下文）→ 每条用例 `start_task` → 循环 `run_until_blocked`（上限 20 轮），pending 的 `HumanRequest` 逐个经 `answer_request` 答复并 `submit_reply` → `get_run` → `evaluate_case`；单条用例异常被隔离为失败的 `CaseResult`，不拖垮整个套件 |
| `evaluate_case(case, run, read_evidence)` | 按 `criteria` 的规则核验工具记录与产物（经 `read_evidence` 读取实际文件），生成 `checks` 与各项指标 |
| `summarize(results)` | 汇总目标/子任务完成率；分母为 0 时对应值为 `None` |

## 判定规则词表

| 规则 | `expected` 形状 | 判定 |
| --- | --- | --- |
| `tool_succeeded` | 工具名字符串 | `run.tool_records` 中该工具任一记录 `status == "succeeded"` |
| `artifact_equals` | `{"name": ..., "text": ...}` | 产物经 `read_evidence` 读取、UTF-8 解码后与 `text` 完全一致 |
| `artifact_contains` | `{"name": ..., "text": ...}` | 产物文本包含 `text` |
| `artifact_exists` | `{"name": ...}` 或名字符串 | `run.artifacts` 中存在同名产物 |

未知规则抛 `ValueError("未知判定规则：…")`，在 `run_suite` 中被隔离为该用例失败。`Criterion` 构造示例：

```python
Criterion("report", "摘要内容正确", "report", "artifact_equals",
          {"name": "report.md", "text": "# 摘要\n…"})
```

## 指标口径

- `goal_passed` = 存在检查项 ∧ `run.status == "completed"` ∧ 全部检查通过（`partial` 不算通过）。
- `elapsed_seconds` = `run.final_output_at - run.assigned_at`；缺最终输出时为 `None` 并写 `failure_reason`。
- `human_wait_seconds` 原样透传（由工作流在 `submit_reply` 时累计）。
- 子任务维度：`scope != "goal"` 的检查项按 `scope` 分组，组内全部通过才计 1，`subtasks_total` 为不同 `scope` 数。
- 以上口径与 `demo/evaluate.py:DemoEvaluator` 一致。

## 参与者约定

```python
USER_ID = "user"
COORDINATOR_ID = "coordinator"
AGENT_IDS = ("coordinator", "researcher", "writer")
```

评测入口装配 workflow 时，用户 id 与各 agent id 必须与此一致，`run_suite` 才能正确开群聊并调度。课程发布的封闭测试集按本模块当前形态零改动可跑（预期值与判定规则留在本模块）。

## 环境说明（复现环境）

> 作者开发机的环境（conda 环境名、密钥注入方式、shell 配置、本地路径等）均为本机专属，不在此记录、也不构成复现前提；请完全按本节从零搭建。

- 纯离线、纯标准库：不需要 DeepSeek key，不需要 `streamlit`、`ddgs`，**无任何第三方依赖**。
- Python **3.10**（实测 `3.10.22`；代码使用 PEP 604 类型语法，最低 3.10）。
- 运行命令：`conda run -n <你的环境名> python -m evaluation.test_evaluator`；不用 conda 时，任意 Python 3.10 环境直接 `python -m evaluation.test_evaluator` 等价。
- 自检通过的版本组合：Python `3.10.22`（2026-11-15）。

## 运行自检

| 命令 | 网络 | 说明 |
| --- | --- | --- |
| `python -m evaluation.test_evaluator` | 离线 | 8 项：参与者约定、审批答复时序、四种判定规则、权限错误降级、goal 需 completed、缺最终输出、summarize 的 None 分母、未知规则隔离 |

兼容 pytest 收集。

---

# Automated Evaluation Module Guide (Member D)

> **The concrete class is `RealEvaluator`** — `Evaluator` in this directory is only a `typing.Protocol` interface (method bodies are `...`). Evaluation entries (`main.py`, `streamlit_app.py`, the course grader) must pass an **instance of `evaluation/service.py:RealEvaluator()`**; passing the Protocol class itself yields empty `...` methods at runtime. The contract docs refer to interface names only — wire up `RealEvaluator`.

Scope: run-evidence verification and batch metrics. The five dataclasses (`Criterion` / `EvaluationCase` / `CheckResult` / `CaseResult` / `EvaluationSummary`) are contracts — do not modify them.

## The three methods

| Method | Responsibility |
| --- | --- |
| `run_suite(cases, workflow, read_evidence, answer_request)` | Opens a group chat (participant constants below) → per case `start_task` → loops `run_until_blocked` (cap 20 rounds), answering each pending `HumanRequest` via `answer_request` and `submit_reply` → `get_run` → `evaluate_case`; an exception in one case is isolated into a failed `CaseResult` without breaking the suite |
| `evaluate_case(case, run, read_evidence)` | Verifies tool records and artifacts against the `criteria` rules (reading real files via `read_evidence`), producing `checks` and the metrics |
| `summarize(results)` | Aggregates goal/subtask completion rates; a rate is `None` when its denominator is zero |

## Rule vocabulary

| Rule | `expected` shape | Verdict |
| --- | --- | --- |
| `tool_succeeded` | tool-name string | any `run.tool_records` row for that tool has `status == "succeeded"` |
| `artifact_equals` | `{"name": ..., "text": ...}` | artifact read via `read_evidence`, UTF-8 decoded, exactly equals `text` |
| `artifact_contains` | `{"name": ..., "text": ...}` | artifact text contains `text` |
| `artifact_exists` | `{"name": ...}` or a name string | `run.artifacts` contains an artifact with that name |

An unknown rule raises `ValueError("未知判定规则：…")`, which `run_suite` isolates as a failed case. `Criterion` example:

```python
Criterion("report", "摘要内容正确", "report", "artifact_equals",
          {"name": "report.md", "text": "# 摘要\n…"})
```

## Metric definitions

- `goal_passed` = checks exist ∧ `run.status == "completed"` ∧ all checks passed (`partial` does not count).
- `elapsed_seconds` = `run.final_output_at - run.assigned_at`; `None` when the final output is missing, with `failure_reason` recorded.
- `human_wait_seconds` is passed through verbatim (accumulated by the workflow on `submit_reply`).
- Subtask dimension: checks with `scope != "goal"` are grouped by `scope`; a group counts 1 only if all its checks pass; `subtasks_total` is the number of distinct scopes.
- These definitions match `demo/evaluate.py:DemoEvaluator`.

## Participant conventions

```python
USER_ID = "user"
COORDINATOR_ID = "coordinator"
AGENT_IDS = ("coordinator", "researcher", "writer")
```

When assembling the workflow, the evaluation entry must use the same user id and agent ids, so `run_suite` can open the group chat and dispatch correctly. The course's closed test set runs against this module unmodified (expected values and rules live in this module).

## Environment (reproduction)

> The author's development machine setup (conda env name, key injection method, shell config, local paths) is machine-specific and intentionally not documented here; it is not a prerequisite for reproduction. Build from scratch exactly as described in this section.

- Fully offline, standard library only: no DeepSeek key, no `streamlit`, no `ddgs` — **zero third-party dependencies**.
- Python **3.10** (verified on `3.10.22`; the code uses PEP 604 type syntax, so 3.10 is the floor).
- Command: `conda run -n <your env name> python -m evaluation.test_evaluator`; without conda, any Python 3.10 environment is equivalent via plain `python -m evaluation.test_evaluator`.
- Verified version combination: Python `3.10.22` (2026-11-15).

## Self-checks

| Command | Network | Coverage |
| --- | --- | --- |
| `python -m evaluation.test_evaluator` | offline | 8 checks: participant conventions, approval reply sequencing, the four rules, permission-error degradation, goal requires completed, missing final output, summarize None denominators, unknown-rule isolation |

Collectable by pytest.

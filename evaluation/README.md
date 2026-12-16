# 自动评测模块说明（成员 D）

> **具体实现类为 `RealEvaluator`**——本目录的 `Evaluator` 只是 `typing.Protocol` 接口本体（方法体为 `...`）。评测入口（`main.py`、`streamlit_app.py`、课程评测）必须传入 `evaluation/service.py:RealEvaluator()` 的**实例**；误传 Protocol 类本身，运行期只会得到空方法。契约文档以接口名指称，未写明具体类名，装配时认准 `RealEvaluator`。

职责：运行证据核验与批量指标。五个 dataclass（`Criterion` / `EvaluationCase` / `CheckResult` / `CaseResult` / `EvaluationSummary`）属于契约，不要改动；判定词表只增不改。

## 三个方法

| 方法 | 职责 |
| --- | --- |
| `run_suite(cases, workflow, read_evidence, answer_request, *, rosters=None)` | 按名单取参与者并分组开群：名单相同的相邻用例复用同一群聊（同场景 Task1→Task2 同群续作），名单变化即开新群 → 每条用例 `start_task`（协调者 = 名单第一个 agent）→ 循环 `run_until_blocked`（上限 20 轮），pending 的 `HumanRequest` 逐个经 `answer_request` 答复并 `submit_reply` → `get_run` → `evaluate_case`；单条用例异常被隔离为失败的 `CaseResult`（子任务总数按 `case.criteria` 保留、全部计为未完成，不丢分母），不拖垮整个套件 |
| `evaluate_case(case, run, read_evidence)` | 按 `criteria` 的规则核验工具记录与产物（经 `read_evidence` 读取实际文件），生成 `checks` 与各项指标；机械规则判定完成，质量规则仅展示 |
| `summarize(results)` | 汇总目标/子任务完成率；分母为 0 时对应值为 `None` |

## 判定规则词表

| 规则 | `expected` 形状 | 判定 |
| --- | --- | --- |
| `tool_succeeded` | 工具名字符串 | `run.tool_records` 中该工具任一记录 `status == "succeeded"` |
| `task_completed` | 不使用 | `run.status == "completed"`（开放任务的机械完成判定） |
| `artifact_equals` | `{"name": ..., "text": ...}` | 产物经 `read_evidence` 读取、UTF-8 解码后与 `text` 完全一致 |
| `artifact_contains` | `{"name": ..., "text": ...}` | 产物文本包含 `text` |
| `artifact_exists` | `{"name": ...}` 或名字符串 | `run.artifacts` 中存在同名产物 |
| `quality_llm` | `{"title": ..., "focus": ...}`（focus：software / news / investment / slides / general） | **仅展示，不参与 `goal_passed` 与子任务计数**。输入 = goal + 用户输入（`run.messages` 中 user 的消息）+ 产物全文（经 `read_evidence` 读取），DeepSeek 独立评估，输出 JSON 判定与证据；`focus` 决定验收重点提示（对应四类验收点：预约功能 / 新闻事实来源 / 投资依据风险 / HTML 幻灯片内容与翻页）。评估失败 fail-closed（该检查记未通过、附原因），机械判定不受影响。输入按 token 预算装配（英文字符约 0.3、中文字符约 0.6；预算默认 48000，可用环境变量 `NLP_QUALITY_MAX_INPUT_TOKENS` 或构造参数 `max_input_tokens` 覆盖）。展示顺序：① 产物——内容相同的副本只展示一次，放得下则全文；放不下时在放不下的文件间均分额度（放得下的文件仍送全文），并写明“共 N 字符、展示约 P%”，额度耗尽后的文件写明未展示；② 执行记录（额度上限 4000）——同一成员、工具、目标只列最后一次实际执行的结果，其余各次以计数注明，被拒表示未执行，只读观察不构成功能验证；③ 群聊（额度上限 2000；同群续作含前序任务历史）——最近的在前，每条完整送，只有最新一条单独放不下时截断并注明，其余装不下的写明条数，仅作背景。额度先分给②③（各按上限），剩余的全部给①，所以产物再大、群聊再长也挤不掉执行记录，②③没用完的额度也不会闲置。预算约束的是这三段里可裁剪的内容；任务目标、用户输入、固定标题（约 90 token）和每个未展示文件的一行说明（约 20 token）始终送出，预算小于这些内容时总量会超出。交付判定以产物小节为准，对话中提到的其他文件不构成交付证据 |

词表只增不改：新增规则不影响现有机械规则，课程发布的封闭测试集零改动可跑。质量评审可注入：`RealEvaluator(judge=...)` 替换评审函数供离线自检。

`Criterion` 构造示例：

```python
Criterion("report", "摘要内容正确", "report", "artifact_equals",
          {"name": "report.md", "text": "# 摘要\n…"})
```

## 指标口径

- `goal_passed` = 存在机械检查项 ∧ `run.status == "completed"` ∧ 机械检查全部通过（`partial` 不算通过；质量检查不参与）。
- `elapsed_seconds` = `run.final_output_at - run.assigned_at`；缺最终输出时为 `None` 并写 `failure_reason`。
- `human_wait_seconds` 原样透传（由工作流在 `submit_reply` 时累计）。
- 子任务维度：机械规则中 `scope != "goal"` 的检查项按 `scope` 分组，组内全部通过才计 1，`subtasks_total` 为不同 `scope` 数；质量规则不进分组。
- 启动/单例失败：`subtasks_total` 按 `case.criteria` 保留、`subtasks_passed = 0`（不丢分母）。
- 完成判定口径与 `demo/evaluate.py:DemoEvaluator` 一致（demo 无质量规则）。

## 参与者名单与分组

`run_suite` 为每条用例取名单，回退链：`rosters` 显式参数（键为 case_id，值为该用例所属群的 agent 名单）→ `workflow.agents.list_agents()`（B 的名单服务）→ 旧三角色兜底：

```python
USER_ID = "user"
AGENT_IDS = ("coordinator", "researcher", "writer")  # 兜底名单，对齐 demo/scenarios.py
```

协调者取名单第一个 agent。名单相同的相邻用例复用同一群聊（同场景 Task1→Task2 同群续作）；名单变化即开新群。评测入口装配 workflow 时，用户 id 与各 agent id 必须与名单一致，`run_suite` 才能正确开群聊并调度。

## Mid_Test 场景装载器

`evaluation/mid_test.py:load_mid_test(directory)` 把课程发布的多场景 md（`scenario_*/01_role_initialization.md` 的 Agent ID 表 + `0N_task_N.md` 的 ```text 围栏块）装为 `(cases, rosters)`：每条任务一个用例（`task_completed` 机械完成 + `quality_llm` 质量展示），`focus` 按任务目标关键词归类验收提示；`rosters` 供 `run_suite(rosters=...)` 实现同群续作与分群。机制通用化，不绑定具体场景数量与命名；测试集目录由调用方/验证显式传入，不写入代码。

```python
from evaluation.mid_test import load_mid_test
from evaluation.service import RealEvaluator

cases, rosters = load_mid_test(mid_test_dir)  # 目录由调用方传入，本机路径不进代码
summary = RealEvaluator().run_suite(cases, workflow, read_evidence, answer_request, rosters=rosters)
```

## 验收条件自动生成

`evaluation/auto_criteria.py:auto_case(case_id, goal, *, title=None)` 为任意已结束任务构造默认验收条件：`task_completed` 机械完成判定 + `quality_llm` 质量评审（仅展示，不参与 `goal_passed` 与子任务计数），`focus` 复用 Mid_Test 装载器的关键词归类，`title` 缺省取 `case_id`。`quality_criterion(case_id, goal, *, title=None)` 单独返回其中的质量评审判据，页面「质量评估（LLM）」的按需评审（见下节）即基于它；`auto_case` 目前只用于离线自检，尚无生产调用方，页面的按需评审只用 `quality_criterion`。需要自定义 artifact 级机械规则时仍可用手写 JSON 表单覆盖。

```python
from evaluation.auto_criteria import auto_case
from evaluation.service import RealEvaluator

case = auto_case(task_id, run.goal)
result = RealEvaluator().evaluate_case(case, run, read_evidence)
```

## 面板汇总与按需质量评审

- `evaluation/panel.py:program_check_summary(report, run=None)` 把 `collect_metrics` 返回的报告换算成面板第一行的程序核查汇总（`dict(value, passed, counted, unchecked, total)`）：没有委派子任务显示「不适用」；没有任何子任务带可适用的程序核查显示「无程序核查」；否则显示「通过数/计入数（百分比）」，有未被核查的子任务时追加「，另 N 项无程序核查」。执行失败（`status` 为 `failed`）的子任务、以及跑过核查类工具（`test_script` / `test_browser` / `html_readiness` / `web_readiness`）但没有得出结论的子任务即使没有检查项也计入分母；只有从未运行核查类工具且未验证（`checks` 为空且 `status` 为 `unverified`）的子任务才算无程序核查、不计入分母。不传 `run` 时无法区分「跑过核查但没出结论」与「从未跑过核查」，一律按无程序核查处理。纯函数：不读文件、不调用模型、不落盘，传入 `run` 时只读取它的工具记录；只改变展示，不改变 metrics.json 的任何字段。
- `evaluation/quality.py` 提供按需质量评审：`evaluate_quality(runtime, task_id)` 只在页面显式点击时运行一次模型评审（复用 `quality_llm` 规则与 `RealEvaluator(judge=...)` 注入点），结果以三态落盘 `tasks/<task_id>/quality.json`——passed（通过）/ failed（未通过）/ unavailable（评估未完成）；三态由 `RealEvaluator.quality_verdict` 直接返回，不从证据文本反推，评审器抛出任何异常时降级为 unavailable 落盘，不向外抛；`load_quality(runtime, task_id)` 读取已落盘记录，文件缺失、不可读、非法 JSON 或内容不符（`task_id` 不匹配、`status` 不在词表、`evidence` 不是字符串）时返回 `None`；`quality_status_html(record)` 输出状态文字的 HTML 片段（固定词表与颜色，不含评审证据）。评审结果只写入 quality.json，不进入 metrics.json，不影响程序核查与总体目标判定。

## 环境说明（复现环境）

> 作者开发机的环境（conda 环境名、密钥注入方式、shell 配置、本地路径等）均为本机专属，不在此记录、也不构成复现前提；请完全按本节从零搭建。

- 纯标准库实现，**无任何第三方依赖**。
- 机械规则完全离线。质量规则 `quality_llm` 需 DeepSeek key：`export DEEPSEEK_API_KEY=<你的key>`；未配置时该检查 fail-closed（记未通过、附原因），机械判定与整体推进不受影响。key 只从环境变量读取，绝不提交仓库或打印明文。
- 质量评审输入预算默认 48000 token。模型上下文或成本不同时可覆盖：`export NLP_QUALITY_MAX_INPUT_TOKENS=<正整数>`；构造参数 `RealEvaluator(max_input_tokens=...)` 优先于环境变量，空值或非法值回落默认。
- Python **3.10**（实测 `3.10.22`；代码使用 PEP 604 类型语法，最低 3.10）。
- 运行命令：`conda run -n <你的环境名> python -m evaluation.test_evaluator`；不用 conda 时，任意 Python 3.10 环境直接 `python -m evaluation.test_evaluator` 等价。
- 自检通过的版本组合：Python `3.10.22`（2026-11-15）。

## 运行自检

| 命令 | 网络 | 说明 |
| --- | --- | --- |
| `python -m evaluation.test_evaluator` | 离线 | 41 项：参与者约定、名单回退链、rosters 分组与同群续作、启动失败保留分母、判定规则（含 `task_completed` 与 `quality_llm` 的展示语义）、质量评审注入与 fail-closed、权限错误降级、goal 需 completed、缺最终输出、summarize 的 None 分母、未知规则隔离、Mid_Test 装载器（同构临时目录，不依赖真实测试集路径）、auto_case 自动判据（形状与 focus 归类、端到端展示语义）、质量上下文装配（产物优先、群聊仅作背景排在产物之后）、质量输入预算（token 估算、均分额度、副本只送一次、放得下送全文、超预算截断并明示、执行记录归并、长群聊挤不掉执行记录、群聊最近在前且最终报告完整、预算覆盖、超预算时各段合计不超预算、随机组合下合计不超预算、被截断文件连续增多时不超预算、没用完的背景额度让给产物、端到端全文送达、最新一条单独放不下时截断并注明）、面板程序核查汇总（展示口径、不改 metrics.json）、按需质量评审记录（落盘 quality.json 三态、评审器异常降级、坏记录拒绝、状态 HTML、证据文本不影响三态判定） |

兼容 pytest 收集。

---

# Automated Evaluation Module Guide (Member D)

> **The concrete class is `RealEvaluator`** — `Evaluator` in this directory is only a `typing.Protocol` interface (method bodies are `...`). Evaluation entries (`main.py`, `streamlit_app.py`, the course grader) must pass an **instance of `evaluation/service.py:RealEvaluator()`**; passing the Protocol class itself yields empty `...` methods at runtime. The contract docs refer to interface names only — wire up `RealEvaluator`.

Scope: run-evidence verification and batch metrics. The five dataclasses (`Criterion` / `EvaluationCase` / `CheckResult` / `CaseResult` / `EvaluationSummary`) are contracts — do not modify them; the rule vocabulary only grows.

## The three methods

| Method | Responsibility |
| --- | --- |
| `run_suite(cases, workflow, read_evidence, answer_request, *, rosters=None)` | Resolves each case's roster and opens conversations grouped by roster: adjacent cases with the same roster reuse one conversation (same-scenario Task1→Task2 continuation); a roster change opens a new group → per case `start_task` (coordinator = first agent of the roster) → loops `run_until_blocked` (cap 20 rounds), answering each pending `HumanRequest` via `answer_request` and `submit_reply` → `get_run` → `evaluate_case`; an exception in one case is isolated into a failed `CaseResult` (the subtask total from `case.criteria` is preserved and all counted incomplete — no lost denominator) without breaking the suite |
| `evaluate_case(case, run, read_evidence)` | Verifies tool records and artifacts against the `criteria` rules (reading real files via `read_evidence`), producing `checks` and the metrics; mechanical rules decide completion, quality rules are display-only |
| `summarize(results)` | Aggregates goal/subtask completion rates; a rate is `None` when its denominator is zero |

## Rule vocabulary

| Rule | `expected` shape | Verdict |
| --- | --- | --- |
| `tool_succeeded` | tool-name string | any `run.tool_records` row for that tool has `status == "succeeded"` |
| `task_completed` | unused | `run.status == "completed"` (mechanical completion for open tasks) |
| `artifact_equals` | `{"name": ..., "text": ...}` | artifact read via `read_evidence`, UTF-8 decoded, exactly equals `text` |
| `artifact_contains` | `{"name": ..., "text": ...}` | artifact text contains `text` |
| `artifact_exists` | `{"name": ...}` or a name string | `run.artifacts` contains an artifact with that name |
| `quality_llm` | `{"title": ..., "focus": ...}` (focus: software / news / investment / slides / general) | **Display-only: excluded from `goal_passed` and subtask counting.** Input = goal + user inputs (user messages in `run.messages`) + full artifact texts (via `read_evidence`); judged independently by DeepSeek, returning a JSON verdict with evidence. `focus` selects the acceptance-point hint (four agreed points: booking function / news facts & sources / investment rationale & risks / HTML slide content & pagination). Evaluation failures fail closed (the check records failed with a reason); mechanical verdicts are unaffected. Input is assembled under a token budget (about 0.3 token per English character and 0.6 per Chinese character; 48000 by default, overridable through the `NLP_QUALITY_MAX_INPUT_TOKENS` environment variable or the `max_input_tokens` constructor argument). Display order: (1) artifacts — byte-identical copies are shown once; a file is sent in full when it fits, otherwise the files that do not fit share the allowance equally (files that still fit are sent whole) with an explicit “N characters in total, about P% shown” note, and files left without allowance are named as not shown; (2) execution records (cap 4000) — per member, tool and target only the last actually executed result is listed, the other attempts are counted, a denied call means not executed, and observation-only runs do not count as functional verification; (3) chat (cap 2000; includes earlier tasks under same-group continuation) — most recent first, each message sent in full; only when the newest message alone does not fit is it clipped with a note, and the number of other omitted messages is stated; background only. Allowance is assigned to (2) and (3) first, each up to its cap, and everything left goes to (1), so neither large artifacts nor a long chat can evict execution records and unused allowance is never left idle. The budget bounds the clippable content of these three parts; the goal, user inputs, fixed headings (about 90 tokens) and the one-line note for each file that is not shown (about 20 tokens) are always sent, so the total exceeds the budget when the budget is smaller than that. Delivery verdicts are based on the artifact sections; filenames mentioned in chat do not count as deliverables |

The vocabulary only grows: new rules do not change the existing mechanical ones, and the course's closed test set runs unmodified. Quality judging is injectable: `RealEvaluator(judge=...)` replaces the judge for offline self-checks.

`Criterion` example:

```python
Criterion("report", "Summary content correct", "report", "artifact_equals",
          {"name": "report.md", "text": "# Summary\n…"})
```

## Metric definitions

- `goal_passed` = at least one mechanical check ∧ `run.status == "completed"` ∧ all mechanical checks passed (`partial` does not count; quality checks are excluded).
- `elapsed_seconds` = `run.final_output_at - run.assigned_at`; `None` when the final output is missing, with `failure_reason` recorded.
- `human_wait_seconds` is passed through verbatim (accumulated by the workflow on `submit_reply`).
- Subtask dimension: mechanical checks with `scope != "goal"` are grouped by `scope`; a group counts 1 only if all its checks pass; `subtasks_total` is the number of distinct scopes. Quality rules never enter the grouping.
- Start/single-case failures: `subtasks_total` is preserved from `case.criteria` with `subtasks_passed = 0` (no lost denominator).
- These completion definitions match `demo/evaluate.py:DemoEvaluator` (the demo has no quality rules).

## Rosters and grouping

`run_suite` resolves each case's roster via the fallback chain: explicit `rosters` argument (keyed by case_id, value = the agent roster of the case's conversation) → `workflow.agents.list_agents()` (B's roster service) → the legacy triple as last resort:

```python
USER_ID = "user"
AGENT_IDS = ("coordinator", "researcher", "writer")  # fallback roster, aligned with demo/scenarios.py
```

The coordinator is the first agent of the roster. Adjacent cases with the same roster share one conversation (same-scenario Task1→Task2 continuation); a roster change opens a new conversation. The evaluation entry must assemble the workflow with the same user id and agent ids as the roster, so `run_suite` can open chats and dispatch correctly.

## Mid_Test scenario loader

`evaluation/mid_test.py:load_mid_test(directory)` loads the course's multi-scenario markdown (the Agent ID table in `scenario_*/01_role_initialization.md` plus the ```text fenced goal in `0N_task_N.md`) into `(cases, rosters)`: one case per task (`task_completed` mechanical completion + `quality_llm` display-only quality), with `focus` classified from the task goal keywords; `rosters` feeds `run_suite(rosters=...)` for same-group continuation and grouping. The mechanism is generic — not bound to specific scenario counts or names; the test-set directory is passed in explicitly by the caller/verification step, never hard-coded.

```python
from evaluation.mid_test import load_mid_test
from evaluation.service import RealEvaluator

cases, rosters = load_mid_test(mid_test_dir)  # directory supplied by the caller; no machine paths in code
summary = RealEvaluator().run_suite(cases, workflow, read_evidence, answer_request, rosters=rosters)
```

## Auto acceptance criteria

`evaluation/auto_criteria.py:auto_case(case_id, goal, *, title=None)` builds default acceptance criteria for any finished task: `task_completed` mechanical completion + `quality_llm` display-only quality review (excluded from `goal_passed` and subtask counting), with `focus` classified by the same keywords as the Mid_Test loader; `title` defaults to `case_id`. `quality_criterion(case_id, goal, *, title=None)` returns just the quality-review criterion; the page's on-demand “质量评估（LLM）” review (next section) is built on it, while `auto_case` is currently used only by the offline self-check and has no production callers — the page's on-demand review uses only `quality_criterion`. The manual JSON form remains available for custom artifact-level mechanical rules.

```python
from evaluation.auto_criteria import auto_case
from evaluation.service import RealEvaluator

case = auto_case(task_id, run.goal)
result = RealEvaluator().evaluate_case(case, run, read_evidence)
```

## Panel summary and on-demand quality review

- `evaluation/panel.py:program_check_summary(report, run=None)` converts the report returned by `collect_metrics` into the panel's first-line program-check summary (`dict(value, passed, counted, unchecked, total)`): no delegated subtasks → “不适用” (not applicable); no subtask with an applicable program check → “无程序核查” (no program check); otherwise “通过数/计入数（百分比）” (passed/counted (percent)), and when some subtasks were not checked, “，另 N 项无程序核查” (N more without a program check) is appended. Failed subtasks (`status` = `failed`) and subtasks that ran a check tool (`test_script` / `test_browser` / `html_readiness` / `web_readiness`) without reaching a verdict stay in the denominator even without checks; only subtasks that never ran a check tool and are unverified (`checks` empty and `status` = `unverified`) count as unchecked and leave the denominator. Without `run` the two cases cannot be told apart, so everything is treated as having no program check. Pure function: no file reads, no model calls, no disk writes — when `run` is given it only reads its tool records; display only — it never changes any field of metrics.json.
- `evaluation/quality.py` provides the on-demand quality review: `evaluate_quality(runtime, task_id)` runs the model review exactly once, only when the page is explicitly clicked (reusing the `quality_llm` rule and the `RealEvaluator(judge=...)` injection point), and persists a three-state record to `tasks/<task_id>/quality.json` — passed / failed / unavailable; the three states are returned directly by `RealEvaluator.quality_verdict`, never inferred from the evidence text, and any exception from the evaluator degrades to unavailable without propagating; `load_quality(runtime, task_id)` reads the persisted record and returns `None` when the file is missing, unreadable, invalid JSON, or its content does not match (`task_id` mismatch, `status` outside the vocabulary, `evidence` not a string); `quality_status_html(record)` renders the status text as an HTML fragment (fixed vocabulary and colors, no review evidence). Review results only go to quality.json — never into metrics.json, and they do not affect program checks or the overall goal verdict.

## Environment (reproduction)

> The author's development machine setup (conda env name, key injection method, shell config, local paths) is machine-specific and intentionally not documented here; it is not a prerequisite for reproduction. Build from scratch exactly as described in this section.

- Standard library only — **zero third-party dependencies**.
- Mechanical rules are fully offline. The `quality_llm` rule needs a DeepSeek key: `export DEEPSEEK_API_KEY=<your key>`; without it that check fails closed (recorded failed with a reason) while mechanical verdicts and case progression are unaffected. Keys are only read from the environment, never committed or printed.
- The quality-review input budget defaults to 48000 tokens. Override it when the model context or cost differs: `export NLP_QUALITY_MAX_INPUT_TOKENS=<positive integer>`; the `RealEvaluator(max_input_tokens=...)` constructor argument takes precedence over the variable, and blank or invalid values fall back to the default.
- Python **3.10** (verified on `3.10.22`; the code uses PEP 604 type syntax, so 3.10 is the floor).
- Command: `conda run -n <your env name> python -m evaluation.test_evaluator`; without conda, any Python 3.10 environment is equivalent via plain `python -m evaluation.test_evaluator`.
- Verified version combination: Python `3.10.22` (2026-11-15).

## Self-checks

| Command | Network | Coverage |
| --- | --- | --- |
| `python -m evaluation.test_evaluator` | offline | 41 checks: participant conventions, roster fallback chain, rosters grouping and same-group continuation, start-failure denominator preservation, rule set (including `task_completed` and `quality_llm` display semantics), judge injection and fail-closed behavior, permission-error degradation, goal requires completed, missing final output, summarize None denominators, unknown-rule isolation, Mid_Test loader (synthetic temp directory — no dependency on the real test-set path), auto_case defaults (shape & focus classification, end-to-end display semantics), quality context assembly (artifacts first, chat as background after them), quality input budget (token estimation, equal sharing of allowance, identical copies sent once, full text when it fits, clipping with an explicit notice when it does not, execution-record grouping, long chat never evicts execution records, chat most-recent-first with the final report whole, budget override, sections stay within budget when over budget, also under random inputs and when clipped files keep increasing, unused background allowance goes to artifacts, end-to-end full delivery, newest message clipped with a note when it alone does not fit), panel program-check summary (display-only, metrics.json untouched), on-demand quality review records (three-state persistence to quality.json, evaluator failures degrade to unavailable, malformed records rejected, status HTML, evidence text does not affect the three-state verdict) |

Collectable by pytest.

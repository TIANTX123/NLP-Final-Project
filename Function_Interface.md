# 功能对应链路

## 2.1 沟通、协作和人工参与

| 功能 | 对应链路 |
| --- | --- |
| 用户和多个Agent群聊 | `main.py:run(workflow)` → `workflow/engine.py:Workflow.open_conversation(...)` 以 `kind="group"` 建立群聊，再调用 `send_message(...)` 和 `advance_chat(...)` → `agents/decision.py:AgentService.decide(context)` 返回 `contracts.py:SendMessage` → A投递消息，界面用 `workflow/engine.py:Workflow.read_messages(...)` 读取。 |
| 用户和单个Agent私聊 | 用户发起时，A用 `workflow/engine.py:Workflow.open_conversation(...)` 以 `kind="direct"` 建立私聊。Agent发起时，`agents/decision.py:AgentService.decide(context)` 返回 `contracts.py:SendDirectMessage(human_id, text)`，A在 `workflow/engine.py` 找到或创建对应私聊并投递消息。界面通过同一文件的 `Workflow.read_messages(...)` 读取该参与者可见的消息。 |
| 自主拆分、协商分工和委派 | `workflow/engine.py:Workflow.start_task(...)` 建立任务，`run_until_blocked(...)` 将目标交给 `agents/decision.py:AgentService.decide(context)`。B返回 `contracts.py:Delegate` 提出委派。接手方通过同一决策接口返回 `contracts.py:RespondToDelegation` 接受、拒绝或要求调整，也可继续委派。子任务完成时，A将 `contracts.py:Finish` 中的结果交回委派者。 |
| 遇到歧义时主动询问 | `agents/decision.py:AgentService.decide(context)` 返回 `contracts.py:AskHuman` → `workflow/engine.py:Workflow.run_until_blocked(...)` 生成澄清类型的 `contracts.py:HumanRequest` → `main.py:run(workflow)` 展示问题，将 `contracts.py:HumanReply` 交给 `workflow/engine.py:Workflow.submit_reply(...)` → `run_until_blocked(...)` 将原问题和答复放入 `contracts.py:AgentContext.human_replies`，交回 `agents/decision.py:AgentService.decide(context)`。 |
| 关键操作前请求授权 | `agents/decision.py:AgentService.decide(context)` 返回 `contracts.py:CallTool` → `workflow/engine.py:Workflow.run_until_blocked(...)` 检查 `contracts.py:ToolSpec.requires_approval`，生成绑定原操作 `action_id` 的 `contracts.py:HumanRequest` → `main.py:run(workflow)` 展示授权请求，将 `contracts.py:HumanReply` 交给 `workflow/engine.py:Workflow.submit_reply(...)`。批准后由 `run_until_blocked(...)` 调用 `local_tools/workspace.py:LocalTools.execute(request)` 或 `external_tools/service.py:ExternalTools.execute(request, workspace)`。 |

## 2.2 独立记忆和私有环境

| 功能 | 对应链路 |
| --- | --- |
| 从成功和失败中学习 | 决策前，`workflow/engine.py:Workflow.run_until_blocked(...)` 调用 `local_tools/memory.py:MemoryService.recall(agent_id, goal)`，将返回的经验放入 `contracts.py:AgentContext.memories`，交给 `agents/decision.py:AgentService.decide(context)`。任务结束后，A将 `contracts.py:AgentOutcome` 交给 `local_tools/memory.py:MemoryService.learn(outcome)`，并将返回的 `contracts.py:MemoryUpdate` 写入 `contracts.py:TaskRun.memory_updates`。 |
| 私有沙箱和独立文件空间 | `workflow/engine.py:Workflow.run_until_blocked(...)` 把带 `agent_id` 的 `contracts.py:ToolRequest` 发给 `local_tools/workspace.py:LocalTools.execute(request)`，在对应Agent的沙箱中执行。D需要操作文件或运行命令时，A先调用同一文件的 `LocalTools.workspace_for(agent_id)`，再把工作空间交给 `external_tools/service.py:ExternalTools.execute(request, workspace)`。跨Agent交接由C核验权限，在接收方沙箱提供副本，并返回 `contracts.py:ArtifactRef`。 |

## 2.3 工具能力

这几项共用一条链路。C通过`local_tools/workspace.py:LocalTools.list_tools()`，D通过`external_tools/service.py:ExternalTools.list_tools()`，向A提供工具名和参数说明。B的`agents/decision.py:AgentService.decide(context)`返回`contracts.py:CallTool`。A的`workflow/engine.py:Workflow.run_until_blocked(...)`据此构造`contracts.py:ToolRequest`，交给C或D执行，再将`contracts.py:ToolResult`交回原Agent。A用任务编号`task_id`和操作编号`action_id`将结果记回对应步骤。

| 功能 | 对应链路 |
| --- | --- |
| 联网搜索、获取数据 | `external_tools/service.py:ExternalTools.list_tools()` 提供工具说明 → `agents/decision.py:AgentService.decide(context)` 返回 `contracts.py:CallTool` → `workflow/engine.py:Workflow.run_until_blocked(...)` 组装 `contracts.py:ToolRequest`，交给 `external_tools/service.py:ExternalTools.execute(request, workspace)`。需要保存下载文件时，调用 `local_tools/workspace.py:WorkspaceAccess.write_file(...)`。A将 `contracts.py:ToolResult` 交回原Agent。 |
| 文件创建、读取、修改、删除 | `local_tools/workspace.py:LocalTools.list_tools()` 提供工具说明 → `agents/decision.py:AgentService.decide(context)` 返回 `contracts.py:CallTool` → `workflow/engine.py:Workflow.run_until_blocked(...)` 组装 `contracts.py:ToolRequest`，交给 `local_tools/workspace.py:LocalTools.execute(request)` 在对应Agent的沙箱执行。A将 `contracts.py:ToolResult` 交回原Agent。 |
| 编写、测试和运行代码 | `agents/decision.py:AgentService.decide(context)` 返回代码写入、测试或运行的 `contracts.py:CallTool` → `workflow/engine.py:Workflow.run_until_blocked(...)` 组装 `contracts.py:ToolRequest` → `local_tools/workspace.py:LocalTools.execute(request)` 在对应沙箱执行，返回包含结果或产物的 `contracts.py:ToolResult`。 |
| Git提交和GitHub推送 | `agents/decision.py:AgentService.decide(context)` 返回对应的 `contracts.py:CallTool` → `workflow/engine.py:Workflow.run_until_blocked(...)` 组装 `contracts.py:ToolRequest`。推送先通过 `workflow/engine.py:Workflow.submit_reply(...)` 接收授权，再由 `run_until_blocked(...)` 将请求和工作空间交给 `external_tools/service.py:ExternalTools.execute(request, workspace)`。D通过 `local_tools/workspace.py:WorkspaceAccess.run_command(...)` 执行Git操作，并将 `contracts.py:ToolResult` 返回给A。 |

## 2.4–2.6 文档格式、界面和模型

| 功能 | 对应链路 |
| --- | --- |
| 普通文档优先 `.md` / `.txt`；幻灯片/浏览器演示允许 `.html` | `workflow/engine.py:Workflow.run_until_blocked(...)` 将工具说明放入 `contracts.py:AgentContext.tools` → `agents/decision.py:AgentService.decide(context)` 按任务类型选择产物格式（B 提示词允许演示类 `.html` / `text/html`）→ `local_tools/workspace.py:LocalTools.execute(request)` 校验并保存。外部工具下载的文档通过同一文件的 `WorkspaceAccess.write_file(...)` 保存。同场景 Task2 前可由 `agents.compose_task_outcome_summary(...)`（或 `DeepSeekAgentService.compose_task_outcome_summary`）生成 Task1 成果摘要，经 A 注入 `goal` / `memories` 后交给 `decide`。 |
| 界面简单实用 | `main.py:run(workflow)` 通过 `workflow/engine.py:Workflow` 的 `open_conversation(...)`、`send_message(...)`、`advance_chat(...)` 和 `read_messages(...)` 建立会话和收发消息，通过 `start_task(...)`、`run_until_blocked(...)` 和 `submit_reply(...)` 提交任务、查看进度和回复确认。 |
| 使用DeepSeek或HKGAI | `agents/decision.py:AgentService.decide(context)` 接入课程允许的模型，将模型输出整理成 `contracts.py:AgentDecision`，返回给 `workflow/engine.py:Workflow.run_until_blocked(...)` 或同一文件的 `advance_chat(...)`。 |

## 3. 自动评测与课程测试集

| 功能 | 对应链路 |
| --- | --- |
| 自动统计任务完成率 | `evaluation/service.py:Evaluator.run_suite(...)` 批量运行任务 → `workflow/engine.py:Workflow.get_run(task_id)` 返回 `contracts.py:TaskRun` → `evaluation/service.py:Evaluator.evaluate_case(...)` 按标准判定总体目标和子任务，必要时通过 `local_tools/workspace.py:LocalTools.read_evidence(task_id, artifact_id)` 读取实际产物 → `evaluation/service.py:Evaluator.summarize(...)` 汇总完成率。 |
| 自动统计执行时间 | `workflow/engine.py:Workflow.start_task(...)` 记录任务分配时间，`run_until_blocked(...)` 在生成最终输出时记录时间。两者分别写入 `contracts.py:TaskRun.assigned_at` 和 `contracts.py:TaskRun.final_output_at`。由 `evaluation/service.py:Evaluator.evaluate_case(...)` 计算差值，人工等待时间通过 `contracts.py:TaskRun.human_wait_seconds` 单独记录。 |
| 用课程统一测试集生成正式指标 | `evaluation/service.py:Evaluator.run_suite(...)` 接收课程中期和最终用例，通过 `workflow/engine.py:Workflow.start_task(...)` 将任务目标交给执行流程。预期结果和判定标准保留在 `evaluation/service.py:EvaluationCase.criteria`，由同一文件的 `Evaluator.evaluate_case(...)` 判定，最后由 `Evaluator.summarize(...)` 汇总。 |

---


## v2正式链路补充

| 功能 | 对应链路 |
| --- | --- |
| 持续应用与数据 | workflow/bootstrap.py:assemble_services → local_tools/services.py:create_services(app_runner=...) → local_tools/local_service.py:execute → local_tools/app_service.py:AppService.execute → local_tools/app_runner.py:DockerAppRunner → ToolResult.data.url → streamlit_app.py:show_applications |
| 受控Git | workflow/runtime.py:_call → _wait → local_tools/git_adapter.py:prepare_approval → submit_reply → record_reply → execute → git_status核查不明结果 |
| 固定指标 | workflow/intake.py:interpret_message提取条件 → workflow.acceptance → workflow/runtime.py:get_run → evaluation/metrics.py:collect_metrics/save_metrics → streamlit_app.py:show_metrics |

# Feature Interfaces

## 2.1 Communication, Collaboration, and Human Participation

| Feature | Corresponding flow |
| --- | --- |
| Group chat with multiple agents | `main.py:run(workflow)` → `workflow/engine.py:Workflow.open_conversation(...)` opens a group chat with `kind="group"`, then calls `send_message(...)` and `advance_chat(...)` → `agents/decision.py:AgentService.decide(context)` returns `contracts.py:SendMessage` → A delivers the message and the interface reads it via `workflow/engine.py:Workflow.read_messages(...)`. |
| Private chat with one agent | For a user-initiated chat, A calls `workflow/engine.py:Workflow.open_conversation(...)` with `kind="direct"`. For an agent-initiated chat, `agents/decision.py:AgentService.decide(context)` returns `contracts.py:SendDirectMessage(human_id, text)`, and A finds or opens the private chat in `workflow/engine.py` and delivers the message. The interface reads messages visible to that participant through `Workflow.read_messages(...)` in the same file. |
| Autonomous task breakdown, negotiation, and delegation | `workflow/engine.py:Workflow.start_task(...)` creates the task, and `run_until_blocked(...)` passes its goal to `agents/decision.py:AgentService.decide(context)`. B returns `contracts.py:Delegate` to propose an assignment. The receiving agent uses the same decision interface to return `contracts.py:RespondToDelegation` to accept, decline, or request changes. It can also delegate further. When a subtask finishes, A sends the result in `contracts.py:Finish` back to the delegating agent. |
| Ask for clarification when a request is ambiguous | `agents/decision.py:AgentService.decide(context)` returns `contracts.py:AskHuman` → `workflow/engine.py:Workflow.run_until_blocked(...)` creates a clarification `contracts.py:HumanRequest` → `main.py:run(workflow)` displays the question and passes `contracts.py:HumanReply` to `workflow/engine.py:Workflow.submit_reply(...)` → `run_until_blocked(...)` puts the original question and reply into `contracts.py:AgentContext.human_replies` and passes them back to `agents/decision.py:AgentService.decide(context)`. |
| Request approval before critical operations | `agents/decision.py:AgentService.decide(context)` returns `contracts.py:CallTool` → `workflow/engine.py:Workflow.run_until_blocked(...)` checks `contracts.py:ToolSpec.requires_approval` and creates a `contracts.py:HumanRequest` tied to the original `action_id` → `main.py:run(workflow)` displays the request and passes `contracts.py:HumanReply` to `workflow/engine.py:Workflow.submit_reply(...)`. After approval, `run_until_blocked(...)` calls `local_tools/workspace.py:LocalTools.execute(request)` or `external_tools/service.py:ExternalTools.execute(request, workspace)`. |

## 2.2 Independent Memory and Private Environments

| Feature | Corresponding flow |
| --- | --- |
| Learn from successes and failures | Before a decision, `workflow/engine.py:Workflow.run_until_blocked(...)` calls `local_tools/memory.py:MemoryService.recall(agent_id, goal)`, puts the returned experiences in `contracts.py:AgentContext.memories`, and passes the context to `agents/decision.py:AgentService.decide(context)`. When the task ends, A passes `contracts.py:AgentOutcome` to `local_tools/memory.py:MemoryService.learn(outcome)` and records the returned `contracts.py:MemoryUpdate` in `contracts.py:TaskRun.memory_updates`. |
| Private sandbox and separate file space | `workflow/engine.py:Workflow.run_until_blocked(...)` sends a `contracts.py:ToolRequest` containing the `agent_id` to `local_tools/workspace.py:LocalTools.execute(request)` for execution in that agent's sandbox. When D needs to work with files or run a command, A calls `LocalTools.workspace_for(agent_id)` in the same file and passes the workspace to `external_tools/service.py:ExternalTools.execute(request, workspace)`. For a file handoff between agents, C checks permissions, provides a copy in the recipient's sandbox, and returns a `contracts.py:ArtifactRef`. |

## 2.3 Tool Capabilities

These features share one flow. C provides tool names and parameter details to A through `local_tools/workspace.py:LocalTools.list_tools()`, and D does the same through `external_tools/service.py:ExternalTools.list_tools()`. B's `agents/decision.py:AgentService.decide(context)` returns `contracts.py:CallTool`. A's `workflow/engine.py:Workflow.run_until_blocked(...)` builds a `contracts.py:ToolRequest`, sends it to C or D, and passes the `contracts.py:ToolResult` back to the requesting agent. A uses `task_id` and `action_id` to record the result against the correct step.

| Feature | Corresponding flow |
| --- | --- |
| Web search and data retrieval | `external_tools/service.py:ExternalTools.list_tools()` provides tool descriptions → `agents/decision.py:AgentService.decide(context)` returns `contracts.py:CallTool` → `workflow/engine.py:Workflow.run_until_blocked(...)` builds a `contracts.py:ToolRequest` and sends it to `external_tools/service.py:ExternalTools.execute(request, workspace)`. Downloads are saved through `local_tools/workspace.py:WorkspaceAccess.write_file(...)` when needed. A passes the `contracts.py:ToolResult` back to the requesting agent. |
| Create, read, update, and delete files | `local_tools/workspace.py:LocalTools.list_tools()` provides tool descriptions → `agents/decision.py:AgentService.decide(context)` returns `contracts.py:CallTool` → `workflow/engine.py:Workflow.run_until_blocked(...)` builds a `contracts.py:ToolRequest` and sends it to `local_tools/workspace.py:LocalTools.execute(request)` for execution in that agent's sandbox. A passes the `contracts.py:ToolResult` back to the requesting agent. |
| Write, test, and run code | `agents/decision.py:AgentService.decide(context)` returns a `contracts.py:CallTool` to write, test, or run code → `workflow/engine.py:Workflow.run_until_blocked(...)` builds a `contracts.py:ToolRequest` → `local_tools/workspace.py:LocalTools.execute(request)` runs it in the corresponding sandbox and returns a `contracts.py:ToolResult` with the outcome or artifacts. |
| Git commits and GitHub pushes | `agents/decision.py:AgentService.decide(context)` returns a `contracts.py:CallTool` → `workflow/engine.py:Workflow.run_until_blocked(...)` builds a `contracts.py:ToolRequest`. For a push, `workflow/engine.py:Workflow.submit_reply(...)` receives approval before `run_until_blocked(...)` passes the request and workspace to `external_tools/service.py:ExternalTools.execute(request, workspace)`. D runs Git operations through `local_tools/workspace.py:WorkspaceAccess.run_command(...)` and returns a `contracts.py:ToolResult` to A. |

## 2.4–2.6 Document Formats, User Interface, and Model

| Feature | Corresponding flow |
| --- | --- |
| Ordinary documents prefer `.md` / `.txt`; slide or browser demos may use `.html` | `workflow/engine.py:Workflow.run_until_blocked(...)` puts tool descriptions in `contracts.py:AgentContext.tools` → `agents/decision.py:AgentService.decide(context)` chooses artifact format by task (B prompts allow demo `.html` / `text/html`) → `local_tools/workspace.py:LocalTools.execute(request)` checks and saves. External tools save downloads through `WorkspaceAccess.write_file(...)`. Before same-scenario Task2, A may call `agents.compose_task_outcome_summary(...)` (or `DeepSeekAgentService.compose_task_outcome_summary`) and inject the Task1 summary into `goal` / `memories` for `decide`. |
| Simple and practical interface | `main.py:run(workflow)` uses `open_conversation(...)`, `send_message(...)`, `advance_chat(...)`, and `read_messages(...)` from `workflow/engine.py:Workflow` to open chats and exchange messages. It uses `start_task(...)`, `run_until_blocked(...)`, and `submit_reply(...)` to submit tasks, check progress, and answer requests. |
| Use DeepSeek or HKGAI | `agents/decision.py:AgentService.decide(context)` uses a model allowed by the course, converts the model output into `contracts.py:AgentDecision`, and returns it to `workflow/engine.py:Workflow.run_until_blocked(...)` or `advance_chat(...)` in the same file. |

## 3. Automated Evaluation and Course Test Sets

| Feature | Corresponding flow |
| --- | --- |
| Automatically measure task completion rates | `evaluation/service.py:Evaluator.run_suite(...)` runs tasks in batches → `workflow/engine.py:Workflow.get_run(task_id)` returns a `contracts.py:TaskRun` → `evaluation/service.py:Evaluator.evaluate_case(...)` checks overall goals and subtasks against the criteria, reading actual artifacts when needed via `local_tools/workspace.py:LocalTools.read_evidence(task_id, artifact_id)` → `evaluation/service.py:Evaluator.summarize(...)` aggregates completion rates. |
| Automatically measure execution time | `workflow/engine.py:Workflow.start_task(...)` records when the task is assigned, and `run_until_blocked(...)` records when final output is produced. These times are stored in `contracts.py:TaskRun.assigned_at` and `contracts.py:TaskRun.final_output_at`, respectively. `evaluation/service.py:Evaluator.evaluate_case(...)` calculates the difference. Wait time for human replies is tracked separately in `contracts.py:TaskRun.human_wait_seconds`. |
| Generate official metrics from the course test sets | `evaluation/service.py:Evaluator.run_suite(...)` receives the midterm and final course test cases and sends each task goal to the workflow via `workflow/engine.py:Workflow.start_task(...)`. Expected results and criteria remain in `evaluation/service.py:EvaluationCase.criteria`. In the same file, `Evaluator.evaluate_case(...)` checks the results and `Evaluator.summarize(...)` aggregates them. |

## v2 production paths

Apps: assemble_services → create_services(app_runner) → LocalTools.execute → AppService → DockerAppRunner → ToolResult.data.url → show_applications. Git: _call → prepare_approval → authenticated submit_reply/record_reply → execute → read-only git_status after unknown. Metrics: intake acceptance metadata → workflow.acceptance + get_run → collect_metrics/save_metrics → show_metrics. Public v1 contracts remain unchanged.

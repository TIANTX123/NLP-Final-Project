# 模块接口约定 v1

本文记录当前Python骨架中已定义的接口和共享数据类型。Function_Interface.md按功能说明这些接口如何连接。命令行、任务流程和各服务的具体实现待接入。

## 1. 函数接口

### 1.1 启动、会话与任务

| 调用方 | 接口 | 参数与来源 | 返回值或去向 |
| --- | --- | --- | --- |
| 项目组装入口 | `workflow/engine.py:create_workflow(...)` | `agents: AgentService`、`local_tools: LocalTools`、`memory: MemoryService`、`external_tools: ExternalTools`<br>`agents`（B的决策服务）、`local_tools`（C的本地工具）、`memory`（C的记忆服务）、`external_tools`（D的外部工具）。 | `Workflow`<br>`workflow`交给`main.py:run`或`evaluation/service.py:Evaluator.run_suite`。 |
| 命令行启动入口 | `main.py:run(...)` | `workflow: Workflow`<br>`workflow`来自`workflow/engine.py:create_workflow`。 | `int`<br>向命令行返回退出码。通过`Workflow`操作会话、任务和用户回复。 |
| `main.py:run`、`evaluation/service.py:Evaluator.run_suite` | `workflow/engine.py:Workflow.open_conversation(...)` | `creator_id: str`、`kind: Literal['group', 'direct']`、`participants: tuple[Participant, ...]`<br>`creator_id`（创建者）、`kind`（群聊或私聊）、`participants`（参与者）。 | `Conversation`<br>向调用方返回`conversation`。群聊包含用户与多个Agent，私聊包含一个用户与一个Agent。 |
| `main.py:run` | `workflow/engine.py:Workflow.send_message(...)` | `conversation_id: str`、`sender_id: str`、`text: str`、`task_id: str \| None = None`<br>`conversation_id`（会话）、`sender_id`（发送者）、`text`（正文）、`task_id`（可选的关联任务）。 | `Message`<br>校验身份与会话权限后，记录并投递消息，向界面返回`message`。 |
| `main.py:run` | `workflow/engine.py:Workflow.read_messages(...)` | `conversation_id: str`、`viewer_id: str`<br>`conversation_id`（会话）、`viewer_id`（查看者）。 | `tuple[Message, ...]`<br>向界面返回该查看者可见的`messages`。 |
| `main.py:run` | `workflow/engine.py:Workflow.advance_chat(...)` | `conversation_id: str`、`user_id: str`<br>`conversation_id`（会话）、`user_id`（发起推进的用户）。 | `tuple[Message, ...]`<br>把可见上下文交给`agents/decision.py:AgentService.decide`，处理发消息动作，向界面返回可见的新`messages`。 |
| `main.py:run`、`evaluation/service.py:Evaluator.run_suite` | `workflow/engine.py:Workflow.start_task(...)` | `conversation_id: str`、`user_id: str`、`goal: str`、`coordinator_id: str`<br>`conversation_id`（会话）、`user_id`（提交者）、`goal`（目标）、`coordinator_id`（协调Agent，须属于会话和角色目录）。 | `TaskUpdate`<br>记录分配时间，建立根子任务，向调用方返回`update`。 |
| `main.py:run`、`evaluation/service.py:Evaluator.run_suite` | `workflow/engine.py:Workflow.run_until_blocked(...)` | `task_id: str`、`user_id: str`<br>`task_id`（任务编号）、`user_id`（请求推进的用户）。 | `TaskUpdate`<br>处理决策、工具、委派与确认。在任务结束或暂无可推进步骤时返回`update`，其中仅包含当前用户可见的请求和产物。 |
| `main.py:run`、`evaluation/service.py:Evaluator.run_suite` | `workflow/engine.py:Workflow.submit_reply(...)` | `reply: HumanReply`<br>`reply`由界面或评测答复函数根据原请求组装。 | `TaskUpdate`<br>匹配任务、会话、请求、答复人和答复类型。记录一次有效答复并返回`update`，之后由`run_until_blocked`继续推进。 |
| `evaluation/service.py:Evaluator.run_suite` | `workflow/engine.py:Workflow.get_run(...)` | `task_id: str`<br>`task_id`（被评测的任务）。 | `TaskRun`<br>返回`run`，调用方将其传给`evaluation/service.py:Evaluator.evaluate_case`。 |

### 1.2 Agent决策

| 调用方 | 接口 | 参数与来源 | 返回值或去向 |
| --- | --- | --- | --- |
| `workflow/engine.py:Workflow.start_task`、`workflow/engine.py:Workflow.run_until_blocked` | `agents/decision.py:AgentService.list_agents(...)` | — | `tuple[AgentSpec, ...]`<br>返回角色目录`agents`，用于校验协调Agent和构造协作上下文。 |
| `workflow/engine.py:Workflow.advance_chat`、`workflow/engine.py:Workflow.run_until_blocked` | `agents/decision.py:AgentService.decide(...)` | `context: AgentContext`<br>`context`包含当前Agent、会话、可见消息、任务、已有结果、工具、答复和经验。 | `AgentDecision`<br>通过DeepSeek或HKGAI生成并返回一个`decision`。普通聊天只返回发消息动作。 |

### 1.3 本地工具、私有空间与记忆

| 调用方 | 接口 | 参数与来源 | 返回值或去向 |
| --- | --- | --- | --- |
| `workflow/engine.py:Workflow.run_until_blocked` | `local_tools/workspace.py:LocalTools.list_tools(...)` | — | `tuple[ToolSpec, ...]`<br>返回`local_specs`供A验证请求、供B选择工具。覆盖文件增删改查、脚本编写测试运行和受控产物交接。 |
| `workflow/engine.py:Workflow.run_until_blocked` | `local_tools/workspace.py:LocalTools.execute(...)` | `request: ToolRequest`<br>`request`由A根据Agent动作组装，带任务、子任务、操作、Agent、工具名和参数。 | `ToolResult`<br>在对应Agent的沙箱执行，返回带原`task_id`和`action_id`的`result`，包括状态、结果数据、产物或错误。 |
| `workflow/engine.py:Workflow.run_until_blocked` | `local_tools/workspace.py:LocalTools.workspace_for(...)` | `agent_id: str`<br>`agent_id`来自`request.agent_id`。 | `WorkspaceAccess`<br>返回绑定该Agent的`workspace`，A将其随请求交给`external_tools/service.py:ExternalTools.execute`。 |
| `external_tools/service.py:ExternalTools.execute` | `local_tools/workspace.py:WorkspaceAccess.read_artifact(...)` | `artifact_id: str`<br>`artifact_id`（需要读取的产物）。 | `bytes`<br>向外部工具返回已授权的文件内容`content`。 |
| `external_tools/service.py:ExternalTools.execute` | `local_tools/workspace.py:WorkspaceAccess.write_file(...)` | `relative_path: str`、`content: bytes`<br>`relative_path`（绑定工作空间下的相对路径）、`content`（文件字节）。 | `ArtifactRef`<br>返回`artifact`，外部工具可将其写入`ToolResult.artifacts`。 |
| `external_tools/service.py:ExternalTools.execute` | `local_tools/workspace.py:WorkspaceAccess.run_command(...)` | `argv: tuple[str, ...]`、`timeout_seconds: float`<br>`argv`（命令和参数）、`timeout_seconds`（执行超时秒数）。 | `CommandResult`<br>在绑定沙箱内执行允许的命令，返回`command_result`供外部工具构造结果。 |
| `evaluation/service.py:Evaluator.evaluate_case`通过`read_evidence`回调 | `local_tools/workspace.py:LocalTools.read_evidence(...)` | `task_id: str`、`artifact_id: str`<br>`task_id`（被评测任务）、`artifact_id`（证据产物）。 | `bytes`<br>返回已交付给该任务评测的文件内容`content`。 |
| `workflow/engine.py:Workflow.run_until_blocked` | `local_tools/memory.py:MemoryService.recall(...)` | `agent_id: str`、`goal: str`<br>`agent_id`（当前Agent）、`goal`（当前子任务目标）。 | `tuple[MemoryEntry, ...]`<br>返回该Agent的`memories`，A通过`AgentContext.memories`交给`agents/decision.py:AgentService.decide`。 |
| `workflow/engine.py:Workflow.run_until_blocked` | `local_tools/memory.py:MemoryService.learn(...)` | `outcome: AgentOutcome`<br>`outcome`包含该Agent可见的成功或失败结果，在任务结束时提交。 | `MemoryUpdate`<br>返回`memory_update`，A写入`TaskRun.memory_updates`供评测。 |

### 1.4 外部工具与评测

| 调用方 | 接口 | 参数与来源 | 返回值或去向 |
| --- | --- | --- | --- |
| `workflow/engine.py:Workflow.run_until_blocked` | `external_tools/service.py:ExternalTools.list_tools(...)` | — | `tuple[ToolSpec, ...]`<br>返回`external_specs`，包括联网搜索、数据获取、Git提交和GitHub推送的工具说明与授权要求。 |
| `workflow/engine.py:Workflow.run_until_blocked` | `external_tools/service.py:ExternalTools.execute(...)` | `request: ToolRequest`、`workspace: WorkspaceAccess`<br>`request`（A构造的工具调用）、`workspace`（C按发起Agent提供的工作空间）。 | `ToolResult`<br>按需调用`WorkspaceAccess`。向A返回带原`task_id`和`action_id`的`result`，例如来源、下载产物、提交编号、远端确认或错误。 |
| 批量评测入口 | `evaluation/service.py:Evaluator.run_suite(...)` | `cases: tuple[EvaluationCase, ...]`、`workflow: Workflow`、`read_evidence: ReadEvidence`、`answer_request: Callable[[HumanRequest], HumanReply]`<br>`cases`（测试用例）、`workflow`（A的任务流程）、`read_evidence`（C的证据读取回调）、`answer_request`（把`HumanRequest`转换为`HumanReply`的回调）。 | `EvaluationSummary`<br>建立会话并推进用例任务，通过回调回复请求，收集单例结果后返回`summary`。 |
| `evaluation/service.py:Evaluator.run_suite` | `evaluation/service.py:Evaluator.evaluate_case(...)` | `case: EvaluationCase`、`run: TaskRun`、`read_evidence: ReadEvidence`<br>`case`（含判定标准）、`run`（来自`workflow/engine.py:Workflow.get_run`）、`read_evidence`（C的证据读取回调）。 | `CaseResult`<br>按实际证据判定总体目标和子任务，从`assigned_at`到`final_output_at`核算耗时，返回`result`。 |
| `evaluation/service.py:Evaluator.run_suite` | `evaluation/service.py:Evaluator.summarize(...)` | `results: tuple[CaseResult, ...]`<br>`results`（各次`evaluate_case`的返回值）。 | `EvaluationSummary`<br>返回批量`summary`，包含总体目标和子任务完成率。单例耗时等明细保存在`cases`。 |

## 2. 共享数据

### 2.1 会话、任务与工具

| 数据类型 | 字段 | 用途 |
| --- | --- | --- |
| `contracts.py:Participant` | `participant_id: str`<br>`kind: Literal['human', 'agent']` | 会话参与者。`kind`区分用户和Agent。 |
| `contracts.py:Conversation` | `conversation_id: str`<br>`kind: Literal['group', 'direct']`<br>`participants: tuple[Participant, ...]` | `kind`区分群聊与私聊，`participants`用于校验访问权限。 |
| `contracts.py:Message` | `message_id: str`<br>`conversation_id: str`<br>`sender_id: str`<br>`text: str`<br>`task_id: str \| None = None` | 按`conversation_id`投递和读取。`task_id`可关联一项任务。 |
| `contracts.py:AgentSpec` | `agent_id: str`<br>`role: str`<br>`capabilities: tuple[str, ...]` | B提供的角色目录条目，包含角色与能力。 |
| `contracts.py:ArtifactRef` | `artifact_id: str`<br>`owner_agent_id: str`<br>`name: str`<br>`media_type: str` | 产物引用，记录归属、名称和媒体类型。C按`artifact_id`核验读取权限。 |
| `contracts.py:Subtask` | `subtask_id: str`<br>`task_id: str`<br>`parent_subtask_id: str \| None`<br>`delegator_id: str`<br>`assignee_id: str`<br>`goal: str`<br>`depends_on: tuple[str, ...]`<br>`status: StepStatus`<br>`negotiation_note: str \| None = None`<br>`summary: str \| None = None`<br>`artifacts: tuple[ArtifactRef, ...] = ()` | A维护上级子任务、委派者、接手方和依赖。协商意见与执行结果随记录交回委派者。 |
| `contracts.py:ToolSpec` | `name: str`<br>`description: str`<br>`input_schema: dict[str, JSONValue]`<br>`requires_approval: bool` | C和D向A声明工具名称、参数规则与授权要求。A筛选后交给B。 |
| `contracts.py:ToolRequest` | `task_id: str`<br>`subtask_id: str`<br>`action_id: str`<br>`agent_id: str`<br>`tool_name: str`<br>`arguments: dict[str, JSONValue]` | A将B的工具动作绑定到当前任务、子任务、操作和Agent后，交给C或D执行。 |
| `contracts.py:ToolResult` | `task_id: str`<br>`action_id: str`<br>`status: ToolStatus`<br>`data: dict[str, JSONValue]`<br>`artifacts: tuple[ArtifactRef, ...] = ()`<br>`error: str \| None = None` | C或D带回原`task_id`和`action_id`、状态、数据、产物与错误信息。 |
| `contracts.py:ToolRecord` | `request: ToolRequest`<br>`result: ToolResult`<br>`started_at: datetime \| None`<br>`finished_at: datetime` | A记录工具请求、结果和时间。因拒绝或校验失败而未执行时，`started_at`为`None`。 |

### 2.2 用户确认、记忆与运行记录

| 数据类型 | 字段 | 用途 |
| --- | --- | --- |
| `contracts.py:HumanRequest` | `task_id: str`<br>`subtask_id: str`<br>`request_id: str`<br>`conversation_id: str`<br>`recipient_id: str`<br>`kind: Literal['clarification', 'approval']`<br>`prompt: str`<br>`action_id: str \| None = None` | A向指定用户发出澄清或授权请求。授权通过`action_id`绑定原操作。 |
| `contracts.py:HumanReply` | `task_id: str`<br>`request_id: str`<br>`conversation_id: str`<br>`sender_id: str`<br>`kind: Literal['answer', 'approve', 'reject', 'cancel']`<br>`text: str \| None = None` | 界面或评测返回原任务、请求及会话编号，并提供答复人和答复。 |
| `contracts.py:MemoryEntry` | `memory_id: str`<br>`agent_id: str`<br>`source_task_id: str`<br>`lesson: str` | C取回的单条经验，按Agent归属，标明来源任务。 |
| `contracts.py:MemoryUpdate` | `agent_id: str`<br>`task_id: str`<br>`changed_memory_ids: tuple[str, ...]`<br>`summary: str` | C报告本次任务更新了哪些经验。 |
| `contracts.py:AgentOutcome` | `task_id: str`<br>`agent_id: str`<br>`goal: str`<br>`task_status: TaskStatus`<br>`subtasks: tuple[Subtask, ...]`<br>`tool_records: tuple[ToolRecord, ...]`<br>`memory_ids_recalled: tuple[str, ...]`<br>`summary: str \| None`<br>`error: str \| None` | A提供给C的学习依据，包含该Agent可见的子任务、工具记录、使用过的经验编号和结果。 |
| `contracts.py:AgentContext` | `task_id: str \| None`<br>`goal: str \| None`<br>`agent_id: str`<br>`active_subtask: Subtask \| None`<br>`artifacts: tuple[ArtifactRef, ...]`<br>`conversations: tuple[Conversation, ...]`<br>`visible_messages: tuple[Message, ...]`<br>`collaborators: tuple[AgentSpec, ...]`<br>`tools: tuple[ToolSpec, ...]`<br>`subtasks: tuple[Subtask, ...]`<br>`tool_records: tuple[ToolRecord, ...]`<br>`human_replies: tuple[tuple[HumanRequest, HumanReply], ...]`<br>`memories: tuple[MemoryEntry, ...]` | A交给B的决策输入。普通聊天时`task_id`、`goal`和`active_subtask`为`None`。 |
| `contracts.py:TaskUpdate` | `task_id: str`<br>`status: TaskStatus`<br>`pending_requests: tuple[HumanRequest, ...]`<br>`summary: str \| None`<br>`artifacts: tuple[ArtifactRef, ...]` | A向界面或评测返回任务状态、当前用户可见的待答问题、摘要和产物。 |
| `contracts.py:TaskRun` | `task_id: str`<br>`goal: str`<br>`status: TaskStatus`<br>`assigned_at: datetime`<br>`final_output_at: datetime \| None`<br>`ended_at: datetime \| None`<br>`human_wait_seconds: float`<br>`messages: tuple[Message, ...]`<br>`subtasks: tuple[Subtask, ...]`<br>`tool_records: tuple[ToolRecord, ...]`<br>`artifacts: tuple[ArtifactRef, ...]`<br>`summary: str \| None`<br>`error: str \| None`<br>`recalled_memory_ids: tuple[str, ...]`<br>`memory_updates: tuple[MemoryUpdate, ...]`<br>`memory_errors: tuple[str, ...]` | A向评测提供任务状态、时间、会话和工具证据、产物及记忆变化。`final_output_at`可为空。 |

### 2.3 Agent动作

| 数据类型 | 字段 | 用途 |
| --- | --- | --- |
| `contracts.py:SendMessage` | `conversation_id: str`<br>`text: str` | 向指定会话发送消息。 |
| `contracts.py:SendDirectMessage` | `human_id: str`<br>`text: str` | 向指定用户发私聊消息。A查找或创建相应私聊。 |
| `contracts.py:Delegate` | `assignee_id: str`<br>`goal: str`<br>`depends_on: tuple[str, ...] = ()`<br>`revises_subtask_id: str \| None = None` | 提出子任务，可指定依赖或提供原子任务编号以提出修改版。 |
| `contracts.py:RespondToDelegation` | `subtask_id: str`<br>`response: Literal['accept', 'decline', 'request_changes']`<br>`note: str = ''` | 接手方接受、拒绝或提出调整，并可附说明。 |
| `contracts.py:CallTool` | `name: str`<br>`arguments: dict[str, JSONValue]`<br>`approval_prompt: str \| None = None` | 由B提出工具名、参数和可选授权提示，A按工具说明检查是否需要授权。 |
| `contracts.py:AskHuman` | `conversation_id: str`<br>`recipient_id: str`<br>`question: str` | 向指定会话中的用户提澄清问题。 |
| `contracts.py:Finish` | `outcome: Literal['completed', 'partial', 'failed']`<br>`summary: str`<br>`artifacts: tuple[ArtifactRef, ...] = ()` | 交出当前工作结果、摘要和产物。A将子任务结果交回委派者，或生成总体任务的最终输出。 |

### 2.4 命令结果

| 数据类型 | 字段 | 用途 |
| --- | --- | --- |
| `local_tools/workspace.py:CommandResult` | `exit_code: int \| None`<br>`stdout: str`<br>`stderr: str`<br>`timed_out: bool` | C执行命令后返回退出码、标准输出、标准错误和超时标记。 |

### 2.5 评测数据

| 数据类型 | 字段 | 用途 |
| --- | --- | --- |
| `evaluation/service.py:Criterion` | `criterion_id: str`<br>`description: str`<br>`scope: str`<br>`rule: str`<br>`expected: JSONValue` | 单项判定标准。`scope`为`goal`时对应总体目标，其他值标识测试用例中的子任务。 |
| `evaluation/service.py:EvaluationCase` | `case_id: str`<br>`goal: str`<br>`criteria: tuple[Criterion, ...]` | 测试用例。`goal`交给流程，`criteria`留在评测侧。 |
| `evaluation/service.py:CheckResult` | `criterion_id: str`<br>`passed: bool`<br>`evidence: str` | 单项标准是否通过及对应证据。 |
| `evaluation/service.py:CaseResult` | `case_id: str`<br>`task_id: str`<br>`goal_passed: bool`<br>`subtasks_passed: int`<br>`subtasks_total: int`<br>`elapsed_seconds: float \| None`<br>`human_wait_seconds: float`<br>`checks: tuple[CheckResult, ...]`<br>`failure_reason: str \| None` | 单条用例的总体判定、子任务计数、耗时、检查明细和失败原因。 |
| `evaluation/service.py:EvaluationSummary` | `cases: tuple[CaseResult, ...]`<br>`goal_completion_rate: float \| None`<br>`subtask_completion_rate: float \| None` | 批量结果。分母为空时，对应完成率为`None`。 |

### 2.6 类型别名和状态值

| 类型 | 定义 | 用途 |
| --- | --- | --- |
| `contracts.py:JSONValue` | `Union[None, bool, int, float, str, list['JSONValue'], dict[str, 'JSONValue']]` | 可序列化的工具参数、结果和评测数据。 |
| `contracts.py:TaskStatus` | `Literal['running', 'waiting_for_user', 'completed', 'partial', 'failed', 'cancelled']` | 整项任务的运行、等待和终止状态。 |
| `contracts.py:StepStatus` | `Literal['proposed', 'accepted', 'changes_requested', 'running', 'waiting', 'completed', 'partial', 'failed', 'declined', 'cancelled']` | 子任务从协商到结束的状态。 |
| `contracts.py:ToolStatus` | `Literal['succeeded', 'failed', 'denied', 'unknown']` | 工具结果状态。`unknown`表示需要核查外部执行结果。 |
| `contracts.py:AgentDecision` | `Union[SendMessage, SendDirectMessage, Delegate, RespondToDelegation, CallTool, AskHuman, Finish]` | B每次返回的一个动作。普通聊天只使用发消息动作。 |
| `evaluation/service.py:ReadEvidence` | `Callable[[str, str], bytes]` | 证据回调接收`task_id`和`artifact_id`，返回文件字节。 |

## 3. 对接规则

- 会话与任务。`conversation_id`用于校验消息可见范围，`task_id`、`subtask_id`和`action_id`分别标识任务、子任务和工具操作。A只把已获准查看的消息、产物和运行证据交给对应接收方。
- 人工回复。澄清使用`HumanRequest.kind = "clarification"`，通过`HumanReply.kind = "answer"`传回答复。授权使用`kind = "approval"`并绑定`action_id`和原工具参数。有效回复只处理一次。参数变化时重新授权。
- 工具与产物。A依据`ToolSpec`校验工具参数和授权要求。C负责沙箱权限和跨Agent文件交接，D通过C提供的`WorkspaceAccess`操作文件与命令。具体工具的名称、参数和结果字段由C、D沿用这组接口定义。
- 记忆。C按`agent_id`查询和更新经验，A只把与当前Agent相关的执行结果交给C，再把取回的经验交给B用于决策。
- 评测。D以测试集标准核验实际证据，分别统计总体目标与子任务完成率。耗时覆盖分配至最终输出，人工等待另行记录。没有最终输出时保留失败证据。

---


## v2实现补充（公共v1协议不变）

| 接口/数据 | 当前接入 |
| --- | --- |
| agents.compose_task_outcome_summary | workflow/runtime.py:start_task注入同组最近两项摘要；保留文件归属，私聊答复不自动并入群摘要 |
| local_tools/services.py:create_services | 新增可选app_runner，原runner/git_runner保留；workflow/bootstrap.py:assemble_services按本机镜像和可信配置组装 |
| LocalTools工具目录 | 新增list_files、reuse_artifact和.json/.csv文件；脚本按任务或files清单打包 |
| 应用工具 | start_app(app_id,script,files?)、app_status(app_id)、stop_app(app_id)、export_app_data(app_id,path,output)；返回ToolResult，URL位于data，导出文件位于artifacts |
| CServices.external_tools(delegate) | 返回GitToolsAdapter；Git参数以实时ToolSpec为准，搜索下载继续委托D |
| Git批准 | A的_wait对git_push调用prepare_approval；submit_reply认证答复后调用record_reply；只执行保存的原ToolRequest |
| workflow/bootstrap.py:rebind_services | 恢复会话或变更角色时重建C和Git适配器，复用相同存储根目录 |
| evaluation/metrics.py | collect_metrics(runtime,task_id)返回指标；save_metrics保存单任务及会话汇总；仅用本地规则自动统计，旧人工确认字段保留兼容但不计为通过 |
| 验收条件 | intake返回值仍可按原四项解包，附acceptance元数据；workflow.acceptance按task_id保存description/rule/expected；不能机械验证的项为manual |

子任务完成率由本地程序自动检查；completed只记为执行结束，不自动通过，旧人工确认也不计为通过。开发按真实脚本测试、浏览器操作按实际断言、发布按登记的正式启动与页面就绪记录检查；文件只检查明确给出的路径和文本规则。各子任务独立核验，不混用同一Agent其他子任务的结果。总体目标比例按有证据的验收结果统计，待验证项仍保留在分母。D的quality_llm为可选辅助评审；不自动触发模型或重跑任务。


### 应用身份和正式部署约束

同一会话支持多个应用。workflow/applications.py:ApplicationTools包装LocalTools，不改公共Protocol。协调者调用register_application(name,publisher_id,existing_app_id?)创建固定应用身份和运行编号；续作由入口application元数据绑定原application_id，只有登记发布者可启动/停止正式实例。未登记实例必须start_app(...,purpose="test")，测试地址不作为正式入口。list_applications返回当前群登记及旧实例元信息。旧实例接管须真实用户批准，不复制或合并业务数据。登记和任务绑定随session.json保存，恢复后仍校验。目标不明确时先澄清，不默认为最后一个应用。发布者离开团队时拒绝隐式改换数据归属。

首次登记补充：入口误标mode=none时，若当前群没有正式登记或旧数据实例，协调者的首次register_application可建立新身份；当前任务显式启动的测试实例不阻挡首次正式登记。已有应用的续作仍不能重复登记。真实用户对同一登记action_id的明确批准可授权新建，模型文字声明不能替代批准；旧数据接管仍走原审批规则。

### 网页检查和验收证据

| 接口/数据 | 输入与输出 |
| --- | --- |
| workflow/applications.py:ApplicationTools中的test_browser工具 | 输入app_id、cases(JSON数组字符串)。后端从C的app_status获取本执行者的真实本机地址，不能由模型输入任意URL。返回ToolResult.data.browser。非空cases仅允许独立测试实例，正式应用只允许空数组观察。 |
| cases | 每项name、可选criterion_ids(当前任务验收项编号字符串数组)、steps。动作支持fill/select/click/reload/assert_text/assert_count，以及assert_response(path,method,status)。响应断言只允许200-499，并须配合本用例页面断言；预期4xx单独记入expected_responses，未声明4xx、5xx、连接失败和页面错误仍判失败。除reload外需selector；填值、选择、文本断言及数量断言需value。每例至少有一条断言，最多8例、合计35步。 |
| evaluation/browser_checks.py:browser_check | 接收可信本机url或独立html、cases，启动受限的独立浏览器进程，返回status、syntax、page_errors、request_errors、controls、cases等实际结果。passed仅证明执行的检查通过；unverified表示检查未完成；非HTML首页为not_applicable。 |
| web_readiness / html_readiness | A生成的检查记录，不是模型可调用的伪造证明。正式应用启动后检查实际URL；独立HTML交付检查不可变产物。运行记录传给B用于修复，并用于指标计算。只观察不能证明预约等交互通过。 |
| evaluation/evidence.py | 从真实ToolRecord提取浏览器或脚本测试证据；Agent的finish声明不充当测试结果。workflow.verification_overrides仅为旧会话兼容保留，不参与自动统计；HTML检查缓存仍随session.json保存。 |
| evaluation/metrics.py:collect_metrics | 除原字段外返回subtasks_executed、subtasks_unverified、subtask_checks。assessment_method固定为local_rules；subtask_checks中的checks列出适用规则和结果。subtasks_passed为本地检查通过数量；失败和待验证项保留在subtasks_total分母。网页应用不能仅因Python/HTTP测试通过而计为前端通过。 |

有语法错误、运行错误或一直加载的页面不能以completed正式宣称可用；无法修复或检查未完成时如实部分交付。浏览器用例只证明实际断言覆盖的内容，不自动证明整个应用正确。本轮没有加入测试版本与发布版本的强绑定，也没有迁移历史业务数据。

# Module Interface Agreement v1

This agreement documents the interfaces and shared data types defined in the current Python skeleton. Function_Interface.md shows how those interfaces connect for each feature. The CLI, task workflow, and service implementations are pending.

## 1. Function interfaces

### 1.1 Startup, conversations, and tasks

| Caller | Interface | Parameters and sources | Return and destination |
| --- | --- | --- | --- |
| Application setup | `workflow/engine.py:create_workflow(...)` | `agents: AgentService`, `local_tools: LocalTools`, `memory: MemoryService`, `external_tools: ExternalTools`<br>`agents` (B's decision service), `local_tools` (C's local tools), `memory` (C's memory service), and `external_tools` (D's external tools). | `Workflow`<br>Pass `workflow` to `main.py:run` or `evaluation/service.py:Evaluator.run_suite`. |
| CLI launcher | `main.py:run(...)` | `workflow: Workflow`<br>`workflow` comes from `workflow/engine.py:create_workflow`. | `int`<br>Returns an exit code to the launcher. Uses `Workflow` to manage conversations, tasks, and human replies. |
| `main.py:run`、`evaluation/service.py:Evaluator.run_suite` | `workflow/engine.py:Workflow.open_conversation(...)` | `creator_id: str`, `kind: Literal['group', 'direct']`, `participants: tuple[Participant, ...]`<br>`creator_id` (creator), `kind` (group or direct), and `participants` (members). | `Conversation`<br>Returns `conversation` to the caller. A group includes a user and multiple agents. A direct chat includes one user and one agent. |
| `main.py:run` | `workflow/engine.py:Workflow.send_message(...)` | `conversation_id: str`, `sender_id: str`, `text: str`, `task_id: str \| None = None`<br>`conversation_id` (conversation), `sender_id` (sender), `text` (body), and `task_id` (optional linked task). | `Message`<br>Checks identity and access, records and delivers the message, and returns `message` to the UI. |
| `main.py:run` | `workflow/engine.py:Workflow.read_messages(...)` | `conversation_id: str`, `viewer_id: str`<br>`conversation_id` (conversation) and `viewer_id` (viewer). | `tuple[Message, ...]`<br>Returns `messages` visible to the viewer. |
| `main.py:run` | `workflow/engine.py:Workflow.advance_chat(...)` | `conversation_id: str`, `user_id: str`<br>`conversation_id` (conversation) and `user_id` (user advancing the chat). | `tuple[Message, ...]`<br>Passes visible context to `agents/decision.py:AgentService.decide`, processes messaging actions, and returns new visible `messages`. |
| `main.py:run`、`evaluation/service.py:Evaluator.run_suite` | `workflow/engine.py:Workflow.start_task(...)` | `conversation_id: str`, `user_id: str`, `goal: str`, `coordinator_id: str`<br>`conversation_id` (conversation), `user_id` (submitter), `goal` (objective), and `coordinator_id` (coordinator, present in the chat and agent directory). | `TaskUpdate`<br>Records assignment time, creates the root subtask, and returns `update`. |
| `main.py:run`、`evaluation/service.py:Evaluator.run_suite` | `workflow/engine.py:Workflow.run_until_blocked(...)` | `task_id: str`, `user_id: str`<br>`task_id` (task ID) and `user_id` (user advancing the task). | `TaskUpdate`<br>Handles decisions, tools, delegation, and approvals. Returns `update` when the task ends or no work can advance, with requests and artifacts visible to the current user. |
| `main.py:run`、`evaluation/service.py:Evaluator.run_suite` | `workflow/engine.py:Workflow.submit_reply(...)` | `reply: HumanReply`<br>`reply` is built by the UI or evaluation callback from the original request. | `TaskUpdate`<br>Matches the task, conversation, request, responder, and reply type. Records a valid reply once and returns `update`. `run_until_blocked` then continues the task. |
| `evaluation/service.py:Evaluator.run_suite` | `workflow/engine.py:Workflow.get_run(...)` | `task_id: str`<br>`task_id` (task being evaluated). | `TaskRun`<br>Returns `run`, which the caller passes to `evaluation/service.py:Evaluator.evaluate_case`. |

### 1.2 Agent decisions

| Caller | Interface | Parameters and sources | Return and destination |
| --- | --- | --- | --- |
| `workflow/engine.py:Workflow.start_task`、`workflow/engine.py:Workflow.run_until_blocked` | `agents/decision.py:AgentService.list_agents(...)` | — | `tuple[AgentSpec, ...]`<br>Returns the `agents` directory for validating the coordinator and building collaboration context. |
| `workflow/engine.py:Workflow.advance_chat`、`workflow/engine.py:Workflow.run_until_blocked` | `agents/decision.py:AgentService.decide(...)` | `context: AgentContext`<br>`context` contains the current agent, conversations, visible messages, task, prior results, tools, human replies, and memories. | `AgentDecision`<br>Uses DeepSeek or HKGAI to produce and return one `decision`. Ordinary chat returns a messaging action. |

### 1.3 Local tools, private workspaces, and memory

| Caller | Interface | Parameters and sources | Return and destination |
| --- | --- | --- | --- |
| `workflow/engine.py:Workflow.run_until_blocked` | `local_tools/workspace.py:LocalTools.list_tools(...)` | — | `tuple[ToolSpec, ...]`<br>Returns `local_specs` for request validation in A and tool selection in B. Covers file CRUD, script writing, testing and execution, and controlled artifact handoffs. |
| `workflow/engine.py:Workflow.run_until_blocked` | `local_tools/workspace.py:LocalTools.execute(...)` | `request: ToolRequest`<br>A builds `request` from the agent's action with task, subtask, action, agent, tool name, and arguments. | `ToolResult`<br>Executes in the relevant agent's sandbox and returns `result` with the original `task_id` and `action_id`, status, data, artifacts, or error. |
| `workflow/engine.py:Workflow.run_until_blocked` | `local_tools/workspace.py:LocalTools.workspace_for(...)` | `agent_id: str`<br>`agent_id` comes from `request.agent_id`. | `WorkspaceAccess`<br>Returns the agent-bound `workspace`. A passes it with the request to `external_tools/service.py:ExternalTools.execute`. |
| `external_tools/service.py:ExternalTools.execute` | `local_tools/workspace.py:WorkspaceAccess.read_artifact(...)` | `artifact_id: str`<br>`artifact_id` (artifact to read). | `bytes`<br>Returns authorized file `content` to the external tool. |
| `external_tools/service.py:ExternalTools.execute` | `local_tools/workspace.py:WorkspaceAccess.write_file(...)` | `relative_path: str`, `content: bytes`<br>`relative_path` (path relative to the bound workspace) and `content` (file bytes). | `ArtifactRef`<br>Returns `artifact`, which the external tool can include in `ToolResult.artifacts`. |
| `external_tools/service.py:ExternalTools.execute` | `local_tools/workspace.py:WorkspaceAccess.run_command(...)` | `argv: tuple[str, ...]`, `timeout_seconds: float`<br>`argv` (command and arguments) and `timeout_seconds` (execution timeout in seconds). | `CommandResult`<br>Runs an allowed command in the bound sandbox and returns `command_result` for the external tool to build its result. |
| `evaluation/service.py:Evaluator.evaluate_case` through the `read_evidence` callback | `local_tools/workspace.py:LocalTools.read_evidence(...)` | `task_id: str`, `artifact_id: str`<br>`task_id` (task under evaluation) and `artifact_id` (evidence artifact). | `bytes`<br>Returns file `content` released as evidence for that task. |
| `workflow/engine.py:Workflow.run_until_blocked` | `local_tools/memory.py:MemoryService.recall(...)` | `agent_id: str`, `goal: str`<br>`agent_id` (current agent) and `goal` (current subtask goal). | `tuple[MemoryEntry, ...]`<br>Returns that agent's `memories`. A passes them to `agents/decision.py:AgentService.decide` in `AgentContext.memories`. |
| `workflow/engine.py:Workflow.run_until_blocked` | `local_tools/memory.py:MemoryService.learn(...)` | `outcome: AgentOutcome`<br>`outcome` contains success or failure evidence visible to that agent and is submitted at task end. | `MemoryUpdate`<br>Returns `memory_update`. A records it in `TaskRun.memory_updates` for evaluation. |

### 1.4 External tools and evaluation

| Caller | Interface | Parameters and sources | Return and destination |
| --- | --- | --- | --- |
| `workflow/engine.py:Workflow.run_until_blocked` | `external_tools/service.py:ExternalTools.list_tools(...)` | — | `tuple[ToolSpec, ...]`<br>Returns `external_specs` describing web search, data retrieval, Git commits, GitHub pushes, and approval requirements. |
| `workflow/engine.py:Workflow.run_until_blocked` | `external_tools/service.py:ExternalTools.execute(...)` | `request: ToolRequest`, `workspace: WorkspaceAccess`<br>`request` (tool call built by A) and `workspace` (workspace provided by C for the requesting agent). | `ToolResult`<br>Uses `WorkspaceAccess` as needed. Returns `result` to A with the original `task_id` and `action_id` and evidence such as sources, downloads, commit IDs, remote confirmation, or errors. |
| Batch evaluation entry point | `evaluation/service.py:Evaluator.run_suite(...)` | `cases: tuple[EvaluationCase, ...]`, `workflow: Workflow`, `read_evidence: ReadEvidence`, `answer_request: Callable[[HumanRequest], HumanReply]`<br>`cases` (test cases), `workflow` (A's workflow), `read_evidence` (C's evidence reader), and `answer_request` (callback from `HumanRequest` to `HumanReply`). | `EvaluationSummary`<br>Opens conversations, advances case tasks, answers requests via the callback, and returns `summary` after scoring cases. |
| `evaluation/service.py:Evaluator.run_suite` | `evaluation/service.py:Evaluator.evaluate_case(...)` | `case: EvaluationCase`, `run: TaskRun`, `read_evidence: ReadEvidence`<br>`case` (with criteria), `run` (from `workflow/engine.py:Workflow.get_run`), and `read_evidence` (C's evidence reader). | `CaseResult`<br>Checks the overall goal and subtasks against actual evidence, calculates elapsed time from `assigned_at` to `final_output_at`, and returns `result`. |
| `evaluation/service.py:Evaluator.run_suite` | `evaluation/service.py:Evaluator.summarize(...)` | `results: tuple[CaseResult, ...]`<br>`results` (the return values from `evaluate_case`). | `EvaluationSummary`<br>Returns batch `summary` with goal and subtask completion rates. Per-case timings and other details remain in `cases`. |

## 2. Shared data

### 2.1 Conversations, tasks, and tools

| Data type | Fields | Purpose |
| --- | --- | --- |
| `contracts.py:Participant` | `participant_id: str`<br>`kind: Literal['human', 'agent']` | A conversation participant. `kind` distinguishes a human from an agent. |
| `contracts.py:Conversation` | `conversation_id: str`<br>`kind: Literal['group', 'direct']`<br>`participants: tuple[Participant, ...]` | `kind` distinguishes group and direct chats. `participants` controls access. |
| `contracts.py:Message` | `message_id: str`<br>`conversation_id: str`<br>`sender_id: str`<br>`text: str`<br>`task_id: str \| None = None` | Route and read messages by `conversation_id`. `task_id` can link a message to a task. |
| `contracts.py:AgentSpec` | `agent_id: str`<br>`role: str`<br>`capabilities: tuple[str, ...]` | B's directory entry for an agent, including its role and capabilities. |
| `contracts.py:ArtifactRef` | `artifact_id: str`<br>`owner_agent_id: str`<br>`name: str`<br>`media_type: str` | An artifact reference with its owner, name, and media type. C verifies read access using `artifact_id`. |
| `contracts.py:Subtask` | `subtask_id: str`<br>`task_id: str`<br>`parent_subtask_id: str \| None`<br>`delegator_id: str`<br>`assignee_id: str`<br>`goal: str`<br>`depends_on: tuple[str, ...]`<br>`status: StepStatus`<br>`negotiation_note: str \| None = None`<br>`summary: str \| None = None`<br>`artifacts: tuple[ArtifactRef, ...] = ()` | A tracks the parent subtask, delegator, assignee, and dependencies. Negotiation notes and outcomes go back to the delegator. |
| `contracts.py:ToolSpec` | `name: str`<br>`description: str`<br>`input_schema: dict[str, JSONValue]`<br>`requires_approval: bool` | C and D declare tool names, argument schemas, and approval requirements to A, which shares the applicable specs with B. |
| `contracts.py:ToolRequest` | `task_id: str`<br>`subtask_id: str`<br>`action_id: str`<br>`agent_id: str`<br>`tool_name: str`<br>`arguments: dict[str, JSONValue]` | A binds B's tool action to the current task, subtask, action, and agent before passing it to C or D. |
| `contracts.py:ToolResult` | `task_id: str`<br>`action_id: str`<br>`status: ToolStatus`<br>`data: dict[str, JSONValue]`<br>`artifacts: tuple[ArtifactRef, ...] = ()`<br>`error: str \| None = None` | C or D returns the original `task_id` and `action_id` together with status, data, artifacts, and error details. |
| `contracts.py:ToolRecord` | `request: ToolRequest`<br>`result: ToolResult`<br>`started_at: datetime \| None`<br>`finished_at: datetime` | A records the tool request, result, and times. `started_at` is `None` if the action was denied or failed validation before execution. |

### 2.2 Human replies, memory, and run records

| Data type | Fields | Purpose |
| --- | --- | --- |
| `contracts.py:HumanRequest` | `task_id: str`<br>`subtask_id: str`<br>`request_id: str`<br>`conversation_id: str`<br>`recipient_id: str`<br>`kind: Literal['clarification', 'approval']`<br>`prompt: str`<br>`action_id: str \| None = None` | A sends a clarification or approval request to the designated user. Approval is tied to the original action through `action_id`. |
| `contracts.py:HumanReply` | `task_id: str`<br>`request_id: str`<br>`conversation_id: str`<br>`sender_id: str`<br>`kind: Literal['answer', 'approve', 'reject', 'cancel']`<br>`text: str \| None = None` | The UI or evaluator returns the original task, request, and conversation IDs with the responder and reply. |
| `contracts.py:MemoryEntry` | `memory_id: str`<br>`agent_id: str`<br>`source_task_id: str`<br>`lesson: str` | One lesson retrieved by C, linked to its owning agent and source task. |
| `contracts.py:MemoryUpdate` | `agent_id: str`<br>`task_id: str`<br>`changed_memory_ids: tuple[str, ...]`<br>`summary: str` | C reports which memory entries changed for the task. |
| `contracts.py:AgentOutcome` | `task_id: str`<br>`agent_id: str`<br>`goal: str`<br>`task_status: TaskStatus`<br>`subtasks: tuple[Subtask, ...]`<br>`tool_records: tuple[ToolRecord, ...]`<br>`memory_ids_recalled: tuple[str, ...]`<br>`summary: str \| None`<br>`error: str \| None` | A provides evidence for C to learn from, including subtasks and tool records visible to the agent, recalled memory IDs, and the outcome. |
| `contracts.py:AgentContext` | `task_id: str \| None`<br>`goal: str \| None`<br>`agent_id: str`<br>`active_subtask: Subtask \| None`<br>`artifacts: tuple[ArtifactRef, ...]`<br>`conversations: tuple[Conversation, ...]`<br>`visible_messages: tuple[Message, ...]`<br>`collaborators: tuple[AgentSpec, ...]`<br>`tools: tuple[ToolSpec, ...]`<br>`subtasks: tuple[Subtask, ...]`<br>`tool_records: tuple[ToolRecord, ...]`<br>`human_replies: tuple[tuple[HumanRequest, HumanReply], ...]`<br>`memories: tuple[MemoryEntry, ...]` | A passes this decision context to B. In ordinary chat, `task_id`, `goal`, and `active_subtask` are `None`. |
| `contracts.py:TaskUpdate` | `task_id: str`<br>`status: TaskStatus`<br>`pending_requests: tuple[HumanRequest, ...]`<br>`summary: str \| None`<br>`artifacts: tuple[ArtifactRef, ...]` | A returns task status, pending requests visible to the current user, a summary, and artifacts to the UI or evaluator. |
| `contracts.py:TaskRun` | `task_id: str`<br>`goal: str`<br>`status: TaskStatus`<br>`assigned_at: datetime`<br>`final_output_at: datetime \| None`<br>`ended_at: datetime \| None`<br>`human_wait_seconds: float`<br>`messages: tuple[Message, ...]`<br>`subtasks: tuple[Subtask, ...]`<br>`tool_records: tuple[ToolRecord, ...]`<br>`artifacts: tuple[ArtifactRef, ...]`<br>`summary: str \| None`<br>`error: str \| None`<br>`recalled_memory_ids: tuple[str, ...]`<br>`memory_updates: tuple[MemoryUpdate, ...]`<br>`memory_errors: tuple[str, ...]` | A provides the evaluator with task status, timestamps, conversation and tool evidence, artifacts, and memory changes. `final_output_at` can be `None`. |

### 2.3 Agent actions

| Data type | Fields | Purpose |
| --- | --- | --- |
| `contracts.py:SendMessage` | `conversation_id: str`<br>`text: str` | Send a message to the specified conversation. |
| `contracts.py:SendDirectMessage` | `human_id: str`<br>`text: str` | Message the specified user privately. A finds or opens the corresponding direct chat. |
| `contracts.py:Delegate` | `assignee_id: str`<br>`goal: str`<br>`depends_on: tuple[str, ...] = ()`<br>`revises_subtask_id: str \| None = None` | Propose a subtask with optional dependencies or identify an earlier subtask to revise. |
| `contracts.py:RespondToDelegation` | `subtask_id: str`<br>`response: Literal['accept', 'decline', 'request_changes']`<br>`note: str = ''` | Accept, decline, or request changes to a delegation, with an optional note. |
| `contracts.py:CallTool` | `name: str`<br>`arguments: dict[str, JSONValue]`<br>`approval_prompt: str \| None = None` | B proposes a tool name, arguments, and an optional approval prompt. A checks the tool spec for approval requirements. |
| `contracts.py:AskHuman` | `conversation_id: str`<br>`recipient_id: str`<br>`question: str` | Ask the specified user in a conversation for clarification. |
| `contracts.py:Finish` | `outcome: Literal['completed', 'partial', 'failed']`<br>`summary: str`<br>`artifacts: tuple[ArtifactRef, ...] = ()` | Submit the current outcome, summary, and artifacts. A returns the subtask result to the delegator or produces the final task output. |

### 2.4 Command results

| Data type | Fields | Purpose |
| --- | --- | --- |
| `local_tools/workspace.py:CommandResult` | `exit_code: int \| None`<br>`stdout: str`<br>`stderr: str`<br>`timed_out: bool` | C returns the exit code, standard output, standard error, and timeout flag after running a command. |

### 2.5 Evaluation data

| Data type | Fields | Purpose |
| --- | --- | --- |
| `evaluation/service.py:Criterion` | `criterion_id: str`<br>`description: str`<br>`scope: str`<br>`rule: str`<br>`expected: JSONValue` | An individual criterion. `scope` is `goal` for the overall goal or a subtask identifier from the test case. |
| `evaluation/service.py:EvaluationCase` | `case_id: str`<br>`goal: str`<br>`criteria: tuple[Criterion, ...]` | A test case. `goal` goes to the workflow, and `criteria` stay with the evaluator. |
| `evaluation/service.py:CheckResult` | `criterion_id: str`<br>`passed: bool`<br>`evidence: str` | The pass result and evidence for one criterion. |
| `evaluation/service.py:CaseResult` | `case_id: str`<br>`task_id: str`<br>`goal_passed: bool`<br>`subtasks_passed: int`<br>`subtasks_total: int`<br>`elapsed_seconds: float \| None`<br>`human_wait_seconds: float`<br>`checks: tuple[CheckResult, ...]`<br>`failure_reason: str \| None` | The goal result, subtask counts, timing, checks, and failure reason for one case. |
| `evaluation/service.py:EvaluationSummary` | `cases: tuple[CaseResult, ...]`<br>`goal_completion_rate: float \| None`<br>`subtask_completion_rate: float \| None` | Batch results. A completion rate is `None` if its denominator is zero. |

### 2.6 Type aliases and status values

| Type | Definition | Purpose |
| --- | --- | --- |
| `contracts.py:JSONValue` | `Union[None, bool, int, float, str, list['JSONValue'], dict[str, 'JSONValue']]` | Serializable values for tool arguments, results, and evaluation data. |
| `contracts.py:TaskStatus` | `Literal['running', 'waiting_for_user', 'completed', 'partial', 'failed', 'cancelled']` | Running, waiting, and terminal states of a task. |
| `contracts.py:StepStatus` | `Literal['proposed', 'accepted', 'changes_requested', 'running', 'waiting', 'completed', 'partial', 'failed', 'declined', 'cancelled']` | Subtask states from negotiation to completion. |
| `contracts.py:ToolStatus` | `Literal['succeeded', 'failed', 'denied', 'unknown']` | Tool outcome states. `unknown` indicates that the external outcome needs verification. |
| `contracts.py:AgentDecision` | `Union[SendMessage, SendDirectMessage, Delegate, RespondToDelegation, CallTool, AskHuman, Finish]` | One action returned by B per decision. Ordinary chat uses messaging actions. |
| `evaluation/service.py:ReadEvidence` | `Callable[[str, str], bytes]` | The evidence callback receives `task_id` and `artifact_id` and returns file bytes. |

## 3. Integration rules

- Conversations and tasks. `conversation_id` determines message visibility. `task_id`, `subtask_id`, and `action_id` identify the task, subtask, and tool call. A only shares messages, artifacts, and run evidence with authorized recipients.
- Human replies. Use `HumanRequest.kind = "clarification"` for clarification and `HumanReply.kind = "answer"` to send the answer. Approval uses `kind = "approval"` and binds the `action_id` and original tool arguments. Process a valid reply once. Request approval again if the arguments change.
- Tools and artifacts. A validates arguments and approval requirements against `ToolSpec`. C controls sandbox access and file handoffs. D uses C's `WorkspaceAccess` for files and commands. C and D define the concrete tool names, arguments, and result fields through these interfaces.
- Memory. C recalls and updates experience by `agent_id`. A sends relevant execution results to C and passes recalled memories to B for decisions.
- Evaluation. D checks actual evidence against the test criteria and reports goal and subtask completion rates separately. Elapsed time runs from assignment to final output. Human waiting time is tracked separately. Retain failure evidence when there is no final output.

## v2 implementation additions (public v1 protocols unchanged)

The A runtime injects B's structured continuation summaries, excluding private replies. C adds list_files, reuse_artifact, JSON/CSV and app lifecycle tools. create_services accepts optional app_runner; assemble_services/rebind_services bind available Docker backends without changing Workflow or contracts. App URLs are ToolResult.data, exports are artifacts. GitToolsAdapter replaces legacy D Git handlers: A calls prepare_approval and record_reply, then executes the frozen ToolRequest. Uncertain writes require read-only reconciliation.

evaluation/metrics.py collects and saves per-task and conversation metrics. Intake keeps its four unpackable values and attaches acceptance metadata; workflow.acceptance is persisted by task_id. Completed delegated-step status is only an execution counter. The displayed subtask completion rate uses local rules only: real script tests, browser assertions, registered production startup/readiness, and explicit artifact path/text conditions. Historical human flags do not count. Results stay scoped to the actual subtask; unverified steps remain in the denominator. Uncheckable content remains unverified; quality_llm is opt-in and never runs implicitly during rendering.

### Application identity and production deployment

ApplicationTools wraps LocalTools with a per-application registry. The coordinator registers a unique publisher and fixed runtime ID; task application metadata binds upgrades to that ID. Other starts must explicitly use purpose="test" and independent data. Tests/legacy instances are not production links. Adopting an existing instance requires an authenticated user approval, preserves its owner and data, and never merges records automatically. Registry/bindings survive session restore. Ambiguous application targets are clarified; removed publishers are not silently replaced.

First registration: when intake returns mode=none for an empty group with no old data instances, the coordinator's first explicit registration can create a new identity. Current-task purpose=test instances do not block it. Existing-app continuations still cannot re-register. An authenticated approval bound to that exact registration action_id can authorize a new application; model claims cannot. Legacy adoption retains its original approval requirements.

### Browser checks and acceptance evidence

| Interface/data | Inputs and outputs |
| --- | --- |
| workflow/applications.py:ApplicationTools test_browser tool | Takes app_id and cases (a JSON-array string); C app_status supplies the caller-owned local URL. The model cannot supply an arbitrary URL. Returns ToolResult.data.browser. Nonempty cases are restricted to independent test instances; production accepts observation with an empty array only. |
| cases | Each case has name, optional criterion_ids (current criterion index strings), and steps. Allowed actions: fill/select/click/reload/assert_text/assert_count and assert_response(path,method,status). Response assertions allow 200-499 and require a page assertion in the same case. Expected 4xx entries go to expected_responses; undeclared 4xx, all 5xx, connection failures and page errors still fail. All except reload require selector; input/selection/text/count assertions require value. At least one assertion per case, at most 8 cases and 35 steps total. |
| evaluation/browser_checks.py:browser_check | Takes a trusted local url or standalone html, plus cases. A bounded, isolated browser process returns status, syntax, page_errors, request_errors, controls and cases. passed means only the executed checks passed; unverified means incomplete; a non-HTML root is not_applicable. |
| web_readiness / html_readiness | Trusted runtime-generated records, not model-callable evidence. Production startup checks the served URL; standalone HTML delivery checks its immutable artifact. Records feed B repair decisions and metrics. Observation alone does not verify business interactions. |
| evaluation/evidence.py | Extracts browser/script evidence from actual ToolRecord entries. Finish declarations are not test evidence. workflow.verification_overrides is retained only for old-session compatibility and is ignored by automatic metrics. HTML check caches survive session restoration. |
| evaluation/metrics.py:collect_metrics | Adds subtasks_executed, subtasks_unverified and subtask_checks. assessment_method is local_rules; each subtask_checks row includes the applicable checks. subtasks_passed counts local-rule passes; failed/unverified steps remain in subtasks_total. Python/HTTP tests alone do not certify an application frontend. |

Syntax/runtime errors or a stuck loading state prevent a usable-page completion claim. Unresolved or unavailable checks require an honest partial delivery. Assertions certify only their actual coverage. Test-to-release version binding and historical business-data migration are outside this change.

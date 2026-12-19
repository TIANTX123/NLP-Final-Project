# B · Agent 决策模块

本目录实现期末项目中的 **B**：接入 DeepSeek（OpenAI 兼容），负责角色目录与每一步 `AgentDecision`。  
对外与 A 的约定见仓库根目录 [`Interfaces.md`](../Interfaces.md)、[`Function_Interface.md`](../Function_Interface.md)。

---

## 1. B 负责什么

| 负责 | 不负责 |
| --- | --- |
| 当前有哪些 Agent（`list_agents`） | 群聊/任务调度（A · `workflow`） |
| 根据 `AgentContext` 选下一步动作（`decide`） | 沙箱文件与记忆（C） |
| 角色提示词与 LLM 调用 | 搜索 / Git / 批量评测（D） |
| 组装时**写入**角色定义（`configure_agents`） | 任务正文 `goal`（由 A 的 `start_task` 传入） |

未配置时使用兼容默认三角色：`coordinator` / `researcher` / `writer`（便于旧 demo 联调）。  
自定义人数与类型：组装层调用 `configure_agents`，传入 `RoleConfig` 列表。

---

## 2. 设计流程

```text
组装层：agents.configure_agents([...], coordinator_id=...)
        ↓
DeepSeekAgentService（持有当前 ScenarioPack）
        ↓
create_workflow(agents, local, memory, external)   # A 组装
        ↓
open_conversation(participants = human + list_agents())
        ↓
start_task(..., goal=任务文本, coordinator_id=get_pack().coordinator_id)
        ↓
run_until_blocked / advance_chat
        → 反复调用 decide(context)
        → 返回 SendMessage | Delegate | CallTool | AskHuman | ...
        → A 执行后把结果写回 context
```

```mermaid
flowchart LR
  assemble[configure_agents 写入角色] --> svc[DeepSeekAgentService]
  svc -->|"list_agents / decide"| A[Workflow A]
  A -->|"start_task goal"| task[任务文本]
  svc --> LLM[DeepSeek]
```

**同场景 Task1 → Task2**：同一群聊、同一角色包；Task1 结束后用 `compose_task_outcome_summary(...)` 生成成果摘要，注入 Task2 的 `goal` 前缀或一条 `MemoryEntry.lesson`，再 `start_task` 换新目标。决策规则会要求先 `call_tool` 读取摘要中的代码/数据，再扩展实现。  
**换场景**：重新 `configure_agents`，再 **新开** `open_conversation`。

**产物格式**：普通文档优先 `.md` / `.txt`；幻灯片或浏览器翻页演示允许 `.html`（`text/html`）。

---

## 3. 接口说明（两层）

### 3.1 运行口（Interfaces Protocol，A 的 Workflow 调用）

定义见 [`decision.py`](decision.py) 的 `AgentService`：

| 方法 | 含义 |
| --- | --- |
| `list_agents() -> tuple[AgentSpec, ...]` | 当前角色目录；用于建群、`start_task` 校验 coordinator、构造 `collaborators` |
| `decide(context: AgentContext) -> AgentDecision` | 根据上下文产出**一个**动作 |

`AgentDecision` 七种：`SendMessage` / `SendDirectMessage` / `Delegate` / `RespondToDelegation` / `CallTool` / `AskHuman` / `Finish`。

### 3.2 配置口（B 实现 API，组装层调用）

实现类：[`service.py`](service.py) 的 `DeepSeekAgentService`。

| API | 含义 |
| --- | --- |
| `configure_agents(roles, *, coordinator_id, ...)` | **唯一推荐的外部定义方式**：传入角色列表 |
| `DeepSeekAgentService(pack=...)` / `load_pack(pack)` | 用已构造的 `ScenarioPack` 替换当前组 |
| `get_pack()` | 读取当前包（含 `coordinator_id`） |
| `compose_task_outcome_summary(...)` | Task1 结束后生成结构化成果摘要（产物、路径、用户偏好）；也可用模块函数同名 API |

类型（[`roles.py`](roles.py)）：

- `RoleConfig(agent_id, role, prompt, capabilities=())` — `prompt` 为该角色职责说明  
- `ScenarioPack` — 当前生效的一组角色；也可 `ScenarioPack.from_roles(...)` 再 `load_pack`

配置口**没有**任务字段。任务文本一律：

```python
workflow.start_task(conversation_id, user_id, goal, agents.get_pack().coordinator_id)
```

---

## 4. 模块文件

| 文件 | 作用 |
| --- | --- |
| `decision.py` | `AgentService` Protocol |
| `roles.py` | `RoleConfig` / `ScenarioPack` / `DEFAULT_PACK` |
| `prompts.py` | 序列化 context、拼 system/user 消息（含 HTML / 续作规则） |
| `outcome_summary.py` | `compose_task_outcome_summary`：Task1→Task2 交接摘要 |
| `parse.py` | 模型 JSON → `AgentDecision` |
| `service.py` | `DeepSeekAgentService`：校验、重试、回退、配置口 |
| `llm_client.py` | DeepSeek 客户端、`FakeLLM`、加载 `agents/.env` |
| `verify_b.py` | 一键验证 |
| `run_demo_with_llm.py` | 轻量联调 |
| `smoke_midtest.py` | 老师软件工程 4 人冒烟 |
| `tests/` | 单元与集成测试 |

---

## 5. 组装示例（外部定义人数与类型）

```python
from agents import DeepSeekAgentService, RoleConfig
from contracts import Participant

agents = DeepSeekAgentService()
agents.configure_agents(
    [
        RoleConfig("lead", "Technical Lead", "You are the technical lead..."),
        RoleConfig("dev", "Software Developer", "You are the software developer..."),
        RoleConfig("qa", "Test Engineer", "You are the test engineer..."),
        RoleConfig("release", "Release Manager", "You are the release manager..."),
    ],
    coordinator_id="lead",
)

# workflow = create_workflow(agents, local_tools, memory, external_tools)
participants = (
    Participant("user", "human"),
    *(Participant(a.agent_id, "agent") for a in agents.list_agents()),
)
# group = workflow.open_conversation("user", "group", participants)
# workflow.start_task(group.conversation_id, "user", "任务全文", agents.get_pack().coordinator_id)
```

老师 Mid_Test 的角色说明：由组装层读 md 后填进 `RoleConfig.prompt`，再调用 `configure_agents`（B 不提供单独的目录加载器）。

---

## 6. 本地 API Key

1. 复制 [`agents/.env.example`](.env.example) 为 `agents/.env`  
2. 填写 `DEEPSEEK_API_KEY=`  
3. 不要提交 `agents/.env`

---

## 7. 怎么测

```powershell
Set-Location D:\learn\nlp\nlpfinal\NLP-Final-Project

python -m unittest discover -s agents/tests -v
python -m agents.verify_b
python -m agents.run_demo_with_llm --fake
python -m agents.smoke_midtest
```

配置口单测：`agents.tests.test_service_config`、`agents.tests.test_roles`。

---

## 8. 给 A 的对接要点

1. 建群 = `human + list_agents()`，勿写死三人。  
2. `start_task` 的 coordinator = `get_pack().coordinator_id`。  
3. `goal` 由 UI/评测提供，不塞进 B 配置口。  
4. 换背景：重新 `configure_agents` → 新会话；同背景第二题：同会话；Task1 结束后调用 `compose_task_outcome_summary`，把摘要写入 Task2 `goal` 前缀或 memory，再 `start_task`。  
5. 文档类默认 md/txt；需要 HTML 幻灯片时由任务 goal 写明，B 提示词已允许 `.html`（C 侧需能保存/交付 HTML）。

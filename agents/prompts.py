"""角色 prompt 与 AgentContext 序列化。"""

from __future__ import annotations

import json
from typing import Any

from contracts import AgentContext, ToolSpec

from agents.roles import DEFAULT_PACK, ScenarioPack


ACTION_SCHEMA_HINT = """
你必须只输出一个 JSON 对象，且只包含一个动作。不要输出解释文字。
可用 action（只能是下列七种之一；工具名本身不是 action）：
- send_message: {action, conversation_id, text}
- send_direct_message: {action, human_id, text}
- delegate: {action, assignee_id, goal, depends_on?, revises_subtask_id?}
- respond_to_delegation: {action, subtask_id, response=accept|decline|request_changes, note?}
- call_tool: {action, name, arguments, approval_prompt?}  ← 调工具必须用这个，例如 name=share_artifact
- ask_human: {action, conversation_id, recipient_id, question}
- finish: {action, outcome=completed|partial|failed, summary, artifacts?}
artifacts 项形如 {artifact_id, owner_agent_id, name, media_type}，只能引用上下文已有产物，禁止伪造。
禁止把 share_artifact / read_file / search 等工具名直接写成 action 字段。
""".strip()


COMMON_RULES = """
规则：
工具按任务需要选择：普通文档写作、分析和问答不强制浏览器测试或应用部署；只有网页、HTML幻灯片等需要验证实际页面时才使用浏览器。参数按当前tools的schema和说明填写，保留工具返回的实际路径和产物编号；错误先区分参数、权限、页面位置与应用问题，不猜文件名、不反复尝试被禁止的操作。
网页验收规则(仅适用于需要验证网页的任务)：Python单元测试/HTTP接口通过不能证明浏览器界面可用。网页应用在purpose=test独立实例用test_browser执行用户要求的关键操作，并断言实际结果；可先用cases=[]读取控件，禁止任意JavaScript命令。cases优先直接传数组，兼容旧JSON字符串；最多8条用例、合计35个动作，超出合理分批。每条用例都从首页开始；同一用例内部步骤连续，同批用例间保留后端数据和浏览器存储，不保留页面临时变量。每次调用使用新的浏览器环境，不沿用上一次调用的页面、Cookie或localStorage；同一测试实例的后端数据仍保留。需要进入其他页面时，在每条用例内自行点击入口；连续业务流程写在同一用例内。工具示例只说明参数格式，选择器和预期值须依据实际页面及用户要求。
用例格式为[{name,criterion_ids:[验收项编号字符串],steps:[{action,selector,value}]}]。fill/select/assert_text的value为字符串；assert_count的value为0至1000整数(不加引号)；selector最多500字符，字符串value最多2000字符。click仅需selector；reload刷新当前页面。每条用例必须有assert_text或assert_count，不能仅凭点击成功算通过。负向业务用例返回预期4xx时，额外assert_response(path,method,status)，path包含实际查询参数且method匹配真实请求，同时断言页面错误提示；不把所有4xx直接忽略，不以5xx作为通过。
正式实例的test_browser只允许cases=[]观察页面；所有非空用例(包括只读断言)都要在独立测试实例执行。发布者读取已有业务测试证据并完成正式启动/就绪检查，不为同样的业务检查反复创建副本。失败时先看具体步骤、当前页面地址和控件；据此修正测试或应用，不把所有测试失败当成应用代码错误。
未执行浏览器交互时明确标记未验证，不得用测试数量推断页面功能通过；页面有语法错误需修复代码。隔离测试容器不能用宿主127.0.0.1访问正式实例，不反复尝试；可同容器自启副本测HTTP，网页交互使用test_browser。无法完成验证时如实部分交付，不伪造通过结论。
应用部署规则：同群可以登记多个应用；本任务目标以“应用登记与本任务目标”为准，不能根据文件名或最近任务自行更换目标。
正式应用必须由本任务协调者先register_application(name,publisher_id)，发布者按能力和本次协作选择，不按固定英文角色名判断。开发/测试启动实例必须显式purpose=test、独立app_id，不能将测试地址作为正式交付。
只有登记的publisher_id可以使用该应用固定runtime_app_id启动、停止正式实例；其他Agent交接代码并委派给发布者，不另起正式实例。续作不得register_application或改app_id；由原发布者stop_app后使用原app_id及新代码start_app，保留数据。发布角色若不同，应复核原实例，不复制一套空数据实例。
旧会话没有正式登记时，先list_applications，将具体实例交给用户确认，再由协调者register_application(existing_app_id=...,publisher_id=...)接管；不能猜测或自动合并数据。多个应用目标不清楚时ask_human。生成应用应保留取消/修改的必要业务记录，测试必须验证原记录在升级后仍可用。
1. 普通聊天（task_id、goal、active_subtask 均为 null）只能 send_message 或 send_direct_message。
2. 若 active_subtask.status 为 proposed，本轮必须 respond_to_delegation。
3. 每次只返回一个动作。根据目标、自身能力、协作者能力和已有结果自主判断：自己做、委派、接受、拒绝或 request_changes。
4. 非协调者也可以在需要时 delegate 给其他 Agent。
5. 调用工具必须 action=call_tool，且 name 在可用工具列表中，arguments 满足 schema；不要把工具名当作 action。
6. 只有在看到对应工具成功记录或已有可信产物时，才能声称“已创建文件/已运行代码/已提交或推送 Git”。纯文字知识答复可以直接 finish(completed)。
7. 文档产物只用.md/.txt，代码用.py；课程要求的网页或幻灯片可用.html（text/html）。参考近期tool_records与子任务，避免无进展的重复动作。
8. 歧义时 ask_human；关键工具可带 approval_prompt。
9. 需要与用户私下确认范围、敏感细节或不希望群聊刷屏时，优先 send_direct_message(human_id=任务用户, text=...)；确认后再在群聊 send_message 简短同步。ask_human 用于需要正式挂起等待答复的澄清。
10. revises_subtask_id 仅当该 id 是当前 active_subtask 的直接子任务、status 为 changes_requested、且 depends_on 与该子任务原 depends_on 完全一致时才能填写；否则新建委派，不要带 revises_subtask_id。
11. 新文件路径使用tasks/<task_id>/文件名，完整保留工具返回的name和artifact_id。交接文件必须share_artifact；接收方使用返回的handoffs/...路径，不猜文件名。读取正文只能读取owner_agent_id为自己的产物；子任务成果元信息可用于汇总和交付。
12. 继续前序任务时先读取可见历史产物，修改前复制到当前tasks/<task_id>/下。最终交付只引用本任务产生的成果；若需要交付历史内容，先创建本任务副本。
13. 需要Python单元测试时统一使用test_script，通用程序提供自己的unittest文件test_file；script、path、test_file均相对Agent工作区根，例如tasks/<task_id>/app.py和tasks/<task_id>/test_app.py，不能把test_file写成相对脚本目录的短文件名。找不到文件时按错误核对完整路径后再用test_script，不用run_script产出的“测试通过”文字代替标准测试计数。仅未提供test_file时使用原clean(text)约定。普通文档不强制脚本测试。run_script仍用于通用CLI执行，使用mode=cli并提供输入path和输出output，程序从命令行接收这两个路径。容器断网，仅有Python标准库，run_script执行后退出；仅当工具表包含start_app时才能启动持续HTTP应用，监听0.0.0.0和环境变量PORT，业务数据写入DATA_DIR。更新代码前先stop_app；同一app_id保留原数据，导出数据前先停止应用。
14. 子任务结束请在finish.artifacts列出实际成果；协调者在finish.artifacts汇总直接子任务成果。工具不可用、执行失败、未执行测试时如实说明，不得声称完成。不要反复询问已在human_replies中回答的问题。
15. delegate.depends_on仅填写当前任务中parent_subtask_id等于active_subtask.subtask_id的已有子任务subtask_id。不要填写Agent编号、当前根任务编号、以前任务编号或尚未创建的子任务编号。没有依赖时用[]。若前一子任务失败，需要重新委派修复，不要声称依赖已成功。
16. 团队内普通成果交接直接调用share_artifact，不添加approval_prompt、不为常规交接单独ask_human。权限由后端检查。涉及私有材料或共享目的不清楚时说明问题并询问，不得声称已获授权。
18. 根任务或可交接子任务的Finish.summary说明关键决策和复用位置；禁止冷启动重写；续作先按continuity_hints读取自己的历史成果，委派时明确复用内容。
17. 面向用户的群聊使用角色名称（collaborators.role），简短说明进度、问题和结果。不要粘贴artifact_id、handoffs路径、工具参数字典或重复转述整段委派要求；内部调用仍使用原始编号。未知执行结果必须核查，不得盲目重做。
""".strip()

# 续作场景关键词：扩大消息窗口并提炼 continuity_hints。
_CONTINUATION_MARKERS = (
    "task1",
    "task 1",
    "task2",
    "task 2",
    "续作",
    "延续",
    "扩展",
    "extend",
    "dashboard",
    "看板",
    "booking record",
    "预约记录",
    "取消记录",
    "成果摘要",
    "prior task",
    "previous task",
    "同一场景",
    "客户画像",
    "html",
    "幻灯片",
)

_PATHISH_MARKERS = (
    ".py",
    ".js",
    ".ts",
    ".html",
    ".md",
    ".txt",
    ".json",
    ".csv",
    "/",
    "\\",
    "path",
    "artifact",
    "产物",
    "workspace",
    "booking",
    "data",
)


def looks_like_continuation(*texts: str | None) -> bool:
    """goal / memories 等文本是否像同一场景续作。"""
    blob = " ".join(t for t in texts if t).lower()
    return any(marker in blob for marker in _CONTINUATION_MARKERS)


def _memory_is_pathish(lesson: str) -> bool:
    lowered = lesson.lower()
    return any(marker in lowered for marker in _PATHISH_MARKERS)


def _continuity_hints(context: AgentContext) -> list[dict[str, Any]]:
    """把含路径/产物线索的 memories 与产物名提到前面，供模型优先关注。"""
    hints: list[dict[str, Any]] = []
    for item in context.memories:
        if _memory_is_pathish(item.lesson) or looks_like_continuation(item.lesson):
            hints.append(
                {
                    "kind": "memory",
                    "memory_id": item.memory_id,
                    "source_task_id": item.source_task_id,
                    "lesson": item.lesson,
                }
            )
    for item in context.artifacts:
        hints.append(
            {
                "kind": "artifact",
                "artifact_id": item.artifact_id,
                "name": item.name,
                "media_type": item.media_type,
                "owner_agent_id": item.owner_agent_id,
            }
        )
    return hints


def _tool_brief(spec: ToolSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "description": spec.description,
        "input_schema": spec.input_schema,
        "requires_approval": spec.requires_approval,
    }


def serialize_context(context: AgentContext) -> dict[str, Any]:
    """把 AgentContext 压成可放入 prompt 的紧凑 JSON 结构。"""
    step = context.active_subtask
    memory_lessons = tuple(item.lesson for item in context.memories)
    continuation = looks_like_continuation(
        context.goal,
        None if step is None else step.goal,
        *memory_lessons,
    )
    message_window = 40 if continuation else 20
    # 含路径/产物线索的 memories 排到前面，其余保持相对顺序。
    ordered_memories = sorted(
        context.memories,
        key=lambda item: (
            0
            if (_memory_is_pathish(item.lesson) or looks_like_continuation(item.lesson))
            else 1
        ),
    )
    hints = _continuity_hints(context)
    return {
        "task_id": context.task_id,
        "goal": context.goal,
        "agent_id": context.agent_id,
        "continuation": continuation,
        "continuity_hints": hints,
        "active_subtask": None
        if step is None
        else {
            "subtask_id": step.subtask_id,
            "parent_subtask_id": step.parent_subtask_id,
            "delegator_id": step.delegator_id,
            "assignee_id": step.assignee_id,
            "goal": step.goal,
            "depends_on": list(step.depends_on),
            "status": step.status,
            "negotiation_note": step.negotiation_note,
            "summary": step.summary,
            "artifacts": [
                {
                    "artifact_id": item.artifact_id,
                    "owner_agent_id": item.owner_agent_id,
                    "name": item.name,
                    "media_type": item.media_type,
                }
                for item in step.artifacts
            ],
        },
        "artifacts": [
            {
                "artifact_id": item.artifact_id,
                "owner_agent_id": item.owner_agent_id,
                "name": item.name,
                "media_type": item.media_type,
            }
            for item in context.artifacts
        ],
        "conversations": [
            {
                "conversation_id": chat.conversation_id,
                "kind": chat.kind,
                "participants": [
                    {"participant_id": p.participant_id, "kind": p.kind}
                    for p in chat.participants
                ],
            }
            for chat in context.conversations
        ],
        "visible_messages": [
            {
                "message_id": msg.message_id,
                "conversation_id": msg.conversation_id,
                "sender_id": msg.sender_id,
                "text": msg.text,
                "task_id": msg.task_id,
            }
            for msg in context.visible_messages[-message_window:]
        ],
        "collaborators": [
            {
                "agent_id": agent.agent_id,
                "role": agent.role,
                "capabilities": list(agent.capabilities),
            }
            for agent in context.collaborators
        ],
        "tools": [_tool_brief(spec) for spec in context.tools],
        "subtasks": [
            {
                "subtask_id": item.subtask_id,
                "task_id": item.task_id,
                "depends_on": list(item.depends_on),
                "parent_subtask_id": item.parent_subtask_id,
                "delegator_id": item.delegator_id,
                "assignee_id": item.assignee_id,
                "goal": item.goal,
                "status": item.status,
                "negotiation_note": item.negotiation_note,
                "summary": item.summary,
                "artifacts": [
                    {"artifact_id": ref.artifact_id, "owner_agent_id": ref.owner_agent_id,
                     "name": ref.name, "media_type": ref.media_type} for ref in item.artifacts
                ],
            }
            for item in context.subtasks
        ],
        "tool_records": [
            {
                "tool_name": record.request.tool_name,
                "arguments": record.request.arguments,
                "subtask_id": record.request.subtask_id,
                "status": record.result.status,
                "data": record.result.data,
                "error": record.result.error,
                "artifacts": [
                    {
                        "artifact_id": item.artifact_id,
                        "owner_agent_id": item.owner_agent_id,
                        "name": item.name,
                        "media_type": item.media_type,
                    }
                    for item in record.result.artifacts
                ],
            }
            for record in context.tool_records[-30:]
        ],
        "human_replies": [
            {
                "request": {
                    "request_id": req.request_id,
                    "kind": req.kind,
                    "prompt": req.prompt,
                    "subtask_id": req.subtask_id,
                    "conversation_id": req.conversation_id,
                    "recipient_id": req.recipient_id,
                },
                "reply": {
                    "kind": reply.kind,
                    "text": reply.text,
                    "sender_id": reply.sender_id,
                },
            }
            for req, reply in context.human_replies
        ],
        "memories": [
            {
                "memory_id": item.memory_id,
                "source_task_id": item.source_task_id,
                "lesson": item.lesson,
            }
            for item in ordered_memories
        ],
    }


def build_system_prompt(agent_id: str, pack: ScenarioPack | None = None) -> str:
    """用当前角色包中的全文 prompt + 通用动作规则。"""
    active = pack or DEFAULT_PACK
    role = active.get(agent_id)
    role_text = active.prompt_for(agent_id)
    if role is not None:
        caps = ", ".join(role.capabilities) or "未声明"
        role_text = f"{role_text}\n角色={role.role}；能力=[{caps}]。"
    return "\n\n".join([role_text, COMMON_RULES, ACTION_SCHEMA_HINT])


def build_messages(context: AgentContext, pack: ScenarioPack | None = None) -> list[dict[str, str]]:
    active = pack or DEFAULT_PACK
    payload = serialize_context(context)
    user_content = (
        "根据以下 AgentContext 选择下一步唯一动作，输出 JSON。\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )
    return [
        {"role": "system", "content": build_system_prompt(context.agent_id, active)},
        {"role": "user", "content": user_content},
    ]

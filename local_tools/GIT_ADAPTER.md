# C/D Git 接口与授权适配

2026-11-21，第 4 阶段，`dev-c`。本阶段先完成本地修复，用户随后已授权检查后上传。
本文记录提交前的验证与接入约定；实际发布状态以 Git 提交及远端分支为准。
正式入口是 C 提供的 `GitToolsAdapter`，通过原 `ExternalTools.list_tools/execute` 接入。
只增加 C 实现、测试和文档；`contracts.py` 及现有公共 Protocol 均未修改。

## 修复的问题与接入范围

检查的 D 实现为 `dev-d` 提交 `7cb850342e82c2f24cb467bdef125d2d16089094`：

| 原问题 | C 侧修复 |
| --- | --- |
| D 使用独立 `git add/commit/rev-parse`，C 只允许任务化快照命令 | 适配器接管 Git 工具，调用 C 冻结入口；不开放 `add -A` 或任意 CLI |
| 读取 artifact 只是权限检查，提交的可能是同名文件新内容或未选文件 | 只提交自有不可变 artifact 的字节，逐项核对路径、长度、SHA-256 和清单摘要 |
| 任务编号与 C 路径规则不一致 | 所有 task_id 统一映射为 `task-` 加完整 UTF-8 SHA-256；不能由模型指定 task_key |
| D 推送缺少分支、文件清单和用户答复绑定 | 固定 ToolRequest、目标策略与 HumanRequest；认证后的 HumanReply 才能授予一次执行权限 |
| D 将不确定返回当作失败，零退出码直接视为确认 | 保留 unknown，新增只读 git_status；推送成功必须包含精确远端确认 |

适配器替换 D 公布的 `git_commit/git_push/git_status`，其余工具继续委托给 D。
本阶段没有修改 D 的搜索、下载或评测逻辑，也没有自动安装到正式 A 工作流。
D 的旧 Git 调用直接连接 C 时仍会被拒绝；请将适配器放入原 external_tools 槽位。

## 组装与两个可信授权入口

```python
from local_tools import DockerGitRunner, GitRemote, create_services

# repository_url 和 credential_provider 来自可信部署配置，不来自模型参数。
remote = GitRemote(repository_url, credential_provider=credential_provider)
c = create_services("runs/c", agent_ids, git_runner=DockerGitRunner(remote=remote))
external = c.external_tools(d_external_tools)
# 将 external 注入 A 原有的 external_tools 参数。
# B 使用 external.list_tools() 返回的 schema，不再硬编码 D 旧参数表。
```

不传 `delegate` 时只提供 Git 工具。未配置 Git 后端时不公布任何 Git 工具；仅配置离线
后端时只公布 git_commit；配置可信 GitRemote 后才公布 git_push/git_status。

A 创建 Git 推送 ToolRequest 时，应认证 Agent、任务、子任务和会话关系，保存原请求，
再调用以下可信辅助入口。这些方法不是模型工具，不应暴露给 B 或未经认证的 HTTP 请求：

```python
question = external.prepare_approval(
    request, conversation_id=active_conversation_id, recipient_id=authenticated_user_id,
)
# 向用户原样展示 question.prompt，并保存/返回这个 HumanRequest 和 request_id。
# 不要另外生成 request_id，也不要只展示“是否允许 git_push”。

# 收到 UI 答复后，A 先认证实际登录者、原会话、任务与待处理问题：
external.record_reply(authenticated_reply)
if authenticated_reply.kind == "approve":
    result = external.execute(saved_request, c.local_tools.workspace_for(saved_request.agent_id))
# reject/cancel 不调度推送，保留本地成果并记录拒绝。
```

审批内容包含实际仓库 URL、完整 ref、40 位提交编号、逐文件路径/长度/SHA-256、清单摘要，
以及任务/Agent/action 和远端策略摘要。请求的 subtask_id 也随完整 ToolRequest 固定保存。
允许 approve/reject/cancel；用户、会话、request_id 或任务不匹配会拒绝。
同一问题不能改写答复，拒绝后需要新 action 和新问题。重复相同答复不会恢复已消耗权限。
凭据轮换不改变批准内容；仓库、ref、网络或 CA 策略变化必须重新创建候选并批准。

原 `WorkspaceAccess.run_command` 没有授权字段，仍是可信组件的底层执行通道。
适配器检查不能保护绕过它直接调用底层通道的程序。因此 A 必须路由所有模型 Git 调用
到适配器，并限制原始 workspace、数据库、prepare_approval/record_reply 的访问权。
A 负责真实用户认证；适配器核对记录，不能自行认证浏览器登录者或自动撤销已开始的推送。

## 参数与结果

所有工具参数都是字符串，符合现有 ToolSpec 及 Demo 参数校验。未列出的字段会拒绝，
例如 `approved=true` 不能代替可信入口记录的用户答复。

| 工具 | 参数 | 成功结果 data |
| --- | --- | --- |
| git_commit | 必填 artifact_id、message；可选 path、additional_artifacts | version=1、完整 commit_id/tree_id、manifest_sha256、files、task_key、push_arguments |
| git_push | 完整复制上次提交返回的 push_arguments：target、ref、commit_id、manifest_sha256、files | version=1、remote_url、ref、commit_id、manifest_sha256、files、verified=true、confirmed=true |
| git_status | commit_id；使用新的 action_id 获取当前观察 | 与推送成功结果相同，表示此次只读观察已确认 |

`path` 是任务 Git 树内的相对目的路径，缺省为原产物文件名，不是可变工作文件路径。
`additional_artifacts` 是 JSON 数组字符串，每项为 `{"artifact_id":"...","path":"..."}`，
path 可省略。主产物加附加产物总计 1–120 个文件，合计最多 8 MiB，单文件仍受 C 限额约束。
路径不得重复、越界、包含 `.git`，不得更改原产物扩展名；文件内容仍须满足 C 的 UTF-8 规则。
跨 Agent 产物必须先受控共享；同一 Agent 可明确选择历史版本，不自动包含其他文件。

`files` 推送参数是规范 JSON **字符串**，请直接复制 push_arguments，不重新格式化。
结果中的 files 则是 JSON 数组。提交结果的 push_arguments 在离线配置下为 null。
工具结果的 task_id/action_id 保留原请求值。提交成功只说明本地 Git 对象已验证。

实际仓库仍使用 Agent/任务独占 Docker 卷。提交是独立根快照，每个任务分支只发布一次
固定候选；不强制覆盖已有分支、不合并项目源码。批准前可创建多个候选，选定完整 OID 后
修改工作文件不会改变发布内容。与直接底层调用不同，适配器不需要创建可变中转目录。

## 状态、重启与核查

| 情况 | ToolResult.status 与下一步 |
| --- | --- |
| 缺少批准、越权、目标或请求变化 | denied；不发起推送 |
| 参数错误或可确认的失败/冲突 | failed；保留产物，处理原因后再明确发起操作 |
| 超时、响应丢失、持久化故障、成功响应缺少正确确认 | unknown；推送使用新 action_id 调用 git_status，不能直接推断失败 |
| 精确远端 ref 确认指向所选提交 | succeeded；保存确认记录 |

操作请求、结果、候选和批准持久化到 SQLite schema 6；从版本 1–5 事务性升级，保留原数据。
批准消耗与写入操作意图在同一事务；同 Agent/任务跨进程加锁，避免同时消耗一次批准。
相同 task_id/action_id、相同请求返回历史结果，不重新执行；改写请求则拒绝。
因此先前 succeeded/unknown 的缓存不是当前远端状态，当前观察必须用新 action_id 的 git_status。
进程在登记意图后中断，重复该 action 返回 unknown。核查成功另有 ToolRecord，不篡改历史记录。

底层发布状态机对 pending 只查询远端，不再次写入；未见提交也不把未完成意图自动清除。
只有已证明尚未发起写入的失败，才可由用户对同一固定候选发出新批准；已确认发布后发生
远端漂移也不会自动恢复分支。失败诊断与凭据隔离继续由受限 Git 后端处理。

离线提交 unknown 与推送 unknown 不同：可在新 action 下使用相同 artifact、目的路径和
message 再次 git_commit，从原冻结字节恢复；若必须换内容而旧候选仍 pending，需可信维护者
先用底层 rev-parse 核查。适配器未取得有效候选 JSON 前不会允许批准或推送它。

## 验证与正式接入限制

```sh
# 本地单元/授权测试
python3 -B -m unittest discover -s tests -p test_git_adapter.py -v

# 真实 Git、内部 HTTPS、Demo A 授权接入。须先准备 README 中的镜像。
NLP_C_GIT_TESTS=1 python3 -B -m unittest discover -s tests -p test_git_adapter_integration.py -v

# 加载本地 Git 对象中上述固定 dev-d 提交，验证实际 D 的委托与 Git 替换。
# 若未获取该提交，先由开发者只读获取 dev-d；测试不会自行 fetch、切分支或 push。
NLP_C_GIT_TESTS=1 NLP_C_D_BRANCH_TESTS=1 python3 -B -m unittest discover -s tests -p test_git_adapter_integration.py -v
```

集成测试真实发布到临时 Docker 内部 HTTPS 仓库，验证选定旧产物、授权前零写入、重复操作、
实际响应丢失后重启只读确认，以及 Demo A 的批准/拒绝、终态证据登记和记忆流程。
测试中的 A/B 仍是演示实现；真实 D 的搜索/下载依赖注入固定来源，未调用公网模型 API。
正式 A 仍须接入上述两个可信钩子和审批界面，B 须按动态 schema 发起请求。
没有验证正式 UI、模型决策、Windows 原生环境或 GitHub 上的运行时发布；不据此宣称全项目已接入。

> 2026-11-20整合说明：本文保留分支交付时的记录，当前正式入口与支持范围以根目录RUNNING.md为准。
> Integration note: this branch handoff document is historical; see RUNNING.md for the current production entry and supported capabilities.

# C 模块联调与交接

适用基线：仓库原 `dev-c` 的接口骨架（`72c5cd5`）。本文件描述 C 的真实能力及仍需
A/B/D 完成的接入，不能把测试中的模拟模型、固定来源或模拟 Git 当成正式实现。

## A：统一组装与生命周期

```python
from local_tools import DockerRunner, create_services
from workflow.engine import create_workflow

# agents、external_tools 由 B、D 提供真实实现。
c = create_services(
    root="runs/c",
    agent_ids=(spec.agent_id for spec in agents.list_agents()),
    runner=DockerRunner(image="python:3.12-slim"),
)
workflow = create_workflow(
    agents=agents,
    local_tools=c.local_tools,
    memory=c.memory,
    external_tools=external_tools,
)
```

这是接入示例，不是可直接执行的完整应用：当前仓库的 `create_workflow()` 仍抛出
`NotImplementedError`，正式 A/B/D 实现尚不在这份工作副本中。

按原协议，在决策前调用 `memory.recall()`，任务结束时向 `memory.learn()` 传入
每个 Agent 的过滤后 `AgentOutcome`。C 不另外调度 Agent，也不代替 A 决定用户授权。

终态记录固定后，在 UI 下载和评测之前增加一次登记：

```python
run = workflow.get_run(task_id)
c.finalize(run)
# 之后 D 或 UI 才可调用 c.local_tools.read_evidence(task_id, artifact_id)。
```

`finalize()` 只登记交付，不重复调用学习。它需要可信 A 生成的 `TaskRun`，不是模型 JSON。
`completed`、`partial`、`failed`、`cancelled` 均可保留有真实工具证据支持的交付文件；
`running`、`waiting_for_user` 不能提前登记。无产物的终态可登记空清单。
终态再次刷新可以重复登记相同清单；不能静默替换已交付的文件集合。

当前 Demo 的 `publish(task_id, artifacts)` 是模拟类专用入口，不能照搬为正式交付登记。
两参数形式缺少核验任务执行证据的信息，因此 C 不为它增加绕过检查的兼容别名。

## A 的记忆界面

```python
# A 先认证查看者，再提供该 Agent 曾取回的具体经验编号。
entries = c.memory.read_entries(agent_id, memory_ids)
```

这是 C 的可信应用辅助入口，不属于 Agent 工具，也不改 `MemoryService` 协议。
未知或其他 Agent 的编号会被拒绝，不提供跨 Agent 的全量 `entries` 字典。
A 在调用 recall 时应保留编号的所属 Agent，供展示使用。`TaskRun.recalled_memory_ids`
是扁平列表，不能直接作为每一个 Agent 的编号集合；A 原流程内部已经按 Agent 记录 recalls。
读取详情不会触发新的检索，不会增加“经验被证明有效”的计数。

## B：工作路径与工具选择

工作空间按 Agent 隔离，同一 Agent 的任务之间不会自动清空文件。
请根据任务上下文使用 `tasks/<task_id>/input.txt`、`tasks/<task_id>/clean.py` 等相对路径；
`run_script.output` 同样指定任务路径。重复任务必须使用新路径或明确选择 `update_file`。
不能要求 C 把重复的 `create_file` 静默解释成覆盖已有文件。

交接后的 `ArtifactRef.name` 可能带 `handoffs/` 前缀；应使用返回的 `artifact_id` 或完整
相对名称，不要假定它永远只是文件名。最终 `Finish.artifacts` 需要保留 C 返回的真实引用。

工具以 `list_tools()` 为准；新增 `list_files.limit` 为整数、脚本 `files` 为路径数组，
其余字段仍为字符串，C 会再次校验。基础文件工具 9 个；配置 DockerRunner 加 2 个，
配置 DockerAppRunner 再加 4 个（全部启用共 15 个）。
`unknown` 必须先核查结果，不能直接重试；新的一次实际观察/执行应使用新的 `action_id`。
`test_script` 的默认清洗测试是一种明确任务约定；通用脚本应提供适当的 `test_file`。

同群连续任务的 C 接入顺序：A 传递历史任务/文件位置并保留服务根目录和 Agent ID；
B 使用 `list_files({"prefix":"tasks"})` 逐层发现历史文件，用 `read_file` 或
`read_artifact` 读取实际内容。Task2 要交付旧版本时，用 `reuse_artifact` 生成本任务的新副本，
将新引用和成功工具记录交回 A；跨 Agent 仍先由所有者 share，不能直接读取别人产物。
列表分页的 `next_after`、元数据含义与完整示例语义见 README 的连续任务小节。

任务脚本默认仅携带其 `tasks/<key>` 内文件和明确的输入/测试/已有输出；共享或历史辅助
模块须列入 `files`（精确清单会替换自动目录打包），或先复制到任务目录。相对路径仍完整
保留。旧式根目录脚本不改变默认打包语义；A/B 应优先采用任务路径避免历史耗尽快照预算。
HTML 的读写、共享、复用及交付已在 C 开放，MIME 为 `text/html`；B 的提示词和 A 的
下载/隔离预览仍由对应成员接入。

## A/B：持续应用与业务数据

A 在可信组装处显式传入 `app_runner=DockerAppRunner()`；不改公共 Protocol。B 生成的
应用监听 PORT、把事务数据写入 DATA_DIR，并保留取消事件。应用启动、状态、停止和数据
导出通过新增 ToolSpec 调用，详细参数及示例见 [APPLICATIONS.md](APPLICATIONS.md)。
停止/重建容器保留私有数据；Task2 可显式停止后导出 JSON/CSV/SQLite 快照，或以同一 app_id
更新应用代码来复用原数据库。跨 Agent 仍通过导出产物的 share_artifact 交接。

URL 位于 start_app/app_status 的 ToolResult.data，A 负责在 UI 显示最新本机链接；不要
把 URL 当 ArtifactRef，也不要把旧启动结果中的端口永久缓存。只有导出的数据文件按原
finalize/read_evidence 流程交付。HTTP 入口是本机单用户演示，不包含通用用户登录；
多用户/公网发布另行设计。D 应实际验证业务功能和记录，不能只看进程或网页返回 200。

## D：文件、执行与评测

- 下载内容通过 `workspace.write_file(relative_path, bytes)` 保存，路径同样建议包含 task_id。
- 将返回的 `ArtifactRef` 放入对应成功的 `ToolResult.artifacts`。A 保存原请求和结果，
  后续 C 从可信 `TaskRun` 检查外部产物的任务归属。
- Python 命令可经 `workspace.run_command(("python", "script.py", ...), timeout)` 在容器执行。
  该接口返回日志和退出码，不隐式回写临时文件；需要产物时使用 C 的 `run_script` 或
  `write_file` 明确交付。没有 Docker 时抛出兼容 A 异常处理的 `OSError` 子类。
- 评测读取 `run.artifacts` 中的实际引用。判定规则中的文件名如包含任务前缀，应按完整
  返回路径设置，不能固定假设所有报告都叫根目录下的 `comparison.md`。
- C 不评判模型输出是否满足课程目标，D 仍负责独立的内容标准与完成率。

## 真实 Git：C/D 适配已实现，A 需接入批准钩子

新增 `GitToolsAdapter` 使用原 `ExternalTools.list_tools/execute`，不改任何公共 Protocol。
组装时使用 `external = c.external_tools(d_external_tools)` 替换原 external_tools 实例。
适配器覆盖 D 的旧 Git 工具，搜索/下载等继续委托；C 的普通 LocalTools 工具表不变。
配置 DockerGitRunner 后提供离线提交，再配置可信 GitRemote 才提供推送与只读状态工具。

对比的实际 D 分支为 `7cb850342e82c2f24cb467bdef125d2d16089094`：旧 add/commit/rev-parse
序列与 C 的受限任务通道不匹配，且不能保证提交的是选中 artifact 的字节。C 适配器已统一
任务映射、不可变文件选择、提交 JSON、完整目标和 unknown 状态；原 D 文件没有修改。

| 接入方 | 必须完成的接线 |
| --- | --- |
| A | 认证 Agent/任务/用户/会话；调用 prepare_approval 返回确切 HumanRequest 展示；认证答复后调用 record_reply；批准后执行保存的原请求 |
| B | 按动态 ToolSpec 发起请求；git_commit 使用 artifact_id/message，可选 path/additional_artifacts；git_push 完整复制返回的 push_arguments |
| C 适配器 | 冻结真实产物，持久候选与批准，精确参数/目标校验，消耗批准与记录意图同事务，串行执行与去重 |
| D/部署 | 委托其他外部能力；配置可信仓库/凭据，保留真实状态和独立评测；不得绕开适配器执行模型 Git 请求 |

unknown 推送只能先用新 action_id 的 git_status 核查，不直接当失败或盲目重推。
A/B 若未接入新 schema 或授权钩子，适配器会拒绝推送，不会静默恢复旧流程。
完整参数、示例、拒绝/取消、重启、缓存结果与实时核查区别见 [Git 接口与授权适配](GIT_ADAPTER.md)。
底层命令格式与发布状态机见 [Git 受限执行通道设计](GIT_DESIGN.md)。

底层 run_command 仍不含 action_id 或批准上下文；它是可信组件能力。适配器不能认证真实
登录用户，也不能保护绕过它直接调用底层通道的组件。A 必须限制这些能力并维护待批准问题。
正式 A/UI 尚未自动接入，本阶段只改 dev-c 的 C 文件和测试；用户已授权检查后上传源码。

## 联调证据与复现

```sh
# 不需要 Docker 的检查（Docker 用例会明确标记 skipped）
python3 -B -m unittest discover -s tests -p 'test_*.py' -v

# Docker/Python 镜像就绪，并按 README 构建 Git 镜像后，实际执行全部检查
NLP_C_DOCKER_TESTS=1 NLP_C_GIT_TESTS=1 NLP_C_APP_TESTS=1 python3 -B -m unittest discover -s tests -p 'test_*.py' -v

# 原项目演示的回归检查
python3 -B -m demo.checks
```

`tests/test_c_integration.py` 使用实际 C 文件服务、Docker、持久化记忆和原 DemoWorkflow，
验证群聊任务、私聊澄清、来源回退、交接、连续任务、批准/拒绝、外部失败、记忆故障与评测。
测试 B 适配器为原 DemoAgents 加上任务路径，D 的网络/Git 使用明确标记的测试替身；
这些替身只在测试文件里，不修改其他成员的代码，也不表示真实模型或远端 Git 已验证。
`tests/test_git_integration.py` 单独使用实际 Git/Docker 验证离线后端，不访问 GitHub。
`tests/test_git_remote.py` 使用临时内部 HTTPS bare 仓库验证真实认证推送和远端核查，
包括原 DemoWorkflow 的批准/拒绝路径。旧 ApprovedGitAdapter 仍只用于该后端测试。
新增 test_git_adapter.py/test_git_adapter_integration.py 使用实际 C 适配器验证上述职责，
包含 Demo A 两个可信钩子的接线、批准/拒绝、证据登记及重启后只读确认。
设置 NLP_C_D_BRANCH_TESTS=1 时从本地 Git 对象加载固定 dev-d，验证真实 D 委托和 Git 替换，
不 fetch、不切分支、不上传。未获取该对象会报错；正常代码及普通测试不依赖其他分支。

正式交付还需要 A 接入 finalize/记忆展示和具体审批目标，B 使用任务路径并接入真实模型，
D/部署组装 Git 适配器并完善搜索/下载/评测，以及使用课程正式测试集和授权 GitHub 仓库验收。
这些不由 C 擅自代改。本轮未选择运行时产物的真实 GitHub 目标；项目源码上传另按用户授权执行。

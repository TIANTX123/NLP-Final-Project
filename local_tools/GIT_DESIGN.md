# C/D Git 受限执行通道设计

状态：离线与受限 HTTPS 远端后端均已实现；测试使用内部 Docker 网络的真实 Git 服务。
当前可选 `DockerGitRunner` 提供 commit 与 rev-parse；注入 GitRemote 后才提供
push / ls-remote 与可信凭据入口。使用方式以 [README](README.md#受限-https-推送与核查) 为准。
2026-11-21 第 4 阶段新增 [C/D Git 适配器](GIT_ADAPTER.md)，实现工具参数、返回、任务映射
和持久审批绑定。本阶段已完成本地 dev-c 修复，用户已授权检查后上传。正式 A 的认证与审批界面接入、
正式部署与 GitHub 验收仍待完成。下文命令协议描述底层可信执行通道。

## 目标与分工

补齐“Agent 生成文件 → 创建真实 Git 提交 → 用户批准 → 推送并核查”的执行基础。
保留现有 `WorkspaceAccess.run_command(argv, timeout_seconds) -> CommandResult`，
不修改 `contracts.py`、`workspace.py` 中的公共协议。C 适配器可装入原 ExternalTools 槽位，
替换 D 的旧 Git 工具定义与处理，其余 D 工具照常委托；不修改 D 的实现文件。

| 成员 | 负责内容 |
| --- | --- |
| A | 保存并展示待批准的实际目标、分支、固定提交及文件清单；将批准绑定到原请求；仅在批准后调度 D |
| B | 选择任务产物并发起工具请求；根据真实结果继续任务 |
| C | 私有 Git 状态、文件快照、命令校验、隔离执行、持久化恢复；提供 GitToolsAdapter 对齐工具与授权记录 |
| D | 其余外部工具；与 A 组装适配器，使用实际结果与远端核查证据；可信部署提供目标及凭据 |

**接口的信任边界**：`run_command()` 不接收 `action_id`、批准记录或完整的 `ToolRequest`。
因此 C 无法独立证明用户批准了某次推送，也无法仅凭路径证明其属于当前 task_id。
A/D 必须执行上述绑定和校验。C 负责 Agent 隔离、任务存储隔离及配置范围校验，不能把它们
描述成完整的任务授权系统。新增适配器在完整 ToolRequest 层检查授权记录，提供两个可信
辅助入口而不改公共 Protocol；A 必须认证用户并接入钩子，原始 run_command 不应暴露给模型。

## 第一版支持的发布方式

第一版针对**任务产物发布**：每个 Agent 的每个任务使用独立私有仓库，发布到可信配置
指定的独立任务分支。仓库地址不能从当前项目 Git remote 自动继承。

- 每次候选提交只包含显式选择的文件，使用无父提交的根提交，避免携带其他任务或被拒绝
  草稿的历史。Git 支持无父提交的根提交，见 [git-commit-tree 官方说明](https://git-scm.com/docs/git-commit-tree)。
- 首次推送请求前可以生成新的候选版本；批准绑定完整对象编号，之后修改文件或 HEAD 不改变
  已批准的内容。相同文件清单、内容、提交信息和身份配置可复用已登记的候选提交。
- 每个任务分支只发布一次固定快照。已确认同一提交则返回已有成功证据；目标存在其他
  提交则拒绝覆盖。没有强制推送、删除分支或自动改投其他分支。
- 这不包含修改既有仓库、继承主分支、合并或拉取源码的能力。任务分支与源码主分支可能
  没有共同历史，不能作为普通功能 PR 使用。如正式验收要求这些操作，需要补充设计。

这里的 Git 是应用运行时发布任务产物的能力，与把当前 C 模块代码上传到本项目 `dev-c`
是两件事；实现此能力不意味着获得了上传项目源码的许可。

## 持久化、文件与容器

逻辑身份为 `(部署实例, agent_id, task_key)`。私有仓库使用对应的 Docker 专用卷；
`runs/c` 下的 SQLite 保存卷标识、候选提交、清单、目标配置指纹和执行记录。
卷名使用内部生成的标识，不直接拼接用户参数；进程重启不丢失 Git 对象。
删除 `runs/c` 或 Docker 卷属于独立维护操作，不能伪装成新仓库继续旧记录。

底层按路径提交时，文件来自 Agent 工作空间的 `tasks/<task_key>/`。`task_key` 只允许长度
1–128 的字母、数字、下划线和短横线，首字符为字母或数字。新增适配器对所有 task_id 统一
使用 `task-` 加完整 UTF-8 SHA-256，避免条件式哈希产生别名；模型不能指定 task_key。
适配器直接读取所选自有 artifact 的不可变字节，不依赖可变工作路径或中转目录。

C 在一次候选提交中冻结显式路径对应的字节，保存逐文件 SHA-256、长度和总清单摘要。
不承诺可变工作空间中的多个文件天然同时更新；批准展示以冻结后的清单为准。D 若承诺
发布某个 `ArtifactRef`，须使用 `read_artifact()` 取得不可变内容并核对提交清单摘要，
不能假定同名当前文件仍是原产物。出现不一致时不发起批准。

文件规则沿用现有 C 的规范相对路径、UTF-8、`.md/.txt/.html/.py/.json/.csv`、大小/数量上限及链接拒绝。
应用数据库须先显式导出为 JSON/CSV；不提交私有 Docker 数据卷或原始 SQLite 二进制文件。
拒绝目录扫描式的 `.`、通配符、路径穿越和 `.git` 内容。提交不包含未选中文件。

Git 使用单独构建并固定镜像 ID 的容器，容器仅运行可信 Git 驱动程序，不执行 Agent
脚本。仅挂载其私有 Git 卷；不挂载宿主机源码、HOME 或 Python 工作空间。文件通过受控
输入传入。创建候选提交时断网；只有推送与远端核查使用联网容器。
继续采用非 root、限制 CPU/内存/进程数、只读根文件系统、超时和容器回收。
普通 Python 沙箱保持断网，无法读取 Git 卷或凭据。

## D 调用约定草案

以下是 C 的**受限命令协议**，不是直接转发任意 Git CLI。
四项均已实现，后两项要求额外的可信远端配置。未配置时拒绝联网。
`-C` 是逻辑任务目录选择器，不是宿主机路径。未列出的选项组合一律拒绝。

```python
# paths 相对 tasks/<task_key>/；至少一个，显式列出。
("git", "-C", "tasks/<task_key>", "commit", "-m", "<message>",
 "--", "clean.py", "cleaned.txt")

# 查询当前候选完整提交编号；没有候选时失败。
# 离线阶段允许从冻结输入幂等恢复 pending，再核查完整提交。
("git", "-C", "tasks/<task_key>", "rev-parse", "--verify", "HEAD")

# oid 必须是该 Agent/任务已登记的完整候选编号；ref 必须与配置精确相符。
("git", "-C", "tasks/<task_key>", "push", "--porcelain", "origin",
 "<full_oid>:refs/heads/<configured_prefix>/<agent_key>/<task_key>")

("git", "-C", "tasks/<task_key>", "ls-remote", "--exit-code", "origin",
 "refs/heads/<configured_prefix>/<agent_key>/<task_key>")
```

`origin` 只映射可信配置里的唯一 HTTPS 仓库地址；不接受模型提供的 URL。
分支前缀由可信配置生成，agent_key 固定为 agent_id 的完整 SHA-256，任务编号沿用严格
字符范围，完整 ref 由 C 精确匹配；不接收任意模型分支表达式。
推送使用明确的 `<完整提交>:<完整分支>`，不使用会变化的 HEAD，也不接受短对象编号。
Git 的 refspec 可将指定对象推送到指定引用，见 [git-push 官方说明](https://git-scm.com/docs/git-push)。

候选提交由 C 在独占任务锁内完成文件冻结和对象创建，不暴露独立 `add` 或可变共享暂存区。
内部可使用临时索引、`hash-object`、`write-tree`、`commit-tree`，但这些操作不作为模型命令
开放。不通过 shell 拼接参数，不接受额外的 `-c`、hooks、filter、模板或自定义远端程序。

返回值约定也需要 D 显式适配：

| 操作 | 成功时 `stdout` |
| --- | --- |
| `commit` | 单个 JSON 对象：`version=1`、`commit_id`、`tree_id`、`manifest_sha256`、`files`；每个文件含 `path/sha256/size` |
| `rev-parse` | 完整提交编号和换行 |
| `push` | 单个 JSON 对象：`version=1`、`remote_url`、`ref`、`expected_oid`、`observed_oid`、`verified=true` |
| `ls-remote` | 经过校验的完整对象编号、制表符、精确 ref 和换行；确认不存在时为空，退出码为 2 |

JSON 成功结果仍装在原 `CommandResult` 内，不增加公共接口字段；不能把整个 JSON 当成
`commit_id`。`stderr` 提供有界且脱敏的诊断，所有结构化结果也限制长度。
本方案的 push 成功条件包含远端精确 ref 的确认，不把一段客户端成功日志作为全部证据。
`ls-remote --exit-code` 的无匹配退出码由 [Git 官方文档](https://git-scm.com/docs/git-ls-remote)
定义；联网失败不能解释成“分支不存在”。

## 审批、凭据与结果不确定

建议完整顺序：

1. D 读取并确定产物，调用 C 创建真实候选提交，核对实际文件清单。
2. D 将规范化远端 URL、完整 ref、完整提交编号、清单和摘要写入工具结果；B 发起对应
   `git_push` 请求，A 在批准界面展示并冻结这些具体值。
3. A 仅在该 action 的批准生效后调用 D。D 比较冻结值与当前可信配置；任一目标值改变
   都不能沿用旧批准。C 再校验候选归属、固定目标和策略。
4. C 在网络动作前持久化意图，执行非强制推送，再查询远端精确 ref。D 将实际确认写入
   `ToolResult`。用户拒绝时不调用 push，已生成的本地任务产物仍可交付。

可信部署/D 通过专用凭据提供器注入最小范围凭据，仅在联网 Git 容器的临时存储中使用。
凭据不进入模型参数、URL、命令行、持久化卷、记忆、SQLite 或日志；不读取宿主机 Git
配置和凭据助手。清除继承的 Git 环境、关闭交互输入、禁止重定向并禁用 hooks。
相关开关见 [git-config 官方说明](https://git-scm.com/docs/git-config)。
配置仓库白名单和禁止重定向属于应用限制，**不等同于网络层只允许访问一个域名**；
如果部署需要后者，还须提供独立出口策略。

| 情况 | C 的表示 / D 的处理 |
| --- | --- |
| 路径、命令、目标越界 | C 抛出 `AccessDenied`；D 返回 `denied` |
| 可确认的执行前故障 | C 返回非零退出码或 `OSError`；D 返回 `failed`，保留产物 |
| 已发起推送且远端确认精确提交 | C 返回成功 JSON；D 返回 `succeeded` |
| 已发起推送但无法确认、或恢复时发现未完成意图 | C 返回 `exit_code=None`，`timed_out` 如实记录；D 返回 `unknown`，先核查 |
| 已有目标为不同提交 | 不覆盖；D 报冲突，不能偷偷强制推送或换分支 |

超时或进程中断后，“远端当前未见提交”不一定能证明此前没有推送成功。
查到精确提交可以确认当前目标已满足；查不到或查询失败时保留不确定记录，不自动再次
执行网络写入。D 不得把 `exit_code=None` 简化成普通失败并直接重试。

意图、候选和发布状态都持久化，每个任务的写入串行化。待核查期间禁止新的发布写入，
允许只读核查。崩溃后先验证仓库对象、登记状态与卷一致；缺失或损坏时明确报错。
仅记录内容摘要、提交信息、目标和必要状态，不保存原始认证输出。

## 计划修改范围与验收

已完成**离线真实提交及隔离测试**和经用户确认的受限 HTTPS 推送阶段。
实施文件范围如下：

| 文件 | 内容 |
| --- | --- |
| `local_tools/git_service.py` | 配置、解析、任务隔离、候选清单与状态登记 |
| `local_tools/git_remote.py`、`local_tools/git_publication.py` | 可信远端策略、凭据类型、发布意图和只读恢复 |
| `local_tools/git_runner.py`、`local_tools/_git_bootstrap.py`、`local_tools/Dockerfile.git` | 独立 Git 容器及可信驱动；实际 Git 对象操作 |
| `local_tools/_git_network.py`、`local_tools/_git_askpass.py` | 干净临时传输仓库、HTTPS 核查与推送、镜像只读凭据程序 |
| `local_tools/sandbox.py`、`local_tools/local_service.py`、`local_tools/services.py`、`local_tools/storage.py`、`local_tools/__init__.py` | 可选依赖注入、Git 路由和存储迁移；默认不启用远端推送 |
| `tests/test_git_*.py` | 参数与隔离、真实 Git 对象、恢复、远端结果测试 |
| C 的 README / INTEGRATION / 本文 | 更新为实测能力、命令示例及 D 接入要求 |

不修改 A/B/D 实现或公共 Protocol。第 4 阶段工具参数与结果适配已在 C 的 GitToolsAdapter
实现；A 仍须接入可信授权钩子。原 Demo 命令及模拟目标名不会自动获得真实 Git 语义。

离线阶段已验证：

- 真实提交可由 Git 读取，树与选中文件字节一致；不包含其他任务、Agent 或未选中文件。
- 文件修改不改变已有候选；相同请求可复用；重启仍能查询候选；并发操作不串文件。
- 路径穿越、链接、超量文件、任意 Git 参数及未经配置的网络操作被拒绝。
- 故障和中断不假报成功，旧数据库可迁移，现有 Python/文件/记忆检查继续通过。

网络阶段使用测试专用 HTTPS bare remote，位于不开放宿主机端口的内部 Docker 网络。
测试与生产均只接受 HTTPS，未新增 `file://` 后门。已检查固定提交、已有/竞争分支、
重复核查、真实网络超时与丢失应答、目标漂移、凭据/TLS/重定向限制和数据库升级。
原 DemoWorkflow 加测试 B/D 适配器验证批准后仍只推送原提交、拒绝和重复答复不触发
额外写入、配置变化拒绝沿用批准、本地文件继续可交付。适配器不替代正式 A/B/D 实现。
GitHub 验收仍须先明确授权的测试仓库、分支范围和凭据来源；本轮未选择或访问真实目标。

发布状态补充：SQLite 版本 4 增加 git_publications。首次请求固定候选、URL、ref、网络
及 CA 摘要；凭据值从不入库。pending 仅核查，confirmed 也重新确认远端当前状态；
只有可信 worker 明确证明没有发起写入时才标为 not_attempted，允许明确重试固定候选。
即使超时前实际写入还没发生，进程丢失也可能只能保守保留 pending，不能自动清除重试。
已有发布记录后禁止替换候选；新版本发布使用新任务。

真实运行环境为 macOS / Python 3.14、Linux Docker 容器。Python 3.10 语法检查不等于
已经在所有 Python 3.10 平台完整运行测试。完整复现命令见 README。

历史记录（首次受限 HTTPS 阶段）：同时开启 `NLP_C_DOCKER_TESTS=1` 和 `NLP_C_GIT_TESTS=1` 后，129 项测试全部
通过、无跳过；其中本轮新增 19 项远端策略与接入检查。原项目 `python3 -B -m demo.checks`
通过，公共协议和 A/B/D 实现无改动；该次测试未连接 GitHub，之后源码已按授权分阶段上传。

第 4 阶段最新完整回归：198 项，193 项通过、5 项 Windows 原生跳过、无失败，92.617 秒。
包含 13 项适配器单元测试和 3 项真实 Git/HTTPS 接入测试；设置 NLP_C_D_BRANCH_TESTS=1
加载实际 dev-d 固定提交，验证委托与旧 Git 调用替换。正式 UI、模型与 GitHub 仍未验收。

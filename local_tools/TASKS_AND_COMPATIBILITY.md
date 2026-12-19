> 2026-11-20整合说明：本文保留分支交付时的记录，当前正式入口与支持范围以根目录RUNNING.md为准。
> Integration note: this branch handoff document is historical; see RUNNING.md for the current production entry and supported capabilities.

# 项目任务总表与接口、界面兼容性核对

## 2026-11-21 增补：第 4 阶段 C/D Git 接口与授权对齐

基于已推送的 `54bea86`，先在本地 dev-c 完成本阶段，用户随后已授权检查后上传。
本节记录提交前验证，实际发布状态以 Git 提交及远端分支为准。
本阶段变更 18 个文件（5 个新增），累计清单 50 项。所有变更在 local_tools/ 与 tests/；
LocalTools/WorkspaceAccess/MemoryService 的 9 个公共方法、ExternalTools 的 2 个公共
方法及 contracts 字段保持不变。没有修改 A/B/D 实现、主入口或 UI。

| 要求/问题 | 本地实现与验证 | 仍需团队接入 |
| --- | --- | --- |
| 统一提交命令、任务目录、文件清单 | GitToolsAdapter 替换旧 Git 工具；所有 task_id 使用固定哈希；只冻结选中 artifact 字节；严格校验候选 JSON | A 把 c.external_tools(d) 放入原外部工具槽，B 读取动态 schema |
| 用户批准绑定实际发布内容 | SQLite 持久请求/问题/答复；绑定 URL/ref/OID/清单/摘要及身份；消耗批准与登记意图同事务 | A 认证真人与会话，原样展示 prepare_approval 返回的问题，调用 record_reply |
| 推送不明不得假报失败或重推 | unknown 保留；git_status 只读核查；重复 action 返回历史结果；新 action 查当前状态 | A/B/D 按状态继续任务，不能绕过适配器调用原始通道 |
| 原 D 与 C 不兼容 | 对实际 dev-d `7cb8503` 的旧调用复现拒绝；装入实际适配器后真实 HTTPS 发布通过，搜索/下载委托保留 | 正式合并/部署时接线；未改 D 的源码和其他能力 |
| 交付、记忆与批准流程兼容 | Demo A 钩子接入后批准完成、拒绝保留部分成果，finalize 和证据读取通过，无记忆错误 | 正式 A/UI、模型和课程验收仍需完成 |

本阶段新增 16 项测试（13 项单元/授权、3 项真实 Git/HTTPS 联调）。开启全部 Docker/Git/
应用及实际 D 对照开关：**198 项，193 项通过，5 项 Windows 原生跳过，无失败，92.617 秒**。
内部 SQLite 升级到 schema 6，只新增适配候选与批准表；保留文件、记忆、操作、应用及 Git 状态。
原始 run_command 仍是可信能力，不具备真人认证；不能将适配器校验等同于正式 A 已接入。
接入步骤、参数、故障恢复和复现命令见 [GIT_ADAPTER.md](GIT_ADAPTER.md)。

以下各阶段记录保留当时的结果与待办；当前 Git 对齐状态以本节为准。

## 2026-11-21 增补：第 3 阶段持续应用与业务持久数据

本阶段基于已推送的 `65a7011` 完成本地修复，用户随后已明确授权检查后推送到 dev-c。
本节记录提交前的验证结果，实际发布状态以 Git 提交与远端分支为准。本阶段只改 C 的
实现、测试和交接说明，共 24 个文件（9 个新增），累计交付清单为 45 项。
LocalTools / WorkspaceAccess / MemoryService 的 9 个公共方法和 contracts 字段保持不变。

| 问题 | 本阶段实现 | 验证与限制 |
| --- | --- | --- |
| 限时脚本无法承载持续应用 | 可选 DockerAppRunner；start_app/app_status/stop_app | 实际启动 HTTP 服务并返回本机 URL；未配置时不公布工具；不支持远程 Docker 或公网发布 |
| 容器退出后业务记录丢失 | Agent/app_id 专属持久数据卷；同标识重新启动/更新代码复用原数据 | 实际预约、取消、容器删除重建后记录一致；B 必须写 DATA_DIR 并记录取消事件 |
| Task2 无法取得业务数据 | export_app_data：JSON/CSV 原文或 SQLite 表转 JSON，生成本任务新产物 | 实际交付、共享及看板读取预约数 2、事件数 3、取消数 1；导出要求先明确停止应用，是时间点快照 |
| 应用归属、重复操作和故障恢复 | 持久登记、随机资源身份、按 Agent 跨进程锁、沿用 action 日志和 unknown 核查 | 跨 Agent 查看/停止/导出拒绝；重复 action 不再执行；并发数量上限、启动失败停机和卷丢失拒绝测试通过 |
| 长时应用需要单独隔离 | 非 root/只读根目录/无宿主挂载；本机端口；应用主动连接过滤与资源限制 | 真实 TCP、UDP 和子进程连接拒绝；持续数据巡检不是底层磁盘硬配额，详见 APPLICATIONS.md |

完整回归共 **182 项：177 项通过、5 项 Windows 原生用例跳过、无失败，83.894 秒**。
本阶段新增 22 项测试（15 项单元/接口、6 项真实应用、1 项 Git 数据格式）；保留全部原有
用例，并将两项旧迁移断言同步为 schema 5。原 Demo 后端检查通过。语法、累计清单、
公共方法参数、文档链接和修改边界核对通过。未执行 Windows 原生验收。

内部 SQLite 升级为版本 5，新增 applications 表，原文件、记忆、操作及 Git 记录保留。
新增 `.json/.csv` 工作产物格式；原始 `.sqlite3` 仅保留在应用私有卷，导出后才进入普通
文件交接。基础工具 9 个，加脚本 2 个、应用 4 个，全配置共 15 个。

交接材料见 [APPLICATIONS.md](APPLICATIONS.md)、[INTEGRATION.md](INTEGRATION.md)。
URL 在 ToolResult.data，A 仍需在正式 UI 展示；B 需按运行/持久数据约定生成业务代码，
D 需独立核验实际功能。测试应用通过不等于正式模型、UI 或全项目已经接入完成。
下一阶段为 C/D Git 命令、返回与审批目标对齐；仍需用户授权，未在本阶段实施。

## 2026-11-21 增补：第 2 阶段 HTML、历史复用与执行范围

本阶段基于已推送的 `f53921a` 完成本地修复，用户随后已明确授权检查后上传。
本节记录提交前的验证结果，实际发布状态以 Git 提交与远端分支为准。
仅修改 C 的实现、测试与交接文档，9 个公共方法签名与共享数据定义不变。

| 问题 | 本阶段实现 | 验证与接入边界 |
| --- | --- | --- |
| HTML 被拒绝 | `.html` / `text/html` 贯通 CRUD、快照、共享、复用、脚本输出、交付与 Git 候选 | 真实 Docker 生成与 Git 对象字节校验通过；UI 预览、翻页与内容质量仍需 A/B/D 验收 |
| 历史文件无法发现 | `list_files` 按 Agent 逐层分页列目录，返回最近保存的产物编号/来源任务 | 空目录、超过 128 项、更新/删除、重启、越权及链接拒绝测试通过；A 保持场景与身份关联 |
| 旧产物不能直接作为 Task2 交付 | `reuse_artifact` 从自有不可变快照创建本任务副本，保留源编号 | 旧证据不变、新任务 finalize 可读取；跨 Agent 必须先受控共享；不覆盖已有文件 |
| 旧任务耗尽执行快照 | 默认只打包脚本的任务目录和明确输入/测试/已有输出；可用 `files` 精确选依赖 | 历史超过 128 文件且超过 8 MiB 时 Task2 仍实际运行；当前范围仍强制限额、拒绝链接并检测输出冲突 |

完整回归共 **160 项：155 项通过、5 项 Windows 原生用例跳过、无失败**，包含真实 Docker、
离线 Git 与内部 HTTPS。原 Demo 后端检查通过。新增 16 项测试由 13 项本地用例、2 项
Docker 用例、1 项 Git 用例组成；Windows 原有测试另补目录列表、任务范围和 junction 检查。
Windows 原生环境仍未验收；不能把跳过解释为该平台已通过。

第 2 阶段当时累计交付清单为 36 项，该阶段变更 16 项。使用方法与参数类型见 README/INTEGRATION：
配置 Docker 后共 11 个工具，未配置时为 9 个；新增 `limit` 为整数、`files` 为路径数组。
原根目录脚本保留默认整体快照语义，新任务建议使用 `tasks/<key>`。
受控共享和证据登记不放宽；旧的 `workspace.py` 格式注释保留，HTML 扩展按最新需求接入。

仍待后续阶段：应用常驻与访问 URL、预约/取消业务数据持久化；C/D Git 调用及授权目标
对齐。A 的场景上下文与 UI、B 的历史摘要/提示词、D 的 unknown/下载/评测问题仍由对应
成员接入。本阶段通过不等于同群连续应用场景或完整项目已经验收。

## 2026-11-21 增补：第 1 阶段 Windows 兼容修复

本阶段经用户同意，在本地 dev-c 修改 C 与测试/说明。本节记录提交前的验证结果；
用户随后已明确授权检查后上传，实际发布状态以 Git 提交与远端分支为准。
公开的 LocalTools、WorkspaceAccess、MemoryService、contracts 签名与字段保持不变。

已加入按需导出、Windows 文件/目录句柄和重解析点防护、Windows Git 字节范围锁、
跨平台有界管道和 Windows Job Object 清理。Windows 原生文件用例共 5 项，非 Windows
环境明确跳过；**尚未取得 Windows 实机验收结果，不能宣称该平台已验证兼容**。
具体运行步骤见 README 的 Windows 小节。本阶段在 macOS 上开启两类容器测试后，
**共收集 144 项：139 项通过，5 项原生 Windows 用例跳过，无失败**；包含真实 Docker、
离线 Git、内部 HTTPS 和新增管道/接口/跨进程锁检查。原 Demo 后端检查通过。
这些结果不等于 Windows 验收已完成；未在原生 Windows 执行本阶段测试。

第 1 阶段结束时，其余阶段仍待用户逐步授权：HTML、历史文件列表/复用和执行
快照范围；应用生命周期和业务数据持久化；C/D Git 命令、返回及审批目标对齐。
同一根目录、同一 Agent 的历史读取与受控共享已有基础，并非所有连续任务能力均缺失。
下载访问限制、unknown 映射和评测问题需要 D 配合；场景上下文与 UI 接入需要 A 配合。

下面各节保留 **2026-11-15 的核对快照**，包括当时 31 个文件、129 项测试与原生 Windows
未支持的状态，供追溯；当前累计交付清单为 45 个文件，以上第 3 阶段增补和 DELIVERY.md 为最新状态。

核对日期：2026-11-15。工作副本：`NLP-Final-Project`，分支：`dev-c`，
基线：`72c5cd57eede6861d18bddb79eb76fcfcad1a2a9`。

**结论：C 已实现并通过已有模块测试；公共接口参数兼容；现有模拟界面交互检查通过。
当前界面尚不能直接替换为真实 C 服务，整个项目尚未完成正式集成和课程验收。**

本文件把已完成和待完成的工作放在一起，供逐项交接。任务依据为仓库的
[README](../README.md)、[接口约定 v1](../Interfaces.md)、
[功能对应链路](../Function_Interface.md) 和 [演示验证说明](../demo/README.md)。
没有取得完整课程原始题目、正式评分细则或统一测试集，因此“符合要求”仅指这里可核对的
仓库约定，不能据此承诺课程满分或外部标准认证。文档里的后续任务不是自动执行授权。

## 1. 状态如何理解

- **已实现/已验证**：指定模块或指定测试已完成，不等于全项目完成。
- **演示通过**：固定决策、模拟服务的流程通过，真实服务仍待接入。
- **待接入**：接口或后端已经有了，需要责任模块完成组装、适配。
- **待验收**：需要真实环境、正式用例或人工检查才能给结论。

本轮只整理文档和做核对，不修改公共协议、A/B/D 或界面代码；未暂存、提交、推送。
C 交付文件的准确范围见 [DELIVERY_FILES.txt](DELIVERY_FILES.txt)，文件用途见
[DELIVERY.md](DELIVERY.md)，具体调用方式见 [INTEGRATION.md](INTEGRATION.md)。

## 2. C 部分任务总表

以下“完成”均限定为 C 自身实现及已注明的测试范围。

| 编号 | 任务与主要文件（位于 local_tools/） | 状态与现有证据 | 团队验收条件 |
| --- | --- | --- | --- |
| C01 | 保持 `workspace.py`、`memory.py` 和共享 contracts 不变；`__init__.py` 导出实现 | 已完成；9 个公共方法参数核对通过，原协议无 Git 差异 | A/D 继续按原参数和返回类型调用 |
| C02 | 私有文件空间与路径边界：`sandbox.py` | 已实现；`test_sandbox.py` 覆盖越界路径、链接、特殊文件等 | A 提供可信 Agent 身份；跨 Agent 不能直接读取 |
| C03 | 文件创建、读取、修改、删除和输入检查：`local_service.py` | 已实现；`test_local_tools.py` | UTF-8 的 `.md/.txt/.py`；重复创建不隐式覆盖；错误返回可解释 |
| C04 | 不可变产物、交接副本、最终证据：`local_service.py`、`storage.py` | 已实现；文件和交接测试 | 保留真实 ArtifactRef；任务终态先 finalize，后下载/评测 |
| C05 | 真实 Python 隔离执行：`docker_runner.py`、`_container_bootstrap.py` | 已实现；真实 Docker 测试 | 断网、资源限制、超时清理；只导出指定输出；配置 Docker 后开放工具 |
| C06 | 脚本测试与修复后的再测试：同 C05 | 已实现；默认 clean(text) 测试及自定义 unittest 用例 | 通用脚本提供适当 test_file；无有效测试不能报测试成功 |
| C07 | 独立经验学习、持久化与检索：`memory_service.py`、`storage.py` | 已实现；`test_memory.py` | A 按 Agent 过滤执行证据，B 实际使用 recall 结果；不把拒绝、unknown 或纯摘要当作成功经验 |
| C08 | action 幂等、持久化和异常恢复：`storage.py`、`local_service.py` | 已实现；重复请求、并发、重启和迁移用例 | 相同 action 的参数不可改写；unknown 不盲目重做 |
| C09 | 服务组装与受控记忆读取：`services.py`、`memory_service.py` | 已实现；`test_c_integration.py` | 稳定运行目录、统一 Agent 目录；A 接入 finalize 与 read_entries |
| C10 | 受限离线 Git 快照提交：`git_service.py`、`git_runner.py`、`_git_bootstrap.py` | 已实现；真实 Git/Docker、冻结清单、恢复与对象核查测试 | D 使用任务路径、所选文件和完整提交编号；不是已有源码分支的通用编辑/合并功能 |
| C11 | HTTPS 发布、凭据隔离、远端核查：`git_remote.py`、`git_publication.py`、`_git_network.py`、`_git_askpass.py`、`Dockerfile.git` | 已实现；真实内部 HTTPS Git 服务测试 | A 批准固定 URL/ref/完整提交/文件清单/摘要；D 再核对；GitHub 场景另行验收 |
| C12 | 自动测试、交接和源码交付说明：`README.md`、`INTEGRATION.md`、`GIT_DESIGN.md`、`DELIVERY.md`、本文件及 `../tests/` | 已完成现阶段材料；上一轮完整 129 项通过，无跳过 | 团队按清单在目标环境复现；用户批准后才提交、上传 |

记忆采用执行证据驱动的经验归纳和文本相似检索，不是模型权重训练或向量检索。
Git 发布是独立任务分支的根快照；若正式题目要求修改已有仓库、创建有父提交的历史、合并
或 PR，这属于需要团队进一步确认和实现的范围，不能把现有能力描述为已覆盖。

## 3. 全项目尚需完成的任务

这张表覆盖当前功能说明中的其他模块与联合验收；不表示 C 获准修改这些文件。

| 编号 | 负责人/位置 | 待完成工作 | 当前状态 | 完成判据 |
| --- | --- | --- | --- | --- |
| A01 | A：`workflow/engine.py`、组装入口 | 实现正式 Workflow，注入真实 B/C/D；设置持久运行目录 | 正式 create_workflow 仍抛 NotImplementedError；Demo 可运行 | 正式入口可创建并完成任务，所用服务身份可确认 |
| A02 | A：Workflow/会话与调度 | 群聊、私聊、委派协商、再委派、澄清、身份与可见范围校验 | 演示通过，正式实现待接入 | 用真实 B/C/D 复验消息隔离及子任务回传 |
| A03 | A + D：审批与恢复 | action 绑定、精确发布目标展示、一次性回复；unknown 核查流程 | 演示审批和测试适配器通过；正式接入待做 | 拒绝不推送，重复答复不重复执行，批准后目标变化被拒绝 |
| A04 | A + C：任务生命周期 | 决策前 recall、终态按 Agent learn；记录 memory_errors；终态 finalize | C 入口具备，测试联调通过 | 下载/评测前交付登记完成；学习不重复；记忆故障不伪造成功 |
| A05 | A：`streamlit_app.py` / UI 适配层 | 消除 Demo 专用属性与方法依赖，按权限读取记忆和产物 | 待接入，见 F01–F04 | 真实 C 完成任务后，界面展示和下载无异常 |
| A06 | A：界面与入口 | 支持正式任务输入、动态角色目录；明确 CLI 是否作为交付入口 | UI 只识别三个固定任务；main.run 未实现 | 非示例任务能进入正式任务流程；启动文档与实际入口一致 |
| B01 | B：`agents/decision.py` 及实现 | 接入 DeepSeek 或 HKGAI，解析/校验 AgentDecision | 当前可见正式文件为 Protocol，Demo 为固定规则 | 真实模型完成分工、协商、工具选择和澄清；记录模型配置 |
| B02 | B：工具参数与产物 | 使用 ToolSpec；任务路径、create/update、真实 ArtifactRef、脚本测试入口 | 测试里有 TaskPathAgents；正式 B 待做 | 连续两个任务无同名覆盖冲突，handoffs 前缀不破坏引用 |
| B03 | B：错误处理和经验复用 | 区分失败/拒绝/unknown，使用本 Agent 的 memories 改善决策 | 固定场景有演示；真实模型待验收 | 新任务能利用相关经验且不盲目重试未知结果；以运行证据评价效果 |
| D01 | D：`external_tools/` | 真实搜索、下载、来源回退；通过 WorkspaceAccess 存产物 | 正式接口待实现，Demo 返回固定来源 | 实际网络来源可追溯，下载失败可处理，返回真实 ArtifactRef |
| D02 | D + A：Git 工具适配 | 真实命令形式、提交 JSON、目标配置、凭据提供器和批准参数核对 | C 已有后端；ApprovedGitAdapter 仅在测试中 | 见 F05；在用户指定并授权的仓库完成发布与只读核查 |
| D03 | D：`evaluation/` | 正式用例、内容判定、总体/子任务完成率、耗时及人工等待 | Protocol + DemoEvaluator；正式实现待接入 | 从实际交付证据判定，任务失败也保留证据，不将模拟 100% 当正式结果 |
| D04 | D + A/B：评测路径与生命周期 | 适配完整 ArtifactRef.name 和 finalize；保持标准独立于模型输入 | 测试中 namespaced_case 已示范 | 任务路径变化不误判；未登记/跨任务证据读取被拒绝 |
| T01 | 全组：课程需求核对 | 取得原始题目、评分细则、中期/最终测试集，确认 Git 和“进化”范围 | 待资料与联合确认 | 每条正式要求对应实现、用例和证据；差异有明确处理决定 |
| T02 | 全组：环境与依赖 | 固定 Python/Streamlit/模型 SDK 等依赖；准备 Docker、Git 镜像、凭据配置 | C 环境已说明；仓库未发现统一依赖清单 | 干净目标环境能按文档启动；凭据不进入仓库 |
| T03 | 全组：真实端到端验收 | 真实模型、搜索、C、GitHub、正式评测联合运行；故障/拒绝/重启场景 | 待验收 | 保存真实输入、运行状态、交付物和指标，说明未覆盖项 |
| T04 | A + 全组：界面人工验收 | 桌面/窄屏布局、中文长文本、键盘操作、实际下载、多用户身份 | 本轮仅组件交互检查；未做这些检查 | 在目标浏览器和部署方式逐项确认；若要求无障碍标准，另做专项验收 |
| T05 | 用户 + 全组：代码交付 | 核对 31 个 C 文件，确认提交及推送 dev-c，再按团队流程合并 | 待用户许可 | 远端分支与提交一致，无运行数据/凭据；详见 DELIVERY.md |

## 4. 公共接口兼容性

本轮用 `inspect.signature` 对照了参数名、顺序、类型位置规则与默认值；9 项均一致。
返回类型对照源码，并以实际调用/已有测试核对关键结果；这不是完整静态类型检查器报告。

| 协议 | 具体实现 | 核对结果 |
| --- | --- | --- |
| LocalTools.list_tools / execute / workspace_for / read_evidence | FileLocalTools，同名 4 方法 | 参数兼容；workspace_for 返回具体 FileWorkspace，具备 WorkspaceAccess 要求的方法 |
| WorkspaceAccess.read_artifact / write_file / run_command | FileWorkspace，同名 3 方法 | 参数兼容；返回 bytes / ArtifactRef / CommandResult；命令仍受允许列表约束 |
| MemoryService.recall / learn | PersistentMemory，同名 2 方法 | 参数兼容；返回 tuple[MemoryEntry, ...] / MemoryUpdate |
| ToolSpec / ToolRequest / ToolResult / ArtifactRef / TaskRun / CommandResult | 使用原共享定义 | 原字段未修改；实际关键字调用、原 task_id/action_id 回传、UTF-8 和 JSON 数据检查通过 |
| 9 个工具的 input_schema | 配置 DockerRunner 后列出的完整工具集 | 通过 jsonschema 的 schema 合法性检查；不表示所有外部模型供应商的工具格式都可原样接收 |
| finalize(run) / publish_run(run) / read_entries(agent_id, ids) | C 的可信组装辅助方法 | 不属于原 Protocol；A 的适配层必须显式接入，不能当作 Agent 自由调用工具 |

不配置 DockerRunner 时，list_tools 不提供 test_script/run_script，避免宣告不可执行能力。
C 内部还会校验参数和权限；A 仍负责身份、会话、任务和人工批准。保留 Protocol 不代表
当前 Demo 的内部 API 与真实实现完全相同，下面列出的差异必须处理。

## 5. 已发现的接口与界面接入问题

优先级表示正式集成的重要程度：P0 为阻止真实流程或正确授权的缺口，P1 为使用和验收问题。
源码位置以本次核对的基线为准。这里列的是接入问题，不把模拟程序的明确用途当成其缺陷。

| 编号/级别 | 证据位置 | 影响 | 责任与修复验收 |
| --- | --- | --- | --- |
| F01 / P0 | `streamlit_app.py:230` 调用 build_demo；`demo/scenarios.py:205` 组装四个模拟服务；`workflow/engine.py:111` | 当前 UI 没有使用真实 C 或正式 B/D；仅有文件实现不能自动让界面变成真实系统 | A 完成正式工厂与 UI 注入；启动后确认 C 的持久目录及真实服务配置 |
| F02 / P0 | `streamlit_app.py:46` → `demo/scenarios.py:218` 调用 `workflow.local.publish(task_id, artifacts)` | FileLocalTools 没有 publish；直接替换会 AttributeError，且真实证据未登记不能读取 | A 在可信终态调用 `c.finalize(run)`，再展示、下载、评测；本轮实际复现方法缺失；交接测试验证先登记后读取 |
| F03 / P0 | `streamlit_app.py:123` 读取 `workflow.memory.entries.values()` | PersistentMemory 不提供全局 entries；直接替换在最终记录展示时失败，也不应绕过 Agent 隔离 | A 保留 recall 的 Agent→ID 映射，认证查看者后调用 `read_entries`；跨 Agent ID 必须拒绝 |
| F04 / P0 | `streamlit_app.py:25,81,113,203` 使用 direct_conversation、agents.push_failure、tools、conversations | 都是 Demo 的具体依赖，不在 Workflow 公共协议内；仅满足 Protocol 的正式实现不保证有这些属性 | A 用公共调用与受控 UI 适配层管理会话、工具展示和服务配置；不能给正式模型强加模拟属性 |
| F05 / P0 | `demo/services.py:186–196` 使用模拟 Git 命令，将所有非零/None 结果当 failed | 命令不满足真实 C 允许列表；提交 JSON 未解析；None 对应不确定结果不能一律失败重试 | D 按 GIT_DESIGN 适配，A 展示和冻结真实审批目标；None→unknown，重复请求先核查；不可直接复用模拟 D |
| F06 / P1 | `demo/scenarios.py` 的根文件名、`make_case`；真实交接名称带 tasks/ 或 handoffs/ | 持久环境重复 create 可能冲突；按根文件名找产物可能漏取或误判 | B 使用任务路径和真实引用；D 按完整名称/引用判定；测试适配器只作参考，不作为正式 B/D |
| F07 / P1 | `streamlit_app.py:28–31,76–86` 只将 SCENARIOS 的精确匹配当任务；角色来自固定 AGENTS | 任意新目标目前只是普通聊天；不能证明能完成课程新任务 | A/B 明确正式任务发起方式和动态角色；用不在三个示例中的目标验收 |
| F08 / P1 | `streamlit_app.py:130,146–156` 使用 DemoEvaluator、固定 make_case、独立 build_demo | 页面完成率是模拟场景指标，与真实服务和正式题目不同 | D 接入正式评测及课程用例；UI 标明测试环境和指标来源 |
| F09 / P1 | UI 使用 session_state；C 使用磁盘/SQLite；仓库无统一依赖清单 | 会话恢复、实际部署和跨机器版本兼容尚无充分证据 | A 确认恢复/身份方式，全组锁定环境并做目标机器复验；本轮只验证指定版本 |

不通过给 C 增加无权限的全局 entries、放宽 Git 任意命令或跳过交付登记来“兼容”演示。
正确接入示例和生命周期在 [INTEGRATION.md](INTEGRATION.md)，Git 约定在
[GIT_DESIGN.md](GIT_DESIGN.md)。

## 6. 界面检查与要求覆盖

本轮在独立临时虚拟环境运行原仓库 `python -B -m demo.ui_checks`，结果 **PASS**。
环境为 macOS、Python 3.14.3、Streamlit 1.67.0；没有改项目或全局 Python 依赖。
测试启动出现一次 bare-mode ScriptRunContext 提示，进程正常退出，所有断言通过。

| 界面项目 | 本轮结果 | 结论范围 |
| --- | --- | --- |
| 群聊、私聊切换与消息隔离 | 通过 | 模拟用户/角色、Streamlit AppTest 组件交互 |
| 澄清转入对应私聊、错误答复后再问、有效答复继续 | 通过 | 固定比较任务；不证明真实模型会自主澄清 |
| 审批按钮位于正确会话、批准/拒绝后继续 | 通过 | 模拟推送计数与任务状态；正式 Git 目标展示待接入 |
| 交付预览、下载控件、重复重绘不重复交付 | 原脚本覆盖的展示流程通过 | 未在浏览器实际点击下载校验文件；真实 C 登记链路另有交接测试 |
| 经验展示、模拟推送失败、独立批量评测 | 通过 | DemoMemory / DemoEvaluator；真实记忆界面仍有 F03 |
| 实际浏览器外观、移动端、键盘/屏幕阅读器、多人部署 | 未验证 | AppTest 不是像素布局、无障碍或多用户安全验收 |

| 仓库功能要求 | 当前判断 | 尚缺的正式验收 |
| --- | --- | --- |
| §2.1 沟通、分工、协商、澄清、人工批准 | 演示流程通过；正式 A/B 待接入 | 真实模型与服务下的自主流程和精确授权 |
| §2.2 私有环境、独立记忆、成功失败经验复用 | C 实现及测试通过 | 正式 A/B 使用记忆后的任务表现；是否满足原始“进化”评分细则 |
| §2.3 文件和代码工具 | C 测试通过，包括真实 Docker | 团队目标机器、正式脚本任务与测试文件 |
| §2.3 搜索、获取数据 | 只有模拟来源流程通过 | D 的真实联网与来源证据 |
| §2.3 Git 提交和 GitHub 推送 | C 真实 Git/内部 HTTPS 通过 | 正式 D、真实用户批准及授权 GitHub 仓库；确认根快照满足题意 |
| §2.4 文档格式 | C 支持并校验 UTF-8 `.md/.txt`，代码 `.py` | 用正式任务输出核验内容正确性 |
| §2.5 简单实用界面 | 现有模拟界面功能检查通过 | F01–F09 的正式适配和人工界面验收 |
| §2.6 DeepSeek 或 HKGAI | 未完成真实验证 | B 的真实调用和运行证据 |
| §3 自动评测、完成率和耗时 | 模拟评测通过，C 提供受控证据 | D 的正式标准、课程用例和真实系统指标 |

工程兼容范围：C 宿主代码无新增 pip 依赖；24 个交付 Python 文件通过 Python 3.10
语法解析，但这不是所有 Python 3.10+ 版本的运行证明。现有实际测试为 macOS/Python
3.14 和 Linux 容器。C 依赖 POSIX 文件句柄与锁，**不支持原生 Windows**；若团队使用
Windows，需要确定 Linux/WSL2 等目标环境后再测试。演示文档中的 PowerShell 命令本身
不能证明真实 C 能在原生 Windows 运行。

## 7. 验证记录与复现

| 验证项 | 结果与时间范围 |
| --- | --- |
| 上一轮干净导出 C 完整测试 | 基线加当时 30 个交付文件；129 项通过、无跳过；包含真实 Docker/Git/内部 HTTPS；详见 DELIVERY.md |
| 本轮公共接口参数核对 | 9/9 相同；关键字调用、共享返回对象、原 task/action 编号、中文 UTF-8 与 JSON 检查通过 |
| 本轮工具 schema 核对 | 配置 DockerRunner 后的 9 个 schema 通过 jsonschema 合法性检查 |
| 本轮 Python 语法核对 | 24 个 Python 文件通过 ast.parse(feature_version=(3,10)) |
| 本轮 C 针对性交接复验 | HandoffTests 的 4 项全部通过，无跳过 |
| 本轮原 Demo 后端检查 | demo.checks 通过 |
| 本轮原 Demo 界面检查 | demo.ui_checks 通过，Streamlit 1.67.0 |
| 本轮负向接入核对 | 复现缺少 publish；确认 PersistentMemory 无 entries；按源码核对其余 F 项 |
| 本轮修改边界 | 原协议、contracts、A/B/D、demo、主入口、UI 无差异；只新增本文件并更新 C 的说明/交付清单 |

本轮没有更改运行代码，因此没有重复运行上一轮完整 129 项容器测试；不能把本轮 4 项
针对性复验与 129 项相加说成新增测试。当前清单增加本文后为 31 个文件，上一轮干净导出
仍是 30 个文件的历史验证记录。

在项目根目录复现主要检查：

```sh
# C 生命周期、接口使用与权限相关的 4 个已有测试
PYTHONPATH=tests python3 -B -m unittest test_c_integration.HandoffTests -v
python3 -B -m demo.checks

# 在已有 Streamlit 环境中检查模拟 UI；本轮实测版本为 1.67.0
python3 -B -m demo.ui_checks

# Docker、Python 镜像和本项目 Git 镜像准备好后，执行完整 C 测试
NLP_C_DOCKER_TESTS=1 NLP_C_GIT_TESTS=1 python3 -B -m unittest discover -s tests -p 'test_*.py' -q
```

Streamlit 安装/环境选择是 UI 依赖，不应加进 C 的标准库依赖声明。完整环境准备步骤见
[DELIVERY.md](DELIVERY.md) 与 [README.md](README.md)。正式验收时记录具体模型、
Python、Streamlit、Docker 和镜像版本；不要只记录“测试通过”。

## 8. 后续按阶段推进

以下为建议顺序，沿用“得到用户许可后再进行下一步”的约定。

1. **A/C 接入**：先解决 F01–F04，在正式组装/界面适配层连接 C，验证 finalize、记忆详情
   和下载；涉及 A/UI 文件，实施前确认团队允许的修改边界。
2. **B/D 接入**：真实模型、任务路径、搜索/下载、Git 命令和状态适配；解决 F05–F08。
3. **联合验收**：授权 GitHub 目标、正式用例、目标系统、真实界面、重启与异常场景；
   完成 T01–T04，记录证据后再更新状态。
4. **提交与上传**：用户确认清单和验收结论后，按 DELIVERY.md 提交并推送 dev-c。

没有用户新的许可，不从本次核对自动进入上述实施或上传阶段。

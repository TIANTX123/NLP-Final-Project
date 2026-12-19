# C 模块交付与上传前核对

本交付对应 `TIANTX123/NLP-Final-Project` 的 `dev-c` 分支，基于
`72c5cd57eede6861d18bddb79eb76fcfcad1a2a9`。当前第 4 阶段基于已推送的 `54bea86`，
新增 C/D Git 接口与授权适配，已完成本地验证。用户随后已明确授权检查后上传到 dev-c。
本文记录提交前的验证结果，实际发布状态以 Git 提交及远端分支为准。Windows 适配仍待原生系统验收。
正式 A/B/D 接入、课程正式测试集和真实 GitHub
运行场景仍需团队验收。
本文件不是“整个项目已经全部完成”的声明。

## 需要提交哪些文件

精确清单是 [DELIVERY_FILES.txt](DELIVERY_FILES.txt)，相对原始基线共 **50 个文件**：
1 个既有文件修改（`local_tools/__init__.py`），49 个新增文件。清单仅包含 C 的
改动，不重复列出仓库中原有且未修改的接口文件。所有路径都相对项目根目录。

| 文件组 | 位置与文件 | 用途 |
| --- | --- | --- |
| 入口与组装（2） | `local_tools/__init__.py`、`services.py` | 导出服务，统一创建文件、执行与记忆服务，登记终态交付 |
| 文件与持久化（3） | `local_tools/local_service.py`、`sandbox.py`、`storage.py` | 文件工具、私有工作空间、不可变产物、交接、证据与 SQLite 状态 |
| 独立记忆（1） | `local_tools/memory_service.py` | 按 Agent 学习、保存、检索和读取经验 |
| Python 执行（3） | `local_tools/docker_runner.py`、`_container_bootstrap.py`、`_process.py` | 真实断网容器运行、测试、明确产物导出及跨平台有界管道 |
| Git 执行与适配（10） | `local_tools/git_adapter.py`、`git_contract.py`、`git_service.py`、`git_runner.py`、`git_remote.py`、`git_publication.py`、`_git_bootstrap.py`、`_git_network.py`、`_git_askpass.py`、`Dockerfile.git` | 离线提交、受限 HTTPS 推送、凭据隔离和结果核查 |
| 持续应用（5） | `local_tools/app_service.py`、`app_runner.py`、`_app_worker.py`、`_file_lock.py`、`Dockerfile.app` | 应用生命周期、本机 URL、持久数据卷、隔离与数据导出 |
| 使用与交接（8） | `local_tools/README.md`、`INTEGRATION.md`、`GIT_DESIGN.md`、`GIT_ADAPTER.md`、`APPLICATIONS.md`、`DELIVERY.md`、`DELIVERY_FILES.txt`、`TASKS_AND_COMPATIBILITY.md` | 使用说明、A/B/D 接入、应用/数据与 Git 边界、任务与兼容性核对、交付清单 |
| Windows 宿主适配（2） | `local_tools/_windows_files.py`、`_windows_job.py` | Windows 文件与锁、重解析点防护、CLI 进程树清理；原生验收待完成 |
| 测试（16） | `tests/test_local_tools.py`、`test_sandbox.py`、`test_docker_integration.py`、`test_memory.py`、`test_c_integration.py`、`test_git_service.py`、`test_git_adapter.py`、`test_git_adapter_integration.py`、`test_git_integration.py`、`test_git_remote.py`、`test_platform_compat.py`、`test_history.py`、`test_apps.py`、`test_app_integration.py`、`app_fixture.py`、`git_https_fixture.py` | 文件/代码/记忆、历史/应用/业务数据、联调、Git 隔离、真实 HTTPS、平台兼容与故障验证 |

下划线开头的容器驱动与凭据读取文件也必须提交，不能当作临时文件删去。
`tests/git_https_fixture.py` 是真实 HTTPS 测试所需的辅助文件，也必须一起提交。

## 边界及接口核对

本次没有修改 `contracts.py`、`local_tools/workspace.py`、`local_tools/memory.py`，
共享数据字段与原 Protocol 签名保持不变。`create_services`、`finalize`、`read_entries`、
`external_tools`、`prepare_approval`、`record_reply`
是具体实现提供的可信组装辅助入口，接入要求见 [INTEGRATION.md](INTEGRATION.md)。

没有修改 `agents/`、`workflow/`、`external_tools/`、`evaluation/`、`demo/`、主入口或 UI。
C 不替代 B 作模型决策、不改 D 的搜索/下载/评测实现、不替代 A 认证真人。新增 C 适配器
可在原 ExternalTools 槽位替换旧 Git 工具并核对持久批准。底层 run_command 不包含批准记录，
A 必须路由模型 Git 调用到适配器并接入两个可信授权钩子，详见 GIT_ADAPTER.md。

| 交给谁 | 接入时必须处理的事项 |
| --- | --- |
| A | 注入 C 服务；在决策前 recall、终态按 Agent 提交 learn；交付下载/评测前 finalize；记忆界面按所属 Agent 读取；审批固定 URL、ref、完整提交、文件清单和摘要 |
| B | 按 ToolSpec 调用；使用任务路径和完整 ArtifactRef；显式区分 create/update；对 unknown 先核查，不盲目重试 |
| D | 通过 WorkspaceAccess 读写；与 A 组装 C 的 Git 适配器，保留真实状态；按真实引用独立取证评测 |

测试中的 DemoAgents、固定来源、模拟 Git 和 ApprovedGitAdapter 都仅用于指定测试。
其中 HTTPS 的 Git 与服务器真实执行。新增测试直接使用 C 的 GitToolsAdapter，开启
NLP_C_D_BRANCH_TESTS=1 可加载实际 dev-d 验证委托；A/B 钩子测试仍不能代替正式团队接入。
当前 Git 发布能力是独立任务分支的根快照，不包含修改、合并已有源码分支的通用能力。

## 依赖、环境与复现

C 的宿主实现和测试使用 Python 标准库及仓库已有模块，无新增 pip 依赖。
代码语法兼容目标是 Python 3.10+；实际验证环境为 macOS / Python 3.14 与 Linux 容器。
Windows 宿主适配已在本地加入，原生 Windows/NTFS 验收尚未完成；步骤与环境要求见
README 的 Windows 小节。不能用 macOS 上的模拟或跳过结果证明 Windows 可用。
完整应用的模型、界面和外部服务依赖由相应成员负责。

文件与记忆功能不需要 Docker。真实脚本、Git 与持续应用验证需要 Docker 已启动、官方
Python 镜像可用，并构建最新 Git 和应用镜像。运行时不自动下载依赖。
在项目根目录执行：

```sh
docker pull python:3.12-slim
docker build --pull=false -f local_tools/Dockerfile.git -t nlp-c-git:local local_tools
docker build --pull=false -f local_tools/Dockerfile.app -t nlp-c-app:local local_tools
NLP_C_DOCKER_TESTS=1 NLP_C_GIT_TESTS=1 NLP_C_APP_TESTS=1 python3 -B -m unittest discover -s tests -p 'test_*.py' -q
python3 -B -m demo.checks
```

未设置对应的三个测试开关时，容器测试会显示 skipped，不能把跳过当作完整验收。
真实 HTTPS 测试使用临时内部 Docker 网络，不开放宿主机端口、不访问 GitHub、不需要
个人令牌；测试完成后清理自己创建的容器、卷和网络。

上一轮交付验证在临时干净目录进行：先导出基线提交，再仅复制当时 DELIVERY_FILES.txt 中的
30 个文件，清空额外 PYTHONPATH 后运行上述完整检查。**129 项测试全部通过、无跳过**，
原项目 demo.checks 也通过。原工作区交付文件在验证期间未变化，临时目录已删除。
因此该次验证涵盖清单是否漏文件，而不只是在开发工作区重新运行。

随后新增 [任务与兼容性核对](TASKS_AND_COMPATIBILITY.md)，当时交付为 31 个文件。
该轮未改运行代码，复验了 4 项 C 交接测试、原 Demo 后端与 Streamlit 界面检查，均通过；
并核对 9 个公共方法参数、9 个工具 schema 及语法。完整任务、接入阻塞和未验证范围见该文件。
模拟界面通过不代表正式 UI 已接入 C，不能将其作为全项目完成的证据。

2026-11-21 Windows 适配阶段在 macOS 开启全部 Docker/Git 测试后，共收集 144 项：
**139 项通过、5 项原生 Windows 用例明确跳过、无失败**；原 Demo 后端检查通过。
本阶段修改了宿主代码，以上为新的全量回归记录，不是复用上一轮 129 项结果。
Windows 原生目录句柄、junction、防替换以及 Docker/Job Object 路径仍须在目标机器
验收；运行 `test_platform_compat.py` 的步骤见 README。这里记录提交前的测试结果，
原生验收限制在上传后仍然适用。

2026-11-21 第 2 阶段完整回归：**160 项收集，155 项通过，5 项 Windows 原生用例跳过，
无失败，耗时 64.781 秒**。包含新增 13 项历史/HTML/快照测试、2 项真实 Docker 测试、
1 项真实 Git HTML 对象测试；原有测试全部保留，Windows 原生用例补入目录列表及任务范围
检查，但未在目标系统执行。原 Demo 后端检查通过，36 项清单和 Python 3.10 语法检查通过，
公共接口签名检查包含在完整回归中。当前环境未安装 jsonschema，未重新执行第三方 schema
验证器；运行参数的类型、范围及拒绝行为由本轮测试覆盖。

第 2 阶段相对 `f53921a` 共 **16 个变更文件**：6 个 C 实现文件、4 个测试文件（其中
`tests/test_history.py` 为新增）、6 个 C 文档/清单文件。没有改共享 Protocol、A/B/D 或 UI。
该阶段新增工具以现有 ToolSpec/ToolRequest/ToolResult 发布；当时数据表字段与 schema 版本仍为 4，
仅增加产物归属/名称查询索引，既有 SQLite 运行目录无需手工迁移。

2026-11-21 第 3 阶段完整回归：**182 项收集，177 项通过，5 项 Windows 原生用例跳过，
无失败，耗时 83.894 秒**；原 Demo 后端检查通过。新增 15 项应用单元/故障/权限测试、
6 项真实应用测试及 1 项 Git JSON/CSV 对象测试。真实预约测试执行了创建两条预约、取消
一条、重建容器后核对全部记录、导出 SQLite、交付/共享数据以及 Task2 看板读取记录。
另验证 TCP/UDP/子进程主动连接拒绝、错误应用停机、卷丢失拒绝空数据替代、JSON/CSV
导出、链接与大小限制。测试用应用、容器、网络和卷均按自身身份清理。

本阶段相对 `65a7011` 共 **24 个变更文件**（9 个新增、15 个修改），仅在 C 与测试/文档
范围。累计 45 项清单、Python 3.10 语法、文档链接和 9 个公共接口参数核对通过。
新增 applications 表使内部存储升级到 schema 5，旧版本数据保留；旧源码不可并发访问
已升级的运行目录。默认应用通道关闭，显式配置 DockerAppRunner 后才公布 4 个工具。
具体 B 代码约定、URL 返回方式和数据交接步骤见 [APPLICATIONS.md](APPLICATIONS.md)。

此结果是 macOS 宿主与 Linux Docker 的模块及测试应用验收，不等于 Windows、正式模型
生成代码、正式 UI、多用户/公网部署或实时跨应用数据同步已经验收。数据快照导出要求
显式停止应用；需要继续服务时可再启动。当时 Git 调用对齐列入下一阶段；当前进展见下方第 4 阶段记录。A/B/D 正式接入仍待完成。

2026-11-21 第 4 阶段完整回归：**198 项，193 项通过，5 项 Windows 原生跳过，无失败，
92.617 秒**。本阶段新增 13 项适配/授权单元测试、3 项真实 Git/HTTPS 测试；三个旧迁移
断言同步为 schema 6。实际 D 对照使用本地提交 `7cb850342e82c2f24cb467bdef125d2d16089094`。
已验证旧 D 调用拒绝、适配后选定旧产物发布、批准前零写入、拒绝与参数篡改、重启和并发去重、
真实推送响应丢失后 unknown/只读核查，以及 Demo A 授权钩子、finalize 与记忆兼容。

完整回归命令在上述三个开关外加 `NLP_C_D_BRANCH_TESTS=1`。适配用法和单独复现见
[GIT_ADAPTER.md](GIT_ADAPTER.md)。公共协议、其他成员源码和 UI 未修改；正式 A 的身份
认证、批准界面及钩子尚须接入，正式模型、Windows 和 GitHub 运行时发布未验收。
本阶段累计清单 50 项、实际变化 18 项（5 新增）；用户已授权检查后上传到 dev-c。
原 Demo 后端检查通过；累计清单、C 修改范围、公共协议、Python 3.10 语法、UTF-8 和
文档链接检查通过，Git diff 无空白错误。本阶段完整回归之后仅整理文档，运行代码未变。
获得上传授权后再次完整复验：198 项，193 项通过、5 项 Windows 原生跳过、无失败，
90.740 秒；原 Demo 检查再次通过。远端 dev-c 与本地基线 54bea86 一致，无待合并提交。

## 已做的上传前检查

- 待提交内容仅在 `local_tools/` 和 `tests/`，公共协议和其他成员文件无差异。
- 精确清单与工作区全部待提交文件逐一对应，不依赖目录通配暂存。
- 检查源码语法、UTF-8、文本格式、文档引用与运行依赖。
- 检查提交文件中的私钥块、常见令牌格式及含凭据 URL。命中的
  `tests/test_git_remote.py` 中 `example.com` 地址是验证拒绝行为的固定假凭据；
  HTTPS 夹具中的固定测试口令仅在临时内部服务使用，未发现本次需要移除的真实凭据。
  这是对当前交付文件的检查，不是对整台电脑或未来新增文件的保证。
- `runs/` 与 `__pycache__/` 已被原 `.gitignore` 排除。清单不包含数据库、工作产物、日志、
  `.env`、令牌、私钥、证书、Docker 镜像或卷。

2026-11-15 的只读远端查询确认：远端 `dev-c` 与本地 HEAD 均为
`72c5cd57eede6861d18bddb79eb76fcfcad1a2a9`。GitHub 连接器当时不能读取该仓库，
本地 `git ls-remote` 查询成功。随后用户授权上传，31 个文件已以 `08e8eca` 推送 dev-c。
2026-11-21 Windows 阶段已获用户批准，以 `f53921a` 推送 dev-c，上传后核对远端一致。
第 2 阶段以 `65a7011` 推送 dev-c，上传后核对远端一致。
第 3 阶段以 `54bea86` 推送 dev-c。第 4 阶段先完成本地修改，用户随后已授权检查后上传。
当前 50 项清单表示 C 的累计交付范围，不表示本阶段要重新新增 50 个文件。

## 确认后怎样提交和上传

下面是获得用户确认后的提交与上传步骤；后续阶段仍须另行获得授权。
这里上传的是 C 模块源码，与应用运行时的 Git 产物发布是不同流程。

先在正确的本地项目目录检查分支、远端和工作区：

```sh
git branch --show-current
git remote -v
git status --short
git ls-remote --exit-code --heads origin dev-c
```

应确认当前分支为 `dev-c`，origin 为 `https://github.com/TIANTX123/NLP-Final-Project.git`。
若远端已有新提交，先核对并整合变化；不要覆盖同学的工作或强制推送。
获准创建本地提交后，仅按精确清单暂存并检查：

```sh
git add --pathspec-from-file=local_tools/DELIVERY_FILES.txt
git diff --cached --name-status
git diff --cached --check
git diff --cached --stat
git diff --cached
git commit -m "Implement C local tools, memory and isolated execution"
```

首次整体交付时暂存文件应与清单一致；阶段更新只暂存清单中实际变化的文件。
若此前暂存了其他文件，先单独核对，不要一起提交。
`git commit` 只保存到本地。获得上传确认后，再检查远端并推送：

```sh
git fetch origin
git log --oneline HEAD..origin/dev-c
# 上面没有尚未整合的远端提交，并且提交内容已确认时：
git push origin HEAD:dev-c
```

如果有远端新提交、登录失败、权限不足或分支保护限制，应根据实际原因处理，不使用
`--force` 绕过。推送成功后核对 GitHub 的 dev-c 提交与文件，再按团队要求发起合并请求。
不要把整个电脑目录、旧下载目录、运行数据或 Docker 状态一起上传。

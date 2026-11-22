# C 模块：文件、产物、隔离执行与独立记忆

当前实现完成真实文件操作、Agent 文件隔离、不可变产物、受控交接及评测证据登记。
已增加真实 Docker Python 脚本运行与测试，以及独立经验的持久化、提取和相关性检索。
可选的独立 Git 后端支持离线真实提交、清单核验和重启恢复；显式配置远端后，支持
固定 HTTPS 目标的受限推送、认证与不确定结果核查。已在内部 HTTPS 测试远端验收，
新增 `GitToolsAdapter` 对齐 D 的 Git 工具与持久批准记录，见 [Git 接口与授权适配](GIT_ADAPTER.md)。
正式 A 仍需接入认证后的批准钩子与界面；真实 GitHub 验收待完成。Python 沙箱继续断网。
现有 `workspace.py`、`memory.py` 和 `contracts.py` 的协议没有修改。
可选 `DockerAppRunner` 提供持续应用、本机 URL、持久业务数据与数据快照导出，见
[应用运行与持久数据交接](APPLICATIONS.md)。它独立于限时脚本通道，默认不启用。

整体组装、界面接入、任务路径及真实 Git 缺口见 [联调交接说明](INTEGRATION.md)。
提交范围、环境复现和源码上传步骤见 [C 交付清单](DELIVERY.md)；
[DELIVERY_FILES.txt](DELIVERY_FILES.txt) 列出本次应提交的精确路径。

全部任务、接口核对、界面检查结果和正式接入缺口见
[TASKS_AND_COMPATIBILITY.md](TASKS_AND_COMPATIBILITY.md)。
可用 `create_services(...)` 一次性创建共享身份范围和存储目录的文件/记忆服务，
终态交付通过返回对象的 `finalize(run)` 登记。

## 初始化与运行环境

Python 3.10+，仅使用标准库。macOS/Linux 保留 POSIX 目录句柄实现；本地新增 Windows
宿主适配，使用 Win32 目录句柄、重解析点检查、字节范围锁和 Job Object。
**Windows 适配代码已经加入，尚未在 Windows 实机验收，不能当作已验证的平台支持。**
传入专用且可信的存储根目录，不要把项目源码目录当成 Agent 工作目录。
执行脚本另外需要可用的 Docker 服务及预先下载的官方 Python 镜像：

```sh
docker pull python:3.12-slim
```

```python
from local_tools import DockerRunner, FileLocalTools

local = FileLocalTools(
    root="runs/c",
    agent_ids=("coordinator", "researcher", "writer"),
    max_file_bytes=2 * 1024 * 1024,
    runner=DockerRunner(image="python:3.12-slim", timeout_seconds=15),
)
```

同时省略 `runner`、`git_runner`、`app_runner` 时仅提供文件工具，不调用 Docker。
配置 runner 时仍是惰性启动，
首次执行解析本地镜像的内容 ID，后续固定使用该 ID；也可以直接配置镜像 digest。
程序不自动下载镜像、不启动 Docker Desktop，也不会失败后退回宿主机执行。

`agent_ids` 是可信组装代码配置的身份和交接范围。未知 Agent 不会被自动创建。
不同租户/项目应使用不同根目录；这里不实现用户登录，也不从模型参数推断用户身份。
A 必须校验任务参与者、会话权限及 `ToolRequest.agent_id`，再调用 C。
C 复核文件归属、接收方白名单、路径及参数，但不掌握 A 的完整会话状态。

### Windows 宿主适配与待验收步骤

本阶段目标环境为 Windows 10/11、64 位 Python 3.10+、当前用户专用的本地 NTFS 目录。
文件与记忆无需 Docker；脚本和 Git 需要 Docker Desktop 的 **Linux 容器**模式及已准备
好的 Python/Git 镜像，不支持把这些 Linux 镜像当作 Windows 容器运行。

- 包导出按需加载。只导入 `memory.py`、`workspace.py` 不会加载执行后端；宿主 Git 的
  `fcntl` 只在 POSIX 锁分支导入。Linux 容器里的 `fcntl` 不需要删除。
- Windows 逐级打开父目录，在文件操作期间禁止删除或改名；检查文件句柄，拒绝所有
  重解析点（包含 junction）、硬链接和特殊文件。仍保留不可变产物与 Agent 权限校验。
- Windows Git 锁使用 `msvcrt` 字节范围锁；同一任务跨进程串行，超时不绕过锁。
- 宿主管道改用有界线程读写，避免 Windows 的 selectors 管道限制；Windows 用 Job
  Object 清理 Docker CLI 进程树，POSIX 使用进程组。容器仍由 Docker 单独确认清理。
- 所有平台统一拒绝 Windows 设备保留名、ADS 冒号、尾随点/空格及不兼容字符。
  工具路径继续使用 `/` 分隔的相对路径；中文 UTF-8 文件名可以使用。

在项目根目录的 PowerShell 运行：

```powershell
# 包含 5 项必须在 Windows 实际执行的文件/目录安全检查
py -3 -B -m unittest discover -s tests -p test_platform_compat.py -v

# 先准备镜像；再执行全量检查
docker pull python:3.12-slim
docker build --pull=false -f local_tools/Dockerfile.git -t nlp-c-git:local local_tools
docker build --pull=false -f local_tools/Dockerfile.app -t nlp-c-app:local local_tools
$env:NLP_C_DOCKER_TESTS = '1'
$env:NLP_C_GIT_TESTS = '1'
$env:NLP_C_APP_TESTS = '1'
py -3 -B -m unittest discover -s tests -p 'test_*.py' -v
```

原有全量测试包含符号链接用例，需要 Windows 开发者模式或创建符号链接的权限；新增
junction 检查不依赖符号链接特权。缺少这些前提时，应保留失败/未验收记录。
在 macOS/Linux 上那 5 项原生 Windows 用例会明确 skipped，不能把跳过计为验证通过。
实际 Windows 验收还要确认 Docker、中文路径、并发锁与超时清理；目前不承诺 SMB、
云同步目录、FAT/exFAT 或 32 位 Python 的行为。

Windows 实现依据：[CreateFileW 的共享与重解析点标志](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew)、
[msvcrt 字节范围锁](https://docs.python.org/3/library/msvcrt.html)、
[Job Object 进程归属](https://learn.microsoft.com/en-us/windows/win32/api/jobapi2/nf-jobapi2-assignprocesstojobobject)。

## 已实现工具

除 `limit` 为整数、`files` 为字符串数组外，工具参数使用字符串。
未标注可选的字段均必填，不接受额外字段。
完整 schema 由 `list_tools()` 返回；脚本工具、应用工具仅在配置各自后端时公布。
工具的 `requires_approval=False`；应用只发布本机 URL，应用主动连接受到限制。
Git 的远端发布仍通过单独的可信 A/D 审批通道，不在这些工具中。

| 工具 | 参数 | 成功结果 |
| --- | --- | --- |
| `create_file` | `path`, `text` | 新产物，文件存在时报错 |
| `read_file` | `path` | `data.text` |
| `list_files` | `prefix`；可选 `after`, `limit` | `data.entries` 和 `data.next_after`；逐层、分页查看本 Agent 目录 |
| `update_file` | `path`, `text` | 新版本产物，文件不存在时报错 |
| `delete_file` | `path` | 删除工作文件，保留产物快照 |
| `read_artifact` | `artifact_id` | `data.text`，只允许当前 Agent 拥有的产物 |
| `reuse_artifact` | `artifact_id`, `path` | 本任务的新产物副本；`data.source_artifact_id` 保留来源编号 |
| `share_artifact` | `artifact_id`, `receiver` | 接收方拥有的新产物和独立文件副本 |
| `inspect_input` | `path` | 行数、空行数、字节数、空白和大写检测 |
| `test_script` | `script`, `path`；可选 `test_file`, `files` | 实际退出码、日志、测试运行/通过/失败/错误/跳过数量 |
| `run_script` | `script`, `path`；可选 `mode`, `output`, `files` | 实际退出码、日志和指定输出的产物引用 |
| `start_app` | `app_id`, `script`；可选 `files` | 持续应用状态、本机 URL、数据保留状态 |
| `app_status` | `app_id` | 当前运行状态及最新 URL |
| `stop_app` | `app_id` | 停止服务，保留业务数据 |
| `export_app_data` | `app_id`, `path`, `output` | 从已停止的应用导出 JSON/CSV 或 SQLite 表快照为本任务产物 |

工作文件 `path` 使用相对 POSIX 路径，例如 `notes/report.md`，支持 `.md`、`.txt`、`.html`、
`.py`、`.json`、`.csv`；`export_app_data.path` 则相对应用 `/data`，允许 `.sqlite3` 转 JSON。
内容为 UTF-8；单文件大小默认最多 2 MiB，可由可信组装代码配置。
路径中的绝对路径、空段、`.`、`..`、反斜杠、控制字符及冒号被拒绝。
符号链接、硬链接、目录文件和其他特殊文件不能通过文件工具读写。

`ToolResult.task_id` 和 `action_id` 始终对应原请求。参数或文件前置条件错误返回
`failed`，权限策略拒绝返回 `denied`。遇到无法确认副作用的存储故障返回 `unknown`。
不可变快照在 SQLite 中与归属信息一起提交；工作目录中保存实际文件。

```python
from contracts import ToolRequest

request = ToolRequest(
    task_id="task-1", subtask_id="step-1", action_id="action-1",
    agent_id="writer", tool_name="create_file",
    arguments={"path": "report.md", "text": "# 分析结果\n"},
)
result = local.execute(request)
```

## 重试、并发与工作文件

同一个 `(task_id, action_id)` 绑定完整请求。重复发送相同请求返回已保存结果，
包括读取操作当时的观察值；想重新读取最新内容需要新的 `action_id`。
复用编号并更改参数、Agent 或子任务会被拒绝。

执行前先保存操作意图，中断后未确认的操作不会自动重放。`unknown` 表示 A 需要
先核查实际状态，再决定是否用新操作编号恢复。SQLite 和磁盘文件并非同一事务，
本实现不承诺断电时工作文件与数据库一起回滚，也不把这种不确定性报告为成功。

多个 C 服务实例通过 SQLite 串行化文件操作。原子文件替换避免正常更新留下半写文件。
同一 Agent 的不同任务共享其工作目录；A/B 应安排不同任务使用不同相对路径，
或避免并发修改同一路径。接口 `workspace_for(agent_id)` 没有任务参数，C 不隐式
切换“当前任务”。容器执行使用输入快照，不持有 SQLite 写锁，其他 Agent 可继续工作。
导入脚本输出前会再次核对该路径内容；若与运行开始时不同，则拒绝覆盖较新的工作。

## 连续任务：发现、读取与复用历史文件

同一场景需要 A 继续使用相同运行根目录及稳定 Agent ID；不同授权域使用独立服务目录。
`list_files` 只列出调用者自己的一个目录，不递归读入文件正文，也不受执行快照的 128 文件
限制。`prefix=""` 表示根目录；其他值如 `tasks`、`tasks/task-1`，不带尾随 `/`。
`limit` 默认 50、最大 100。每页按名称排序；将返回的 `next_after` 原样作为下一页 `after`，
直到其为 `null`。每页使用新的 action_id；重复 action_id 返回当时的结果。

目录条目为 `{"path": "tasks/task-1", "kind": "directory"}`。文件条目包含 `path`、
`kind="file"`、`size_bytes`、`media_type`、`latest_artifact_id`、`source_task_id`。
后两个字段指向最近保存的不可变快照；D 经 `write_file` 保存的快照可能没有源任务编号。
列表不显示已删除的工作文件，但已知 artifact_id 仍可经 `read_artifact` 读取。
并发修改时分页不是冻结的全目录视图；读取工作文件用 `read_file`，核查不可变版本用
`read_artifact`。存储操作为 unknown 时，不应仅凭列表认定磁盘与快照内容完全一致。

Task2 可先用 `list_files` 找到 Task1 路径，再按需读取；需要把历史成果作为 Task2 的正式
交付时，调用 `reuse_artifact(artifact_id, path="tasks/task-2/report.html")`。它只接受
本 Agent 拥有的快照，保留扩展名和原始字节，新路径不能已存在；返回新 ArtifactRef，
记录源编号并绑定本次 request.task_id。Task2 的 Finish/TaskRun 使用这个新引用，终态仍须
由 A finalize；不能直接拿 Task1 引用绕过本任务的成功工具记录。
跨 Agent 先由所有者 `share_artifact`，接收者再按交接返回的新引用读取或复用。

HTML 按 UTF-8 保存、共享、复用、脚本输出、Git 候选与交付证据处理，MIME 为 `text/html`。
C 不在宿主执行 HTML。A 的界面需要提供下载或隔离预览；当前改动不接入 UI，也不证明
幻灯片内容和翻页效果已达到任务验收标准。独立 `.css/.js` 文件尚未开放，可用单文件 HTML
内嵌样式和脚本。共享协议中的旧格式说明未改签名，新增格式按最新需求及 ToolSpec 接入。

## 执行快照范围

`script` 位于 `tasks/<key>/...` 时，默认仅打包该任务目录，保留完整相对路径，并加入明确
指定的 `path`、`test_file` 和已存在的 `output`。其他任务和未指定的 handoffs 文件不会自动
进入容器。旧式根目录脚本仍沿用整个 Agent 工作空间的快照行为。

`run_script` / `test_script` 可传 `files: ["handoffs/xxx/helper.py", ...]` 精确选择依赖；
一旦提供此字段，自动目录打包被替换，仅加入该数组及上述必需文件。`files: []` 表示只带
必需文件。数组最多 128 个不重复路径；最终合并后仍受 128 个文件、8 MiB、单文件大小、
UTF-8 和链接拒绝限制，不会因显式选择而放宽限制。依赖未列入时不能在容器内访问。
`clean` / 自定义测试支持导入脚本同目录的 Python 模块；工作目录仍是 `/workspace`，
读数据使用完整相对路径。通用 `run_command` 采用同样的脚本任务目录范围，协议没有
`files` 参数；它的跨任务依赖应先显式复制到脚本任务目录，或改用上述脚本工具。

已保存代码/文档可跨任务读取与复用。应用持续运行、URL 和业务持久数据使用独立的
[应用通道](APPLICATIONS.md)，不是 `run_script` 的隐式回写；预约/取消记录仍须 B 的
应用代码写入 DATA_DIR，C 不会从未记录的事件中自动还原业务数据。

## 脚本入口与真实测试

`run_script` 支持两种约定，均执行真正的 Python 代码：

- `mode="clean"`（默认）：从 `script` 加载 `clean(text) -> str`，读取 `path` 的 UTF-8 内容，
  将函数返回值写入 `output`，默认 `cleaned.txt`。兼容项目演示的清洗函数入口。
- `mode="cli"`：等价于在容器工作目录运行 `python script input_path output_path`。
  脚本通过 `sys.argv[1:3]` 获取输入/输出路径，默认输出为 `output.txt`；脚本自行创建输出。
  支持从当前工作目录导入辅助 Python 模块。

输出不能是本次的脚本或输入路径。只有成功退出后通过校验的指定文件会导入并生成产物。
容器对输入和其他文件的修改不回写，失败/超时也不交付半成品。
输出必须是大小受限、UTF-8 编码的普通文件，不能是符号链接、硬链接或特殊文件。

`test_script` 的 `script` 和 `path` 必须存在：

- 不提供 `test_file`：真实调用 `clean(text)`，执行四项清洗约定测试，包括空行、
  空白与大小写、空输入和本次输入。清洗约定是逐行 strip、去掉空行、转小写，
  用换行拼接并追加一个换行；空输入返回 `"\n"`。这是此兼容模式的任务标准，
  不是对任意 Python 脚本的通用正确性判断。
- 提供 `test_file`：加载该 `.py` 文件内的 `unittest.TestCase` 并执行。测试文件可正常
  导入被测模块；`script` 标明目标，但测试是否充分仍取决于提供的测试内容。
- 没有发现测试、全部跳过、未生成有效测试记录、断言失败或执行错误都返回 `failed`。
  语法检查和“脚本退出码为 0”不会单独被当成功能测试通过。
- 默认清洗测试出现断言失败时，提供 `data.fix="inspect_format"`，供现有演示经验链路参考。
  这只是该模式的排查提示，不证明所有失败都由输入格式导致。

例如运行通用 CLI 脚本：

```python
result = local.execute(ToolRequest(
    task_id="task-1", subtask_id="step-1", action_id="run-1",
    agent_id="writer", tool_name="run_script",
    arguments={"script": "main.py", "path": "input.txt", "mode": "cli", "output": "result.txt"},
))
```

脚本和测试均属于不可信内容。测试自报结果不能替代 D 使用独立课程标准核验实际产物。

## Docker 执行边界

宿主机上只启动 Docker CLI，脚本在容器内执行。输入以序列化快照传入，
**不挂载宿主机目录**，不传递宿主机环境变量、数据库、其他 Agent 文件或 Docker socket。

| 限制 | 默认值/策略 |
| --- | --- |
| 网络 | `none`，不允许联网安装依赖 |
| 身份与权限 | UID/GID 65534、丢弃全部 capabilities、禁止新增权限 |
| 根文件系统 | 只读 |
| 可写空间 | `/workspace` 32 MiB tmpfs、`/tmp` 24 MiB tmpfs |
| 内存 / swap | 内存 256 MiB，memory-swap 与内存相同 |
| CPU / 进程 | 1 CPU、最多 64 个进程/线程 |
| 输入快照 | 最多 128 个文件、合计 8 MiB；不传入 `.git`、`__pycache__` |
| 执行时间 | 默认 15 秒，可信配置可调整；默认最大 60 秒 |
| 日志 | stdout/stderr 各保留前 64 KiB；另限制容器日志文件和宿主机协议输出 |
| 文件导出 | 只允许指定输出，沿用服务配置的单文件大小限制 |

容器启动及协议处理另有最多约 10 秒的外层宽限，清理操作也有独立超时；
因此 API 总耗时不等于脚本的执行时间上限。
脚本超时后终止其进程组，并强制确认容器清理，容器内脱离进程组的子进程也不能遗留。
若 Docker 故障导致无法确认停止，则返回 `unknown` 并保留操作记录，不自动重放。
容器使用 `nlp-c-<随机编号>` 名称和 `nlp.c.sandbox=true` 标签，便于排查。

容器使用默认 seccomp 配置。它是课程项目的进程隔离方案，不承诺抵御内核/容器运行时漏洞。
Windows 宿主文件、锁和进程适配见前文；Docker 的跨平台能力不能替代 Windows 实机验收。

## 产物交接

发送方必须拥有源产物，接收方必须在服务配置中登记，且不能是发送方自己。
副本位于接收方 `handoffs/<随机编号>/<原文件名>`，返回引用中的 `name` 是准确相对路径。
接收方通过返回的 `artifact_id` 读取，或通过 `name` 操作副本。
交接不会覆盖接收方已有文件，也不会赋予接收方读取发送方原始空间的权限。
更新/删除工作文件均不改变旧快照；已交付的证据不会随之变化。

## D 的 WorkspaceAccess 对接

```python
workspace = local.workspace_for(request.agent_id)
artifact = workspace.write_file("downloads/source.txt", b"downloaded content")
# D 把 artifact 写入这次 ToolResult.artifacts，交回 A。
```

`write_file(relative_path, content)` 允许创建或覆盖当前 Agent 的工作文件，并生成新快照。
因为协议没有 `task_id`，外部写入的快照先不绑定任务；最终由可信 `TaskRun` 中的
成功工具记录支持交付绑定。`read_artifact()` 仍要求归属当前 Agent。
`run_command(("python", "script.py", ...), timeout_seconds)` 以及 `python3` 形式
会在上述容器中的文件副本执行，返回已有 `CommandResult`，不改接口字段。
它仅返回退出码、stdout、stderr 和超时标志，不隐式将容器的文件改动回写。
需要产物时使用 `run_script` 指定输出，或由 D 将所需内容交给 `write_file()`。
shell、Python `-c` / `-m`、任意宿主机程序被拒绝。Git 默认禁用，配置独立后端后接受
下面两种离线命令；额外提供可信远端配置后，才开放受限 push / ls-remote。

## 离线 Git：DockerGitRunner

模型工具接入请使用 `external = c.external_tools(d_external_tools)`，将其注入 A 原
`external_tools` 参数，并接入 [两个可信授权入口](GIT_ADAPTER.md#组装与两个可信授权入口)。
下列示例是底层可信通道，不能代替用户批准核验。适配器使用不可变 artifact 提交，
公开参数及恢复规则见 GIT_ADAPTER；不需要 D 执行独立 `git add`。

先在项目根目录显式构建镜像。构建时安装 Git 需要网络，运行时离线 Git 操作始终断网。
从上一阶段升级时需重新构建镜像，以包含只读的凭据读取程序。
镜像首次使用时解析为内容 ID，当前 runner 后续固定使用该 ID；运行不会自动构建或拉取。

```sh
docker build --pull=false -f local_tools/Dockerfile.git -t nlp-c-git:local local_tools
```

```python
import json
from local_tools import DockerGitRunner, create_services

c = create_services("runs/c", ("writer",), git_runner=DockerGitRunner())
workspace = c.local_tools.workspace_for("writer")
workspace.write_file("tasks/task-1/clean.py", b"def clean(text): return text.strip()\n")
workspace.write_file("tasks/task-1/cleaned.txt", b"alpha\nbeta\n")
result = workspace.run_command(
    ("git", "-C", "tasks/task-1", "commit", "-m", "Task output",
     "--", "clean.py", "cleaned.txt"), 20,
)
if result.exit_code == 0:
    candidate = json.loads(result.stdout)
    print(candidate["commit_id"], candidate["files"])
head = workspace.run_command(
    ("git", "-C", "tasks/task-1", "rev-parse", "--verify", "HEAD"), 20,
)
```

这是受限调用协议，不是任意 Git CLI 转发。`-C` 只能为 `tasks/<task_key>`；task_key 为
1–128 个字母、数字、下划线或短横线，首字符为字母或数字。GitToolsAdapter 对所有 task_id
统一使用 `task-` 加完整 UTF-8 SHA-256；原始底层调用自身不掌握 ToolRequest 或审批记录。

- `commit` 显式选择 1–120 个不同文件，路径相对任务目录；沿用单文件限制，总计最多
  8 MiB。提交信息为非空单行 UTF-8，最多 4096 字节。每任务最多保留 32 个候选。
- 成功的 stdout 是 JSON，含 `version=1`、完整 `commit_id`、`tree_id`、`manifest_sha256`
  和 `files`（每项含 `path/sha256/size`）。D 须解析字段，不能把整个 stdout 当成提交编号。
- 每个候选是真实的无父 Git 提交，只包含选中文件。重复的清单、字节、信息和身份配置
  复用候选；每次成功前实际读取并核验 Git 提交、树和 blob，不仅检查缓存记录。
- `HEAD` 指 C 登记的当前候选，返回完整编号及换行，不是 bare 仓库的符号 HEAD。
  每个候选在卷内保存为 `refs/candidates/<fingerprint>`。这不是源码分支的连续提交历史。
- 写入前冻结内容、清单和时间戳。离线操作中断后，`rev-parse` 可以使用这些冻结字节
  幂等恢复待完成候选，再核验结果；不会读取后来修改的工作文件。恢复完成前拒绝创建
  不同候选。这种恢复仅适用于本地对象创建，不能直接用于未来的远端推送。
- `exit_code=None` 表示结果未确认；超时同时设置 `timed_out=True`。正常返回的非零码
  表示当前操作未成功；不得从任何失败或不确定结果中提取“成功提交编号”。
- 已完成候选若对象损坏，或已初始化的卷丢失，明确报错，不静默重建。不同 Agent/任务
  使用独立卷和跨进程任务锁；卷内还有 worker 锁，防止宿主进程退出后遗留容器与恢复
  操作同时写入。执行容器期间不持有整个 SQLite 数据库的写锁。

Git 容器只挂载对应私有卷，运行可信驱动，不执行选中的脚本；非 root、只读根文件系统、
禁用 hooks，并限制内存、CPU、进程数与输出。离线操作断网，普通 Python 容器不挂载这些卷。
容器启动、Docker 准备和清理各有独立宽限/超时，API 总耗时可能超过传入的执行时限。
Git 卷标签为 `nlp.c.git=true`，容器标签为 `nlp.c.git.execution=true`。

没有独立 `add`、clone 或任意参数透传。边界与待办见 [设计与实施状态](GIT_DESIGN.md)。

## 受限 HTTPS 推送与核查

以下是可信组装配置示例，不是 Agent 工具参数。`secret_provider` 由 D/部署侧接入密钥
服务，示例地址需要换成明确授权的任务产物仓库；不能默认使用本项目源码仓库。

```python
from local_tools import DockerGitRunner, GitCredentials, GitRemote, create_services

remote = GitRemote(
    url="https://example.org/team/task-results.git",
    branch_prefix="nlp-artifacts",
    credential_provider=lambda url: GitCredentials(
        "x-access-token", secret_provider.read_git_token(url)),
)
c = create_services("runs/c", ("writer",), git_runner=DockerGitRunner(remote=remote))
target = remote.target_for("writer", "task-1")
# target 包含规范 remote_url、完整 ref 及策略信息，交给 A/D 核对。
# A 批准具体目标、完整提交编号、实际文件清单与摘要后，D 才可调用：
# workspace.run_command(("git", "-C", "tasks/task-1", "push", "--porcelain",
#                        "origin", candidate["commit_id"] + ":" + target["ref"]), 20)
# 核查只读：
# workspace.run_command(("git", "-C", "tasks/task-1", "ls-remote", "--exit-code",
#                        "origin", target["ref"]), 20)
```

`origin` 只解析到配置的规范 HTTPS URL，禁止用户信息、查询、片段和重定向。分支固定为
`refs/heads/<branch_prefix>/<agent_id 的完整 SHA-256>/<task_key>`。只允许此任务已经完成的
完整候选编号，不允许 HEAD、短编号、其他 Agent 的提交、强制/删除/镜像推送或任意目标。
候选是无父提交，普通推送不能快进覆盖另一份不同提交；查询与写入之间发生分支竞争也
会被拒绝。首次推送请求把任务绑定到所选候选，此后不能替换版本；新发布应使用新任务。

推送成功的 stdout 是 JSON，含 `version=1`、`remote_url`、`ref`、`expected_oid`、
`observed_oid`、`verified=true`。它来自推送后的精确远端引用核查，而不只是客户端日志。
重复 push 对已确认或未确认的尝试都只读核查，不自动再次发送写入。

| 状态 | 返回与后续行为 |
| --- | --- |
| 远端精确提交已确认 | push 返回 0 和成功 JSON；ls-remote 返回 0 和 `oid\tref\n` |
| 已证明写入前失败（如认证或预检冲突） | 返回 1；记录 `not_attempted`，允许 A/D 对同一固定候选明确发起重试 |
| 写入已尝试但无法确认、应答丢失或进程中断 | 返回 `exit_code=None`，超时如实标记；记录 `pending`，后续调用只查询 |
| pending 核查当前未见目标或看到不同提交 | 继续返回 None；不能因此断言此前从未写入成功，也不清除意图重推 |
| 尚无不确定写入，且查询证实引用不存在 | ls-remote 返回 2，stdout 为空；连接失败不能冒充 2 |
| 已确认目标后来变化或消失 | 返回失败，保留原确认记录，不自动恢复或覆盖远端 |

真实超时发生在请求发出之后时，远端仍可能完成写入。无法确认的尝试可能需要部署侧
进一步核查，当前接口不提供清除记录后强制重试的旁路。未推送成功的本地文件仍可交付。
`CommandResult` 没有增加字段，D 须把 None 映射为 `ToolResult.status="unknown"`。

策略冻结包括 URL、完整分支、网络和 CA 摘要。已登记发布记录不接受目标策略变化；凭据
提供器可轮换令牌，令牌不属于持久化策略。离线操作不调用提供器。联网操作将凭据通过
stdin 传入容器，在 tmpfs 中短暂保存，镜像内只读程序通过
[Git 的 GIT_ASKPASS 机制](https://git-scm.com/docs/gitcredentials) 读取；不传入命令行、
环境变量值、SQLite、Git 卷或日志。服务不返回原始远端错误正文，避免认证信息混入日志。

传输使用干净的临时 bare 仓库，借用已核验对象，不继承持久仓库的 URL 重写或代理配置。
TLS 证书与主机名校验保持开启，可由可信部署提供 `ca_certificate` PEM；没有关闭校验选项。
联网容器默认使用 bridge，也可配置命名网络；拒绝 host 网络。固定 URL 与禁止重定向
属于应用限制，不等同于网络层单域名出口策略。测试使用不开放宿主机端口的内部 Docker
网络及临时 HTTPS bare 仓库，实际走与生产相同的认证、TLS 和 Git 传输路径，没有 file:// 后门。

**A 负责真实用户认证**：底层 run_command 没有 action_id 或批准凭据。新增 GitToolsAdapter
在 ToolRequest 层保存和核对完整目标、清单及批准记录；必须由 A 接入 prepare_approval/
record_reply，原始 workspace 不应暴露给模型。实际适配器和接入测试见 GIT_ADAPTER，
`tests/test_git_remote.py` 原测试适配器仅用于旧后端测试。

## A / 组装入口必须显式登记最终交付

现有 `LocalTools` 协议没有交付登记方法。具体实现增加以下可信应用入口：

```python
run = workflow.get_run(task_id)
local.publish_run(run)
# 登记成功后供 D 使用：
content = local.read_evidence(run.task_id, run.artifacts[0].artifact_id)
```

`publish_run` 不是 Agent 工具，也不能接收未经认证的模型 JSON。
它要求任务结束，核验任务/操作编号、执行者对应的子任务、产物归属与成功工具记录。
本地工具记录还必须与 C 的持久化执行记录一致。
外部工具的记录由可信 A 提供；C 无法独立证明某个外部下载或推送真正发生。
只有 `run.artifacts` 中的最终产物可作为证据读取，中间文件不会自动公开。
同一任务可以重复登记相同产物集合，但不能替换已登记集合。
其他任务的快照不能直接冒充本任务产物，需要显式生成本任务的新副本。

此入口没有修改 `Protocol`，因此 A 的组装层应保留 `FileLocalTools` 具体实例或
注入其登记回调。原演示的 `publish(task_id, artifacts)` 不可直接调用到此实现。
当前 UI 还依赖 `DemoMemory.entries` 等模拟实现细节；`PersistentMemory` 不暴露所有 Agent 的
全量 entries 字典，因此不能只替换 `build_demo()`
就认为全界面已接入真实服务。本阶段没有修改 A/B/D 或界面。

## 独立记忆：PersistentMemory

实现已有 `MemoryService.recall(agent_id, goal)` 与 `learn(outcome)`，不修改协议或
`MemoryEntry`、`MemoryUpdate`、`AgentOutcome` 的字段。仅使用标准库，不额外调用模型 API。

```python
from local_tools import PersistentMemory

memory = PersistentMemory(
    root="runs/c",  # 可以与 FileLocalTools 共用存储根目录
    agent_ids=("coordinator", "researcher", "writer"),
    max_results=5,
)

# A 在构造 AgentContext 前检索：
memories = memory.recall(agent_id="writer", goal="清洗另一份文本")
# A 在任务结束后，提供已过滤到该 Agent 的真实执行证据：
# update = memory.learn(outcome)
```

### 学习依据

`learn()` 仅接受终态任务，验证任务、Agent、操作编号、对应子任务及执行状态。
Agent 自己执行的工具记录才可用于学习。可见的委派子任务允许出现在上下文中，
但不会把其他 Agent 的执行记成自己的经验。

从 A 提供的工具记录顺序中提取下列受控观察：

- **成功记录**：某工具返回 succeeded；不会据此声称整个任务完成。
- **失败记录**：区分有明确超时标志的执行、执行前校验失败和普通 failed。
- **重试记录**：同一子任务、同一工具、同一资源先失败后成功。脚本路径、输入路径、
  指定测试文件等用于区分目标，不把测试另一个脚本或换一套测试视为修复原失败。
- **检查输入后修复**：只有实际观察到同一脚本测试失败 → 检查同一输入成功 →
  修改该脚本成功 → 同一目标测试通过，才形成“先检查输入格式”的建议。
  这种记录描述执行顺序，不证明某项改动是唯一失败原因。

`denied` 和 `unknown` 不作为工具故障学习；仅有摘要、`fix` 提示或取回的记忆编号，
不足以证明经验有效。无足够证据时返回空 `changed_memory_ids`。
部分完成或失败的任务仍可保存其中真实成功的局部执行记录。

记忆文本由固定模板生成，不复制原始 stdout/stderr、错误正文或模型总结，避免把日志里的
任意指令变成长期建议。持久化的检索词来自任务/子任务目标，仍属于用户任务数据。
记忆只作为带来源的参考上下文，不应覆盖系统规则或授权要求。A/B 负责最终决策，
D 仍需独立核验实际产物。

### 隔离、去重与追溯

数据库先按 `agent_id` 过滤再检索。未知 Agent、混入其他 Agent 的工具记录、
不存在或属于其他 Agent 的 recalled memory ID 均被拒绝。身份仍需由可信 A 绑定，
不能把模型提供的任意 `agent_id` 当成认证身份。

同一 `(agent_id, task_id)` 的相同完整结果重复提交会返回原 `MemoryUpdate`，不重复计数。
同一任务提交不同证据会报错，避免静默覆盖；A 应仅在最终记录固定后调用。
相同主题词与规则的新任务会复用原 memory ID，增加该任务的证据记录。
`MemoryEntry.source_task_id` 保留最初来源；所有支持任务和动作编号保存在
`memory_evidence` 中。`changed_memory_ids` 同时包括新增经验和增加了来源证据的经验。
仅仅被取回不会增加可信度，也不会被当作导致任务成功的证据。

### 检索规则与边界

对目标进行 Unicode NFKC 规范化和大小写归一化，提取英文词和中文相邻双字词，
去掉部分通用词。优先使用执行子任务的目标；目标为空时才回退到总体任务目标。
通过倒排词表筛选同 Agent 的候选，再按词项重合的归一化分数排序；相同相关性时，
有完整修复序列的观察优先于普通失败/成功记录。返回数量默认最多 5 条，可配置 1–20 条。
空目标、只有通用词或没有足够词项重合时返回空元组。

这是可解释的关键词检索，不是向量语义检索，不保证同义改写、跨语言查询都能命中。
单个目标最多 8192 字符和 512 个有效检索词；单次学习最多 1000 个子任务和 10000 条工具记录。
经验目前不自动过期、不推断普遍成功率；新旧观察均保留来源，不把一条历史记录当成永恒规则。

### 持久化与故障

与文件服务共用 `state.sqlite3`，新增 memories、memory_terms、memory_evidence、memory_learning 表。
存储版本支持从 1/2/3/4/5 事务性升级到 6（2 加入记忆，3 加入 Git 状态，4 加入发布记录，
5 加入应用登记，6 加入 Git 适配候选与批准记录），保留已有文件快照、
操作记录和交付记录；新旧版本 C 代码
不应同时操作已经升级的目录。学习与索引写入同一事务，多实例重复提交不会重复插入。
SQLite 运行错误转换为 `OSError`，符合 A 现有的记忆异常处理方式，便于单独记录
`TaskRun.memory_errors`，而不把已交付文件判成无效。

## 存储布局及限制

```text
runs/c/
├── state.sqlite3                # 快照、执行/交付、记忆、Git 与应用资源登记
├── git-locks/                   # 启用 Git 时的跨进程任务锁
├── git-adapter-locks/           # GitToolsAdapter 请求与授权执行锁
├── app-locks/                   # 启用应用时的跨进程生命周期锁
└── workspaces/
    └── <agent_id 的 SHA-256>/   # 真实可修改文件
```

相较初始设计，快照内容与索引统一放入 SQLite，避免单独快照文件与索引失配。
`runs/` 已在项目 `.gitignore` 中。存储根目录、数据库和服务对象属于可信应用侧；
Python 容器仅取得当前 Agent 的文件副本，不挂载宿主机目录；Git 容器另挂载任务专用卷。
真实 Git 对象保存在 Docker 卷内，不在源码目录的 `.git` 中。备份 Git 运行状态需同时
保存 SQLite 和登记的 Docker 卷；不要只删其中一端。测试仅清理本次创建的临时卷。
应用数据另在自己的 Docker 卷中，启动、停止、重启和备份要求见 APPLICATIONS.md。
本实现不对同一操作系统账号直接篡改运行目录提供防护。
快照和执行记录目前保留，不自动回收；大规模长期运行的配额/归档策略尚未实现。

## 验证

在项目根目录运行：

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py' -v
python3 -B -m demo.checks
```

默认跳过需要 Docker 的真实集成测试。确认 Docker 和镜像就绪后显式运行：

```sh
NLP_C_DOCKER_TESTS=1 python3 -B -m unittest discover -s tests -p 'test_docker_integration.py' -v

# 先构建 Git 镜像，再运行离线及内部 HTTPS Git 测试
NLP_C_GIT_TESTS=1 python3 -B -m unittest discover -s tests -p 'test_git_*.py' -v

# 先构建应用镜像，再运行持续应用与预约数据测试
NLP_C_APP_TESTS=1 python3 -B -m unittest discover -s tests -p 'test_app_integration.py' -v

# 所有检查，包括脚本、Git/HTTPS、持续应用和 C 联调
NLP_C_DOCKER_TESTS=1 NLP_C_GIT_TESTS=1 NLP_C_APP_TESTS=1 python3 -B -m unittest discover -s tests -p 'test_*.py' -v
```

显式开启后，缺少 Docker/镜像会令测试失败，不会被当成跳过或成功。
真实 Docker 测试覆盖脚本失败/成功、通用 CLI、unittest、无测试/全部跳过、
返回码、超时与子进程清理、网络和宿主机隔离、资源配置、链接输出、日志和文件大小限制。
宿主机单元测试另外覆盖并发工作、输出冲突、后端缺失及无法确认清理的分支。
记忆测试覆盖隔离、重启、相似任务检索、重复/并发学习、错误证据拒绝、原始日志不入记忆、
旧数据库迁移以及现有 Workflow 的第二次任务经验复用。
真实 Docker 测试还覆盖：实际失败测试 → 检查输入 → 修改代码 → 实际测试通过 →
持久化经验 → 重建服务后取回经验 → 新任务一次通过实际测试。
这些测试中的决策消费方是确定性测试逻辑或 DemoAgents；真实 B 模型如何利用经验仍需联调。

测试覆盖实际文件、路径和链接越权、跨 Agent 隔离、独立副本、证据权限、重启恢复、
重复操作、存储错误和并发创建。联调用现有 DemoWorkflow/DemoAgents/DemoExternalTools
运行安装对比任务，将 C 替换为真实文件服务，并由现有 DemoEvaluator 验证产物。
此联调的模型、搜索和 D Git 工具仍是模拟的，不代表真实模型和远端发布已经完成。
独立的 Git 测试实际检查对象、文件清单、无父历史、跨 Agent/任务隔离、重复与并发请求、
卷持久化、丢失应答/容器中断后的冻结内容恢复、损坏拒绝、网络/宿主机隔离及 hooks 禁用。
远端测试覆盖真实认证推送、固定旧候选、重复核查、已有/竞争分支、远端漂移、断连和真实
超时、凭据/TLS/重定向限制，以及原 DemoWorkflow 的批准、拒绝与重复答复处理。
旧远端测试中 A/B 仍为演示实现、D 为测试适配器。新增 test_git_adapter_integration.py
验证本次实际 C 适配器，并可设置 NLP_C_D_BRANCH_TESTS=1 加载本地固定 dev-d 提交验证委托。
第 4 阶段全部开关启用后共 198 项：193 通过、5 项 Windows 原生跳过、无失败；正式模型、
UI 与部署的联调不由这些测试代替，复现步骤见 GIT_ADAPTER。

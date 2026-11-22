# C：生成应用运行与持久数据交接

本通道用于本机课程演示中的持续 Python HTTP 应用，独立于限时 `run_script`。
公共 LocalTools / WorkspaceAccess / MemoryService 协议不变；A 显式配置后，B 才能从
ToolSpec 发现应用工具。C 提供运行、隔离、持久卷和导出；B 负责生成正确业务代码，
A 负责场景、身份和界面接入，D 负责业务功能评测。

## 环境与启用

要求本机 Docker 的 Linux 容器，以及 x86_64 或 aarch64 容器架构。仅支持本地 Unix socket
或 Windows named pipe，不支持远程 Docker daemon。宿主 Python 目标为 3.10+，容器
使用 Dockerfile 固定的 Python 3.12 基础镜像。Windows 原生宿主仍待目标机器验收。

```sh
docker build --pull=false -f local_tools/Dockerfile.app -t nlp-c-app:local local_tools
```

构建需要基础镜像已在本机；运行时不拉取镜像、不安装依赖。默认镜像只有 Python 标准库。
如 B 使用额外框架，部署侧须预先构建保留可信 worker 的镜像并测试兼容性，不能让 Agent
通过工具指定镜像、挂载宿主目录、开放网络或安装任意依赖。

```python
from local_tools import create_services, DockerRunner, DockerAppRunner

c = create_services(
    "runs/scenario-1", ("coordinator", "writer", "researcher"),
    runner=DockerRunner(),
    app_runner=DockerAppRunner(),
)
```

同一场景 Task1/Task2 保持运行根目录、Agent ID 和 app_id；不同授权域使用独立 C 根目录。
`DockerAppRunner` 默认每 Agent 最多 4 个持久应用，包含已停止但保留数据的应用；部署侧
可配置 1–16 个。达到上限时复用已有 app_id，不自动删除用户数据腾位置。

## B 生成应用时必须遵守的约定

- `script` 是工作空间中的 `.py` 文件，推荐 `tasks/<task_id>/app.py`。
- 应用监听 `0.0.0.0:int(os.environ["PORT"])`，固定容器端口 8080；根路径 `/` 返回 HTTP
  2xx，C 以此确认就绪。`NLP_APP_PORT` 同样可用。应用自行提供 HTML/API；C 不生成业务页面。
- 持久数据写入 `os.environ["DATA_DIR"]`（也提供 `NLP_APP_DATA_DIR`），值为 `/data`。
  `/workspace`、`/tmp` 都是临时目录，重建后内容不保留。代码从冻结副本恢复。
- 预约操作应使用事务提交；取消应更新状态并追加事件记录，不能直接删掉历史预约。
  SQLite 建议使用事务；JSON/CSV 建议临时文件加原子替换。C 保留真实写入的数据，但不能
  自动补出 B 没有记录的业务事件。
- 应用仅提供入站 HTTP 服务；不支持主动 HTTP 调用、DNS、UDP、邮件、外部数据库或
  本地其他服务连接。第三方框架若依赖这些能力，应调整设计并由团队单独确认。
- 工作目录为 `/workspace`，文件路径保留任务前缀。默认冻结脚本所在任务目录；`files`
  数组可明确选择完整依赖（替换自动目录范围），脚本本身必带。上限仍为 128 文件/8 MiB，
  单个文件仍受 C 配置限制，链接与特殊文件被拒绝。

`tests/app_fixture.py` 的预约与看板代码用于真实验收，展示 SQLite 保留预约/取消事件和
从导出记录生成看板的约定；它不是自动接入正式界面的产品实现。

## 工具与生命周期

| 工具 | 必填参数 | 可选参数 | 成功结果 |
| --- | --- | --- | --- |
| `start_app` | `app_id`, `script` | `files` 路径数组 | `state=running`、`url`、`data_retained`、`source_task_id` |
| `app_status` | `app_id` | 无 | 当前状态、URL 或 null、数据卷是否仍存在、退出码（如有） |
| `stop_app` | `app_id` | 无 | `state=stopped`、`url=null`，保留数据与代码 |
| `export_app_data` | `app_id`, `path`, `output` | 无 | 本任务拥有的新 ArtifactRef 和源应用/路径 |

`app_id` 为 1–64 位字母、数字、下划线或短横线，首位是字母或数字。它属于调用 Agent，
不是跨 Agent 的访问凭据。其他 Agent 不能直接查看、停止或导出该应用。
`source_task_id` 表示最近一次 start_app 请求所属的任务，不是数据库内每条业务记录的来源。

启动默认最多等待 15 秒，可信配置可选 1–60 秒。只有根页面确实返回 2xx 才返回运行 URL；
未就绪会停止应用、保留数据并返回失败及限长日志。容器进程持续运行，不受普通脚本的
执行超时约束。退出后由 Docker 的 `unless-stopped` 策略管理；C 主进程退出不主动清理应用。
调用 `stop_app` 后不会自动重新启动，必须再次调用 `start_app`。

相同 app_id、相同冻结代码再次启动会复用现有运行实例。修改代码后须先停止再启动，
新代码仍使用原数据卷。C 按应用记录固定镜像内容 ID，不随镜像标签更新切换旧应用镜像。
停止或重建服务容器都不删除持久卷；如已登记的数据卷丢失，C 拒绝用空卷替代历史数据。

启动结果中的 URL 是 `http://127.0.0.1:<自动端口>/`，只能在 Docker 所在机器访问；容器
重建后端口可能变化，A 展示前调用 `app_status` 获取最新地址。URL 在 ToolResult.data 中，
不是 ArtifactRef；A/B 应在最终说明和应用链接控件中使用，不能伪造文件产物引用。
这是本机单用户演示入口，没有通用 HTTP 用户认证；多用户/公网部署不属于本阶段。

所有工具沿用 action 幂等日志：同一 action_id 返回当时结果，不重新启动或停止。
查询当前状态必须使用新的 action_id。Docker 回复中断等情况返回 unknown；先查询
`app_status` 核查，不能直接假定失败并重复副作用。服务重建后使用同一根目录可恢复管理。
`app_status.state` 可能为 running、starting、restarting、created、exited、dead 或 missing；
只有 running 返回可用 URL，stop_app 的成功结果统一为 stopped。界面应据此显示状态。

## Task1 到 Task2 的数据流

示意工具参数如下；每次实际调用仍需 A 提供真实 task_id/subtask_id/action_id/agent_id。

```json
{"tool_name":"start_app","arguments":{"app_id":"meeting-rooms","script":"tasks/task-1/app.py"}}
```

用户在 URL 中预约、取消后，先显式停止应用以取得一致快照，再导出：

```json
{"tool_name":"stop_app","arguments":{"app_id":"meeting-rooms"}}
{"tool_name":"export_app_data","arguments":{"app_id":"meeting-rooms","path":"bookings.sqlite3","output":"tasks/task-2/bookings.json"}}
```

导出路径相对 `/data`，只接受 `.json`、`.csv` 和 `.sqlite3`：

- JSON/CSV 保留原 UTF-8 字节，output 后缀保持一致；JSON 必须可解析。
- SQLite 转为 `.json`，使用只读事务导出非系统表，格式为
  `{"format":"sqlite-tables-v1","tables":{"bookings":{"columns":[...],"rows":[...]}}}`。
  BLOB 值表示为 `{"base64":"..."}`。最多 32 张表、每表 10000 行，仍受导出总大小限制；
  超限明确失败，不截断记录。视图不执行，系统表不导出，不加载扩展。
- 应用必须已停止（包括不在重启中）；导出期间同 Agent 的生命周期操作串行，数据不会被
  新启动的应用同时修改。输出最大为单文件限制（默认 2 MiB），且 output 不得已存在。
- 导出在独立断网容器中读取本应用的只读数据卷，拒绝越界路径、符号链接、硬链接及特殊文件。

Task2 的工具请求获得自己的新产物，按既有 finalize/read_evidence 规则交付；要交给其他
Agent，先由所有者调用 share_artifact。B 可读取 `tasks/task-2/bookings.json` 生成看板，
再启动另一个 app_id；或者停止后用原 app_id 更新代码，直接复用原业务数据库。
需要恢复原预约服务时再次 start_app，数据保持不变。当前导出为明确时间点的快照，
不是两个运行应用之间的实时数据同步。

## 隔离、容量与运维边界

应用和辅助进程使用非 root 用户、只读根文件系统、移除 capabilities、no-new-privileges，
CPU/内存/进程数有限，宿主目录与 Docker socket 不挂载。每个应用独立的代码卷、数据卷
和 Docker 网络都有随机身份与标签；操作前核对归属和关键配置。

代码由镜像内只读 worker 启动，先叠加 Linux seccomp 过滤器：仅建立 IPv4/IPv6 TCP socket，
允许监听、接受请求及回复；拒绝主动 connect、带目的地址的 sendto、sendmsg/sendmmsg 和
io_uring 通道，子进程继承限制。架构或过滤器不可用时不执行生成代码。浏览器渲染的页面
不受容器系统调用策略控制，页面资源和浏览器行为仍需应用/界面侧按要求处理。

默认内存 256 MiB、1 CPU、64 进程、单文件 16 MiB；运行数据巡检限制为 64 MiB、1024
条目、32 层目录，不允许链接或特殊文件。巡检每 0.5 秒执行，发现异常会停止本次应用进程。
**这是巡检上限，不是底层磁盘硬配额**，短时写入可能超出；生产磁盘配额、备份和保留期限
由部署侧管理。Docker 日志滚动限制为 2 个约 1 MiB 文件。

C 不自动删除业务数据，工具中没有 purge。需要清理真实应用时，由可信运维人员明确确认
目标应用后清理对应容器、网络、代码卷和数据卷；不可用全局 volume prune 代替精确清理。
本阶段未提供删除登记或回收配额接口，保留的登记仍占用应用数量额度。
备份须同时包含 C 元数据目录与相应 Docker 数据卷，不能只备份 SQLite 元数据文件。
运行数据、Docker 卷和应用业务记录不得作为本项目源码一起上传。

实现依据：[Docker 持久卷](https://docs.docker.com/engine/storage/volumes/)、
[Docker 端口发布](https://docs.docker.com/engine/network/port-publishing/)、
[Linux seccomp 过滤器](https://docs.kernel.org/userspace-api/seccomp_filter.html)、
[x86_64 系统调用表](https://github.com/torvalds/linux/blob/master/arch/x86/entry/syscalls/syscall_64.tbl)、
[通用系统调用表](https://github.com/torvalds/linux/blob/master/include/uapi/asm-generic/unistd.h)。

## 验证

```sh
NLP_C_APP_TESTS=1 python3 -B -m unittest discover -s tests -p 'test_app_integration.py' -v
python3 -B -m unittest discover -s tests -p 'test_apps.py' -v
NLP_C_DOCKER_TESTS=1 NLP_C_GIT_TESTS=1 NLP_C_APP_TESTS=1 python3 -B -m unittest discover -s tests -p 'test_*.py' -q
```

PowerShell 先设置 `$env:NLP_C_APP_TESTS='1'`，再执行 `py -3 -B -m unittest ...`；其余
Docker/Git 开关同理。开启应用测试后，缺少 Docker 或镜像会失败，不被当作验收通过。
测试只启动临时本机服务，清理自身创建的资源；不会访问 GitHub 或用户生产数据。

本轮实际环境为 macOS / Python 3.14.3 和 Linux arm64 容器。完整回归 182 项，177 项
通过、5 项 Windows 原生文件测试跳过；应用测试资源清理后，带应用标签的容器、卷和
网络均为 0。Linux x86_64 的应用过滤分支及 Windows 宿主仍须在目标机器复验。

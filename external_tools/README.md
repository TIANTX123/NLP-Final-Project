> 2026-11-20整合说明：本文保留分支交付时的记录，当前正式入口与支持范围以根目录RUNNING.md为准。
> Integration note: this branch handoff document is historical; see RUNNING.md for the current production entry and supported capabilities.

# 外部工具模块说明（成员 D）

> **具体实现类为 `RealExternalTools`**——本目录的 `ExternalTools` 只是 `typing.Protocol` 接口本体（方法体为 `...`）。装配方（`workflow/engine.py:create_workflow(...)` 与引擎调度）必须传入 `external_tools/service.py:RealExternalTools()` 的**实例**；误传 Protocol 类本身，运行期只会得到空方法。契约文档（`Interfaces.md`、`Function_Interface.md`）以接口名指称，未写明具体类名，装配时认准 `RealExternalTools`。

职责：联网搜索、数据获取与 Git 操作。调用链：`workflow/engine.py:Workflow.run_until_blocked(...)` 先经 `local_tools/workspace.py:LocalTools.workspace_for(agent_id)` 取得沙箱，再以 `(request, workspace)` 调用 `execute(...)`；`list_tools()` 在引擎初始化时被收集。

## 工具目录

`list_tools()` 声明四个工具。`input_schema` 全部为字符串参数且 `required ⊆ properties`，与引擎参数校验（`demo/workflow.py` 的 `_valid_arguments` 形状）兼容；`git_push` 必须授权（HITL，引擎在执行前生成绑定 `action_id` 的 `HumanRequest`）。

| 工具 | 必填参数 | 可选参数 | 授权 | 返回 `data` 键 |
| --- | --- | --- | --- | --- |
| `search` | `query` | — | 否 | `provider`、`primary`、`backup`、`results`、`attempts` |
| `download` | `source` | `filename`、`backup_url` | 否 | `via`、`source`、`title`、`bytes`、`attempts` |
| `git_commit` | `artifact_id`、`message` | `path` | 否 | `commit_id` |
| `git_push` | `target`、`commit_id` | — | **是** | `remote`、`commit_id`、`confirmed`、`output` |

容错模式对齐 demo：`search` 按 DeepSeek Search API → `ddgs` → Wikipedia 依次回退；`download` 按 DeepSeek Fetch API（Markdown，存 `.md`）→ 直连 GET（存 `.txt`）回退，再按可选 `backup_url` 回退；全部失败时错误汇总写入 `ToolResult.error`。

## 环境说明（复现环境）

> 作者开发机的环境（conda 环境名、密钥注入方式、shell 配置、本地路径等）均为本机专属，不在此记录、也不构成复现前提；请完全按本节从零搭建。

1. Python **3.10**（实测 `3.10.22`；代码使用 PEP 604 类型语法，最低 3.10）。
2. 第三方依赖仅两个，版本固定为自检通过的组合：

   ```bash
   pip install streamlit==1.65.0 ddgs==9.16.1
   ```

   - `streamlit==1.65.0`：界面侧（成员 A）需要；本模块测试不直接使用，但项目基础环境包含它。
   - `ddgs==9.16.1`：`search` 的二级回退来源。
   - 其余只用标准库（`urllib`、`json`、`re`、`os`），无其他第三方依赖。
3. 申请 DeepSeek API key 并注入环境变量：`export DEEPSEEK_API_KEY=<你的key>`。key 只从环境变量读取，绝不提交仓库。
4. 未配置 key 也可运行：`search` 自动回退 `ddgs` → Wikipedia；`download` 自动回退直连 GET。受限网络下 Wikipedia 可能不可达，回退链按「来源失败继续下一来源」处理。
5. 运行命令统一用占位环境名：`conda run -n <你的环境名> python -m external_tools.test_service`；不用 conda 时，任意 Python 3.10 环境直接 `python -m external_tools.test_service` 等价。
6. 自检通过的版本组合：Python `3.10.22` + `streamlit==1.65.0` + `ddgs==9.16.1`（2026-11-15）。

## 运行自检

| 命令 | 网络 | 说明 |
| --- | --- | --- |
| `python -m external_tools.test_service` | 离线 | 14 项：工具目录与授权标记、分发与未知工具、搜索回退顺序、下载落盘通道、git 序列与错误映射（搜索来源与下载通道用注入的假实现，不发网络请求） |
| `python -m external_tools.live_check` | 联网 | 真实冒烟 search → download → write_file；先 `export DEEPSEEK_API_KEY=<你的key>`，脚本只输出 present/absent，绝不输出明文 |

两个文件同时兼容 pytest 收集。

## D→C 沙箱命令契约

Git 一律经 `local_tools/workspace.py:WorkspaceAccess.run_command(argv, timeout_seconds)` 执行，不引入 gitpython。C 实现沙箱时需支持以下 argv，且**命令工作目录 = 该 Agent 沙箱根**、沙箱根已 `git init` 并预配 `user.name` / `user.email`（由 C/A 负责初始化）：

| argv | 超时 |
| --- | --- |
| `("git", "add", "-A")` 或 `("git", "add", "--", <沙箱内相对路径>)` | 10s |
| `("git", "commit", "-m", <message>)` | 30s |
| `("git", "rev-parse", "HEAD")` | 10s |
| `("git", "push", <target>, <commit_id>)` | 60s |

错误映射：`exit_code != 0` → `failed`，`error` 取 `stderr`（缺省用 stdout）；`timed_out` → `failed`「命令超时：…」。

## 与 demo 的对齐关系

工具名、调用时序与主/备回退对齐 `demo/services.py:DemoExternalTools`；差异是参数 schema 真实化（`query` / `source` / `filename` / `backup_url` / `message` / `path` / `target` / `commit_id`）。B 编写 agent 决策时以本表为准，不要沿用 demo 的 `platform` / 固定 `source` 值。

## 密钥安全

`DEEPSEEK_API_KEY` 只从环境变量读取，仅用于 Authorization 请求头；严禁提交仓库、打印、写日志或拼进错误消息。自检与冒烟脚本只做存在性判断（输出 present/absent）。

---

# External Tools Module Guide (Member D)

> **The concrete class is `RealExternalTools`** — `ExternalTools` in this directory is only a `typing.Protocol` interface (method bodies are `...`). Assemblers (`workflow/engine.py:create_workflow(...)` and the engine dispatch) must pass an **instance of `external_tools/service.py:RealExternalTools()`**; passing the Protocol class itself yields empty `...` methods at runtime. The contract docs (`Interfaces.md`, `Function_Interface.md`) refer to interface names only — wire up `RealExternalTools`.

Scope: web search, data retrieval, and Git operations. Call chain: `workflow/engine.py:Workflow.run_until_blocked(...)` first obtains a sandbox via `local_tools/workspace.py:LocalTools.workspace_for(agent_id)`, then calls `execute(request, workspace)`; `list_tools()` is collected once at engine initialization.

## Tool catalog

`list_tools()` declares four tools. Every `input_schema` uses string-only parameters with `required ⊆ properties`, matching the engine's argument validation (the `_valid_arguments` shape in `demo/workflow.py`); `git_push` requires approval (HITL — the engine raises a `HumanRequest` bound to `action_id` before execution).

| Tool | Required args | Optional args | Approval | Result `data` keys |
| --- | --- | --- | --- | --- |
| `search` | `query` | — | no | `provider`, `primary`, `backup`, `results`, `attempts` |
| `download` | `source` | `filename`, `backup_url` | no | `via`, `source`, `title`, `bytes`, `attempts` |
| `git_commit` | `artifact_id`, `message` | `path` | no | `commit_id` |
| `git_push` | `target`, `commit_id` | — | **yes** | `remote`, `commit_id`, `confirmed`, `output` |

Failure handling mirrors the demo: `search` falls back DeepSeek Search API → `ddgs` → Wikipedia; `download` falls back DeepSeek Fetch API (Markdown, saved as `.md`) → direct GET (saved as `.txt`), then the optional `backup_url`; when everything fails, the collected errors go into `ToolResult.error`.

## Environment (reproduction)

> The author's development machine setup (conda env name, key injection method, shell config, local paths) is machine-specific and intentionally not documented here; it is not a prerequisite for reproduction. Build from scratch exactly as described in this section.

1. Python **3.10** (verified on `3.10.22`; the code uses PEP 604 type syntax, so 3.10 is the floor).
2. Only two third-party dependencies, pinned to the combination the self-checks passed with:

   ```bash
   pip install streamlit==1.65.0 ddgs==9.16.1
   ```

   - `streamlit==1.65.0`: needed by the UI side (member A); not used by this module's tests directly, but part of the project's base environment.
   - `ddgs==9.16.1`: the second fallback source for `search`.
   - Everything else is standard library only (`urllib`, `json`, `re`, `os`) — no further dependencies.
3. Apply for a DeepSeek API key and inject it as an environment variable: `export DEEPSEEK_API_KEY=<your key>`. The key is only read from the environment and never committed.
4. Running without a key also works: `search` falls back to `ddgs` → Wikipedia; `download` falls back to a direct GET. On restricted networks Wikipedia may be unreachable — the fallback chain moves to the next source on failure.
5. Commands use a placeholder env name: `conda run -n <your env name> python -m external_tools.test_service`; without conda, any Python 3.10 environment is equivalent via plain `python -m external_tools.test_service`.
6. Verified version combination: Python `3.10.22` + `streamlit==1.65.0` + `ddgs==9.16.1` (2026-11-15).

## Self-checks

| Command | Network | Coverage |
| --- | --- | --- |
| `python -m external_tools.test_service` | offline | 14 checks: tool catalog and approval flags, dispatch and unknown tools, search fallback order, download write path, git sequences and error mapping (search sources and download channels are injected fakes — no network) |
| `python -m external_tools.live_check` | online | real smoke search → download → write_file; run `export DEEPSEEK_API_KEY=<your key>` first; the script only prints present/absent, never the secret |

Both files are also collectable by pytest.

## D→C sandbox command contract

Git always goes through `local_tools/workspace.py:WorkspaceAccess.run_command(argv, timeout_seconds)` — no gitpython. C's sandbox implementation must support the following argv sequences, with the **working directory set to the agent's sandbox root**, which must be a `git init`-ed repo with `user.name` / `user.email` preconfigured (initialized by C/A):

| argv | Timeout |
| --- | --- |
| `("git", "add", "-A")` or `("git", "add", "--", <relative path in sandbox>)` | 10s |
| `("git", "commit", "-m", <message>)` | 30s |
| `("git", "rev-parse", "HEAD")` | 10s |
| `("git", "push", <target>, <commit_id>)` | 60s |

Error mapping: `exit_code != 0` → `failed` with `error` from `stderr` (stdout as fallback); `timed_out` → `failed` with "命令超时：…".

## Alignment with the demo

Tool names, call sequencing, and primary/backup fallback align with `demo/services.py:DemoExternalTools`; the difference is the materialized argument schemas (`query` / `source` / `filename` / `backup_url` / `message` / `path` / `target` / `commit_id`). Member B should write agent decisions against this table, not the demo's `platform` / fixed `source` values.

## Key safety

`DEEPSEEK_API_KEY` is only read from the environment and used solely in the Authorization header; never commit, print, log, or embed it in error messages. The self-checks and the live smoke only test presence (printing present/absent).

> 2026-11-20整合说明：本文保留分支交付时的记录，当前正式入口与支持范围以根目录RUNNING.md为准。
> Integration note: this branch handoff document is historical; see RUNNING.md for the current production entry and supported capabilities.

# 外部工具模块说明（成员 D）

> **具体实现类为 `RealExternalTools`**——本目录的 `ExternalTools` 只是 `typing.Protocol` 接口本体（方法体为 `...`）。装配方必须传入 `external_tools/service.py:RealExternalTools()` 的**实例**（经 C 的适配器包裹，见下文「Git 与装配」）；误传 Protocol 类本身，运行期只会得到空方法。契约文档（`Interfaces.md`、`Function_Interface.md`）以接口名指称，未写明具体类名，装配时认准 `RealExternalTools`。

职责：联网搜索与数据获取。Git 全部由 C 提供。调用链：`workflow/engine.py:Workflow.run_until_blocked(...)` 先经 `local_tools/workspace.py:LocalTools.workspace_for(agent_id)` 取得沙箱，再以 `(request, workspace)` 调用 `execute(...)`；`list_tools()` 在引擎初始化时被收集。

## 工具目录

`list_tools()` 声明两个工具。`input_schema` 全部为字符串参数且 `required ⊆ properties`，与引擎参数校验（`demo/workflow.py` 的 `_valid_arguments` 形状）兼容；两个工具都不需要授权（HITL 授权仅存在于 C 适配器提供的 Git 工具上）。

| 工具 | 必填参数 | 可选参数 | 授权 | 返回 `data` 键 |
| --- | --- | --- | --- | --- |
| `search` | `query` | — | 否 | `provider`、`primary`、`backup`、`results`、`attempts` |
| `download` | `source` | `filename`、`backup_url` | 否 | `via`、`source`、`title`、`bytes`、`attempts` |

容错模式对齐 demo：`search` 按 SerpAPI → DeepSeek Search API → `ddgs` → Wikipedia 依次回退；`download` 按 DeepSeek Fetch API（Markdown，存 `.md`）→ 直连 GET（存 `.txt`）回退，再按可选 `backup_url` 回退；全部失败时错误汇总写入 `ToolResult.error`。

**下载访问范围**：仅接受公网 http(s) 地址——拒绝 `file://` 等其他协议、回环/本机/链路本地/私网地址（含域名解析出的 IP），域名解析失败一律拒绝；重定向逐跳复检目标并限制跳数；DeepSeek Fetch 通道同样先做 URL 预检。被拒来源记入 `attempts`（`via="blocked"`）后继续尝试下一来源。

## 环境说明（复现环境）

> 作者开发机的环境（conda 环境名、密钥注入方式、shell 配置、本地路径等）均为本机专属，不在此记录、也不构成复现前提；请完全按本节从零搭建。

1. Python **3.10**（实测 `3.10.22`；代码使用 PEP 604 类型语法，最低 3.10）。
2. 第三方依赖仅两个，版本固定为自检通过的组合：

   ```bash
   pip install streamlit==1.65.0 ddgs==9.16.1
   ```

   - `streamlit==1.65.0`：界面侧（成员 A）需要；本模块测试不直接使用，但项目基础环境包含它。
   - `ddgs==9.16.1`：`search` 的第三级回退来源。
   - 其余只用标准库（`urllib`、`json`、`re`、`os`、`ipaddress`、`socket`），无其他第三方依赖。
3. 申请 SerpAPI API key 并注入环境变量：`export SERPAPI_API_KEY=<你的key>`（可选；`search` 的首选来源，未配置时自动从下一来源开始）。
4. 申请 DeepSeek API key 并注入环境变量：`export DEEPSEEK_API_KEY=<你的key>`。key 只从环境变量读取，绝不提交仓库。
5. 未配置 key 也可运行：`search` 自动回退 DeepSeek（未配置时跳过）→ `ddgs` → Wikipedia；`download` 自动回退直连 GET。受限网络下 Wikipedia 可能不可达，回退链按「来源失败继续下一来源」处理。
6. 运行命令统一用占位环境名：`conda run -n <你的环境名> python -m external_tools.test_service`；不用 conda 时，任意 Python 3.10 环境直接 `python -m external_tools.test_service` 等价。
7. 自检通过的版本组合：Python `3.10.22` + `streamlit==1.65.0` + `ddgs==9.16.1`（2026-11-15）。

## 运行自检

| 命令 | 网络 | 说明 |
| --- | --- | --- |
| `python -m external_tools.test_service` | 离线 | 19 项：工具目录与授权标记（不含 `git_*`）、分发与未知工具（含 Git 请求被拒）、搜索四来源回退顺序与 SerpAPI 解析/缺 key 行为、下载落盘通道与 URL 访问范围（搜索来源与下载通道用注入的假实现，不发网络请求） |
| `python -m external_tools.live_check` | 联网 | 真实冒烟 search → download → write_file；先 `export DEEPSEEK_API_KEY=<你的key>`（可选 `export SERPAPI_API_KEY=<你的key>`），脚本只输出 present/absent，绝不输出明文 |

两个文件同时兼容 pytest 收集。

## Git 与装配

**D 不实现、不声明任何 `git_*` 工具。** Git 全部以 C 为准：装配时用 C 的适配器包裹本模块实例，由 `local_tools/git_adapter.py:GitToolsAdapter` 接管 `git_commit` / `git_push` / `git_status` 及其授权——`prepare_approval` / `record_reply` 两个可信入口由 A 接入，非 Git 工具原样委托 D。`unknown` 保留、先 `git_status` 核查再决定后续、批准绑定（仓库 / 分支 / 提交编号 / 文件清单）均由适配器承担，详见 `local_tools/GIT_ADAPTER.md`。

```python
from local_tools import DockerGitRunner, GitRemote, create_services
from external_tools.service import RealExternalTools

remote = GitRemote(repository_url, credential_provider=credential_provider)
c = create_services("runs/c", agent_ids, git_runner=DockerGitRunner(remote=remote))
external = c.external_tools(RealExternalTools())  # D 实例放入原 external_tools 槽位
# 将 external 注入 create_workflow(...) 的 external_tools 参数。
# B 使用 external.list_tools() 返回的动态 schema（D 的 search/download + C 的 git_*）。
```

## 与 demo 的对齐关系

`search` / `download` 的调用时序与主/备回退对齐 `demo/services.py:DemoExternalTools`；参数 schema 真实化（`query` / `source` / `filename` / `backup_url`）。demo 中的模拟 `git_commit` / `git_push` 仅作历史行为参照——正式 Git 工具由 C 的适配器按 `local_tools/git_contract.py` 的 schema 提供（参数与返回格式以 C 的契约为准），B 编写 agent 决策时以适配器实际公布的动态 schema 为准，不要沿用 demo 的 `platform` / 固定 `source` 值。

## 密钥安全

`DEEPSEEK_API_KEY` 只从环境变量读取，仅用于 Authorization 请求头；严禁提交仓库、打印、写日志或拼进错误消息。自检与冒烟脚本只做存在性判断（输出 present/absent）。

---

# External Tools Module Guide (Member D)

> **The concrete class is `RealExternalTools`** — `ExternalTools` in this directory is only a `typing.Protocol` interface (method bodies are `...`). Assemblers must pass an **instance of `external_tools/service.py:RealExternalTools()`** (wrapped by C's adapter, see "Git and assembly" below); passing the Protocol class itself yields empty `...` methods at runtime. The contract docs (`Interfaces.md`, `Function_Interface.md`) refer to interface names only — wire up `RealExternalTools`.

Scope: web search and data retrieval. Git is provided entirely by C. Call chain: `workflow/engine.py:Workflow.run_until_blocked(...)` first obtains a sandbox via `local_tools/workspace.py:LocalTools.workspace_for(agent_id)`, then calls `execute(request, workspace)`; `list_tools()` is collected once at engine initialization.

## Tool catalog

`list_tools()` declares two tools. Every `input_schema` uses string-only parameters with `required ⊆ properties`, matching the engine's argument validation (the `_valid_arguments` shape in `demo/workflow.py`); neither tool requires approval (HITL approval exists only on the Git tools provided by C's adapter).

| Tool | Required args | Optional args | Approval | Result `data` keys |
| --- | --- | --- | --- | --- |
| `search` | `query` | — | no | `provider`, `primary`, `backup`, `results`, `attempts` |
| `download` | `source` | `filename`, `backup_url` | no | `via`, `source`, `title`, `bytes`, `attempts` |

Failure handling mirrors the demo: `search` falls back SerpAPI → DeepSeek Search API → `ddgs` → Wikipedia; `download` falls back DeepSeek Fetch API (Markdown, saved as `.md`) → direct GET (saved as `.txt`), then the optional `backup_url`; when everything fails, the collected errors go into `ToolResult.error`.

**Download access scope**: only public http(s) URLs are accepted — non-http(s) schemes such as `file://`, loopback/localhost/link-local/private addresses (including resolved IPs), and unresolvable hostnames are all rejected; every redirect hop is re-validated with a hop cap; the DeepSeek Fetch channel applies the same URL pre-check. A rejected source is recorded in `attempts` (`via="blocked"`) and the next source is still tried.

## Environment (reproduction)

> The author's development machine setup (conda env name, key injection method, shell config, local paths) is machine-specific and intentionally not documented here; it is not a prerequisite for reproduction. Build from scratch exactly as described in this section.

1. Python **3.10** (verified on `3.10.22`; the code uses PEP 604 type syntax, so 3.10 is the floor).
2. Only two third-party dependencies, pinned to the combination the self-checks passed with:

   ```bash
   pip install streamlit==1.65.0 ddgs==9.16.1
   ```

   - `streamlit==1.65.0`: needed by the UI side (member A); not used by this module's tests directly, but part of the project's base environment.
   - `ddgs==9.16.1`: the third fallback source for `search`.
   - Everything else is standard library only (`urllib`, `json`, `re`, `os`, `ipaddress`, `socket`) — no further dependencies.
3. Apply for a SerpAPI API key and inject it as an environment variable: `export SERPAPI_API_KEY=<your key>` (optional; the first-choice `search` source — without it the chain starts from the next source automatically).
4. Apply for a DeepSeek API key and inject it as an environment variable: `export DEEPSEEK_API_KEY=<your key>`. Keys are only read from the environment and never committed.
5. Running without keys also works: `search` falls back DeepSeek (skipped when unconfigured) → `ddgs` → Wikipedia; `download` falls back to a direct GET. On restricted networks Wikipedia may be unreachable — the fallback chain moves to the next source on failure.
6. Commands use a placeholder env name: `conda run -n <your env name> python -m external_tools.test_service`; without conda, any Python 3.10 environment is equivalent via plain `python -m external_tools.test_service`.
7. Verified version combination: Python `3.10.22` + `streamlit==1.65.0` + `ddgs==9.16.1` (2026-11-15).

## Self-checks

| Command | Network | Coverage |
| --- | --- | --- |
| `python -m external_tools.test_service` | offline | 19 checks: tool catalog and approval flags (no `git_*`), dispatch and unknown tools (including rejected Git requests), four-source search fallback order plus SerpAPI parsing/missing-key behavior, download write path and URL access scope (search sources and download channels are injected fakes — no network) |
| `python -m external_tools.live_check` | online | real smoke search → download → write_file; run `export DEEPSEEK_API_KEY=<your key>` first (optionally `export SERPAPI_API_KEY=<your key>`); the script only prints present/absent, never the secret |

Both files are also collectable by pytest.

## Git and assembly

**D does not implement or declare any `git_*` tools.** Git follows C's implementation exclusively: at assembly time wrap this module's instance with C's adapter — `local_tools/git_adapter.py:GitToolsAdapter` takes over `git_commit` / `git_push` / `git_status` and their approval — the two trusted hooks `prepare_approval` / `record_reply` are wired by A, and non-Git tools are delegated to D unchanged. Preserving `unknown`, read-only verification via `git_status` before any follow-up, and approval binding (repository / ref / commit id / file manifest) are all handled by the adapter; see `local_tools/GIT_ADAPTER.md`.

```python
from local_tools import DockerGitRunner, GitRemote, create_services
from external_tools.service import RealExternalTools

remote = GitRemote(repository_url, credential_provider=credential_provider)
c = create_services("runs/c", agent_ids, git_runner=DockerGitRunner(remote=remote))
external = c.external_tools(RealExternalTools())  # D instance into the original external_tools slot
# Pass `external` to create_workflow(...)'s external_tools argument.
# B uses the dynamic schema from external.list_tools() (D's search/download + C's git_*).
```

## Alignment with the demo

`search` / `download` call sequencing and primary/backup fallback align with `demo/services.py:DemoExternalTools`; argument schemas are materialized (`query` / `source` / `filename` / `backup_url`). The demo's simulated `git_commit` / `git_push` remain only as historical behavior reference — the official Git tools are provided by C's adapter using the schema in `local_tools/git_contract.py` (argument and result formats follow C's contract). Member B should write agent decisions against the dynamic schema published by the adapter, not the demo's `platform` / fixed `source` values.

## Key safety

`DEEPSEEK_API_KEY` is only read from the environment and used solely in the Authorization header; never commit, print, log, or embed it in error messages. The self-checks and the live smoke only test presence (printing present/absent).

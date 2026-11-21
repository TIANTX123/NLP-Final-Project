# 运行说明

当前版本保留contracts和v1公共接口，整合B/C/D的已有实现。正式入口不注入模拟Agent或工具。下面的路径适用于当前电脑。

## 启动

1. 密钥位于项目根目录`.env`，配置`DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`、`DEEPSEEK_MODEL`。当前使用DeepSeek时地址为`https://api.deepseek.com`，不要另加`/v1`。此文件被Git忽略。
2. 启动Docker Desktop。脚本镜像为`python:3.12-slim`；缺少时执行`docker pull python:3.12-slim`。后端只在Docker和镜像可用时开放脚本工具；没有宿主机脚本执行回退。
3. 在PowerShell执行：

```powershell
Set-Location 'D:\HKUST\NLP\Final_proj'
& 'E:\Anaconda\envs\NLP_Final_Proj\python.exe' -m pip install -r requirements.txt
& 'E:\Anaconda\envs\NLP_Final_Proj\python.exe' -m streamlit run streamlit_app.py --server.address 127.0.0.1
```

打开终端提示的本地地址后直接进入聊天。可粘贴角色说明，或通过聊天框附件按钮一次上传多个.md/.txt文件（单个不超过1MiB）。发送后由真实DeepSeek识别角色并创建团队，聊天中显示成员职责，不需要编辑JSON或选择预设。

只发送角色说明时不会自动开始工作；继续在同一聊天直接发送任务文字或任务文件即可。若首次消息同时包含角色与明确执行要求，会创建团队后继续执行。后续任务、成员职责调整也通过聊天发送，不设Task1/Task2专用按钮。调整角色须先结束当前任务，群聊、文件和历史记忆保持保留。

Agent提出问题时进入相应会话回答；授权操作仍使用“批准/拒绝”。当前任务未结束时的新消息作为补充信息记录，不会同时启动另一任务。若有多个待答问题，请使用相应回复框。所有角色识别均使用真实模型，识别或连接失败会显示错误，可修改后重新发送。

## 数据怎样传递

| 文件 | 输入和输出 |
| --- | --- |
| `streamlit_app.py`、`workflow/intake.py` | 接收文字及附件，使用真实模型识别角色或任务，将角色交给组装入口，将任务交给Workflow；显示其返回的消息、TaskUpdate、TaskRun和产物 |
| `workflow/bootstrap.py` | 使用B的角色包，组装DeepSeekAgentService、CServices、D工具和评估器，返回runtime |
| `workflow/engine.py`、`workflow/runtime.py` | 保留原Workflow接口；把上下文交给B，根据返回动作发消息、委派、调用C/D、提问和恢复 |
| `agents/service.py`、`agents/llm_client.py` | 使用真实DeepSeek返回一次动作；正式运行启用strict，调用/解析连续失败后明确报错 |
| `local_tools/local_service.py`、`memory_service.py` | 读写真实文件、保存快照、显式交接、检索/学习；任务结束后登记产物供页面和D读取 |
| `local_tools/windows_workspace.py`、`docker_runner.py` | Windows文件操作兼容；脚本仍进入断网、限时、限资源的Docker容器，不挂载宿主工作目录 |
| `external_tools/service.py` | 真实搜索及公开网页下载；下载写入当前任务目录。正式入口暂不开放Git工具 |
| `evaluation/service.py` | 根据用户提供的明确criteria检查实际记录和产物，不把结束状态直接当作质量合格 |
| `workflow/records.py` | 保存不含客户端密钥的TaskRun JSON |

文件与记忆存放在`runs/team-<编号>/`。工作文件按Agent分目录，SQLite保存产物快照及记忆，`tasks/<任务编号>/run.json`保存运行记录。工作流和聊天暂停状态目前保存在页面会话内；刷新或重启后不支持自动恢复任务。磁盘文件、记忆及已保存记录仍保留，但页面目前没有重新载入旧团队的功能。

## 快速验证

先在聊天中发送角色说明，例如“创建四个成员：lead负责协调；dev负责开发；qa负责测试；release负责交付”，确认聊天显示团队已就绪后，发送：

> 请lead委派dev完成一个小任务：编写Python程序计算1到5的和，编写unittest测试，并使用提供的test_script与run_script工具实际测试和运行。最终交付源代码、测试代码、输入文件和结果文件。所有新文件放在当前任务目录。执行前先向我确认输入是否为5。不要调用Git和网络。

应先收到提问。回答后查看执行记录，确认有真实的`create_file`、`test_script`、`run_script`成功记录；下载结果应为15。模型输出不固定，以实际工具记录和下载文件为准。继续发送：

> 请让dev读取前一任务的结果，生成一份新的Markdown说明，写明前序结果为15，不要重新运行原脚本。

任务结束后可展开“按验收条件检查”，填写criteria再使用D检查。支持`artifact_exists`、`artifact_equals`、`artifact_contains`、`tool_succeeded`，文件名使用产物显示的完整相对路径。

## 当前边界

- Git发布仍未启用：C/D命令约定、Git后端和受控远端发布需进一步接通。
- 代码容器当前仅有Python标准库，断网。通用程序测试需传`test_file`；运行需使用`mode=cli`，脚本接收输入和输出路径。默认`clean(text)`只适用于原文本清洗测试。
- 可预览和下载HTML；尚不能由平台持续启动生成的Web服务、安装任意依赖或提供服务URL。
- 搜索依赖真实网络和搜索来源，可能回退到Wikipedia，不保证覆盖近期新闻。失败如实记录，不使用预制资料替代。
- 规则评估需要明确条件，开放任务的最终质量及老师正式测试仍需单独验收。

## 检查命令

```powershell
& 'E:\Anaconda\envs\NLP_Final_Proj\python.exe' -X utf8 -m unittest discover -s agents/tests -q
& 'E:\Anaconda\envs\NLP_Final_Proj\python.exe' -X utf8 -m unittest discover -s tests -q
& 'E:\Anaconda\envs\NLP_Final_Proj\python.exe' -X utf8 -m external_tools.test_service
& 'E:\Anaconda\envs\NLP_Final_Proj\python.exe' -X utf8 -m evaluation.test_evaluator
& 'E:\Anaconda\envs\NLP_Final_Proj\python.exe' -X utf8 -m tests.ui_runtime_check
```

`tests.ui_runtime_check`只在测试中替换决策来源，用真实A/C检查页面交互，不调用付费API。显式执行`python -X utf8 -m tests.live_runtime_check`才会调用真实DeepSeek和Docker，产生API费用。设置`NLP_C_DOCKER_TESTS=1`可启用C已有真实Docker测试。Windows不支持的POSIX/Git测试会跳过；不代表相关能力通过验收。

旧演示入口改为`python -m streamlit run demo/streamlit_app.py`，原有`python -m demo.checks`与`python -m demo.ui_checks`仍可运行。

---

# Running guide

The existing contracts and public v1 interfaces are preserved. Production uses real B/C/D implementations without simulated agents or tools.

## Start

Store `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL` and `DEEPSEEK_MODEL` in the ignored project-root `.env`. The current DeepSeek base URL is `https://api.deepseek.com`, without an extra `/v1`.

Start Docker Desktop and ensure `python:3.12-slim` exists (`docker pull python:3.12-slim` if necessary). Script tools are exposed only when Docker and the image are available. There is no host execution fallback.

Run the PowerShell commands in the Chinese startup section above with the configured project Python. Open the displayed localhost URL to enter chat directly. Paste role instructions or attach .md/.txt files in the chat composer and send. Real DeepSeek extracts the roles and the backend creates the team. Then send task text or files in the same chat. Role changes are also submitted through chat after the active task ends, preserving conversation, files and memory. There is no preset configuration page, send-mode selector or Task1/Task2-specific control. Answer clarification requests in the appropriate chat and approve or reject the exact pending action. Automatic progression can be paused between action batches without undoing completed work.

## Flow and storage

`streamlit_app.py` → `workflow/bootstrap.py` assembles services → `workflow/engine.py:create_workflow` returns the implementation in `workflow/runtime.py` → B decides one action → A routes it to C/D or asks the human → results return to B. At completion, C learns and registers deliverables; the UI reads the authorized evidence and D checks explicit criteria.

Windows file operations are implemented in `local_tools/windows_workspace.py`; code still executes in constrained, offline Docker containers. No host workspace is mounted into the code container. Downloads use task-scoped paths. The model client and key are not included in saved run records.

Each team has a separate `runs/team-<id>/` directory containing private agent files, SQLite artifacts/memory, team configuration, and `tasks/<task_id>/run.json`. Workflow/chat state currently lives in the page session; refresh or server restart does not automatically restore tasks. Persistent files and memory remain on disk, but reloading an old team is not yet exposed in the UI.

## Verification and limits

The suggested task above asks a developer agent to write, test and execute a summation script after asking the human to confirm input 5. Verify actual successful tool records and download the output containing 15. A second task reads the first task's artifact without rerunning the script. Model output varies; inspect actual evidence.

D supports explicit `artifact_exists`, `artifact_equals`, `artifact_contains` and `tool_succeeded` criteria. Use complete artifact names. A completed workflow is not automatically a quality pass.

Git publishing, persistent generated web applications, service URLs and automatic task restoration after restart remain unavailable. Code containers have only the Python standard library and no network. Generic testing requires `test_file`; generic execution uses `mode=cli` with input/output arguments. HTML preview/download is supported. Search depends on live sources and may fall back to Wikipedia, which is not comprehensive current-news coverage.

The test commands above run module and UI checks. UI tests use a deterministic decision source only within tests while exercising real A/C. `python -X utf8 -m tests.live_runtime_check` explicitly invokes paid real DeepSeek and Docker. `NLP_C_DOCKER_TESTS=1` enables C's real Docker checks. Unsupported POSIX/Git tests are skipped on Windows and are not validated capabilities.

The legacy demo remains under `demo/streamlit_app.py`; production does not import it.

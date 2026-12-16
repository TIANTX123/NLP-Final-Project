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

也可以直接使用项目Python运行`run_app.py`，启动器会启动服务并打开浏览器。可用本地环境变量`NLP_PROJECT_PYTHON`指定项目解释器。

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
| `local_tools/_windows_files.py`、`docker_runner.py` | Windows文件操作兼容；脚本仍进入断网、限时、限资源的Docker容器，不挂载宿主工作目录 |
| `external_tools/service.py` | 真实搜索及公开网页下载；下载写入当前任务目录。Git经C适配器调用；推送须绑定具体产物并获批准 |
| `evaluation/service.py` | 根据用户提供的明确criteria检查实际记录和产物，不把结束状态直接当作质量合格 |
| `workflow/records.py` | 保存不含客户端密钥的TaskRun JSON |

文件与记忆存放在`runs/team-<编号>/`。现在会话自动保存到`session.json`，包括群聊、私聊、角色所属团队、任务状态、待答问题、文件引用及交付消息的位置。重新打开后从左侧“保存的会话”选择并打开；默认暂停，不会自动继续执行。代码不会保存模型客户端或环境密钥。

已结束的会话可以继续提交新任务；待答问题保留。已批准但未执行的动作重新确认；执行中断且无法确认结果的动作记为unknown并要求核查，不自动重放。多个页面同时打开同一会话时，后端锁与版本检查拒绝旧页面覆盖或并行推进。

只恢复此版本起保存的完整会话。旧版本只有run.json和部分记录，不能完整还原旧群聊或私聊；原文件仍保留。内层HTML预览继续隔离，不保证localStorage可用，下载后独立运行的应用数据与平台会话保存是两件事。

聊天附件默认折叠。内部前序摘要仍供模型使用，页面仅显示“正在基于上一项成果继续处理”。成果挂在对应交付消息下，下载位于顶部，预览/源码/文件信息分开；相同名称、相同内容的交接副本合并展示，不删除底层快照，不合并不同内容版本。

普通团队成果由后端自动交接，忽略模型多余的approval_prompt。来源未知或发送者接触过私聊输入的成果按保守策略要求逐次确认，副本继承限制；越界或无读取权限直接拒绝。共享范围是后端保守标记，并非完整的语义隐私识别。业务澄清和外部发布授权仍保留；Git目前仍未启用。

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


搜索可在项目根目录`.env`添加`SERPAPI_API_KEY=你的密钥`，保存后停止并重新启动服务。默认按DeepSeek→SerpAPI→ddgs→Wikipedia尝试，复用现有DEEPSEEK_API_KEY；没有配置的密钥来源自动跳过，失败或无结果再回退，有结果即停止。若同时存在`agents/.env`，该文件优先，根目录配置补充缺项，已设置的进程环境变量优先级最高。

## v2应用、发布与固定指标

本机已构建应用和Git镜像。其他电脑先启动Docker Desktop，再在项目根目录执行：

```powershell
docker build --pull=false -f local_tools/Dockerfile.app -t nlp-c-app:local local_tools
docker build --pull=false -f local_tools/Dockerfile.git -t nlp-c-git:local local_tools
```

用原run_app.py启动即可。新建会话后发送角色与任务，Agent按实际工具表生成应用；运行结果显示“打开应用”和状态刷新。业务数据写入DATA_DIR，监听PORT；同一app_id停止、更新、重启会保留数据。数据导出前先停止应用；不同应用的数据不会自动实时同步。历史HTML预览及下载保留。

Git默认可以本地提交；推送需在现有.env中另配NLP_GIT_REPOSITORY_URL、NLP_GIT_USERNAME和NLP_GIT_TOKEN，实际令牌不要提交。模型不能指定任意发布仓库。用户批准绑定完整提交和文件清单，unknown先git_status核查。未配置目标时不开放推送。本轮只验证内部临时HTTPS仓库，没有向GitHub发布生成产物。

任务结束固定显示“程序核查通过率”及耗时，并单列执行结束数和待验证数；根任务不计入子任务分母。耗时从正式start_task到最终输出，含人工等待；无最终输出时明确说明并另列实际运行时间。本会话总体目标验收按当前会话已结束任务统计，失败和待验证项不会被丢弃。入口识别时顺带提取验收条件，不增加模型请求；能由实际记录验证的自动检查，无法由实际证据确认的内容质量、事实准确性等自动保留为未验证；“查看验收依据”只展示规则与结果，不再要求人工勾选。运行结束不等于验收通过；D的模型质量评审只在点击“评估质量”时调用一次，结果写入tasks/<task_id>/quality.json并显示在“质量评估（LLM）”一行，不默认增加耗时，也不计入程序核查与总体目标。

每任务指标保存到tasks/<task_id>/metrics.json，本会话汇总为团队根目录metrics.json。验收条件随session.json保存；旧会话无条件时不会伪造验收通过。旧C数据库升级前自动保留state-v1.1-backup.sqlite3，正常启动不会回写该备份。恢复v1.1前需另行复制备份，不应使用旧代码直接打开已升级的活动数据库。

普通回归python -m unittest discover -s tests；UI检查python -m tests.ui_runtime_check和python -m tests.ui_stability_check。真实应用测试设NLP_C_APP_TESTS=1；真实Git设NLP_C_GIT_TESTS=1。Windows无符号链接创建权限的测试会明确跳过，不能据此宣称已验证。

## 网页验收补充

当前项目环境已经安装Playwright，默认使用本机Edge的独立无头浏览器，不会打开或读取你的日常浏览器配置。其他组员先在自己的环境执行`python -m pip install -r requirements.txt`；没有Edge/Chrome时执行`python -m playwright install chromium`。也可由本机配置NLP_BROWSER_EXECUTABLE指定浏览器路径。浏览器不可用时明确标为未验证，不自动通过。

启动方式仍为run_app.py，无须新页面或手动改角色。Agent可通过test_browser先观察控件，再在自己用purpose=test启动的独立实例执行初始化、输入、点击及结果断言。正式应用只做页面加载检查，不自动预约或取消。每轮浏览器检查最多40秒，正常检查通常几秒；指标展示不重复启动检查，不新增模型评审请求。

页面会显示实际加载检查状态；对应业务功能看实际浏览器断言；开发脚本、正式发布和明确文件规则分别自动核验，可在“查看验收依据”中查看。执行结束但没有证据的子任务显示待验证，不自动变成100%。自动检查产生的失败/未完成记录不能在界面冒充已通过。

真实浏览器回归：`python -m unittest tests.test_web_acceptance tests.test_web_boundaries -q`。设置NLP_C_APP_TESTS=1后可启用独立Docker测试应用，实际验证初始化、预约、查询、刷新、取消、正式实例数据隔离和交付。测试不会改已有runs中的应用或业务数据。

负向业务测试（例如重复预订应返回409）需在同一浏览器用例中同时断言页面提示，并加入`{"action":"assert_response","path":"/api/bookings","method":"POST","status":409}`；不能直接忽略所有4xx。程序等待点击触发的请求完成后检查结果，预期响应单独记录，未知HTTP错误仍判失败。新会话首次正式登记不再因入口误标none而被拒绝；已有应用和旧数据保护保持。

### 仅本地自动统计

页面使用“程序核查通过率”，比例为通过适用程序检查的子任务数/计入的子任务数。执行失败的子任务、以及运行过核查类工具（test_script、test_browser、html_readiness、web_readiness）但没有得出结论的子任务都计入；只有从未运行核查类工具且未验证的子任务不计入，单独注明“另 N 项无程序核查”，全部如此时显示“无程序核查”；无子任务时显示不适用。导出的metrics.json口径不变，未验证项仍在分母，所以下载文件里的比例可能与面板不同。每个子任务的checks列出检查范围，不能把脚本测试通过解释为前端业务全部正确，也不能把文件存在解释为内容质量通过。

统计只读取已有记录和明确文件证据，不增加DeepSeek请求、不重跑浏览器或工具，不修改执行时间口径。旧人工确认保留在会话中但不再计入通过数。业务歧义澄清和关键操作授权保持原样，这两类人工交互不属于指标验收。

# Running guide

The existing contracts and public v1 interfaces are preserved. Production uses real B/C/D implementations without simulated agents or tools.

## Start

Store `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL` and `DEEPSEEK_MODEL` in the ignored project-root `.env`. The current DeepSeek base URL is `https://api.deepseek.com`, without an extra `/v1`.

Start Docker Desktop and ensure `python:3.12-slim` exists (`docker pull python:3.12-slim` if necessary). Script tools are exposed only when Docker and the image are available. There is no host execution fallback.

Run the PowerShell commands in the Chinese startup section above with the configured project Python. Open the displayed localhost URL to enter chat directly. Paste role instructions or attach .md/.txt files in the chat composer and send. Real DeepSeek extracts the roles and the backend creates the team. Then send task text or files in the same chat. Role changes are also submitted through chat after the active task ends, preserving conversation, files and memory. There is no preset configuration page, send-mode selector or Task1/Task2-specific control. Answer clarification requests in the appropriate chat and approve or reject the exact pending action. Automatic progression can be paused between action batches without undoing completed work.

## Flow and storage

`streamlit_app.py` → `workflow/bootstrap.py` assembles services → `workflow/engine.py:create_workflow` returns the implementation in `workflow/runtime.py` → B decides one action → A routes it to C/D or asks the human → results return to B. At completion, C learns and registers deliverables; the UI reads the authorized evidence and D checks explicit criteria.

Windows file operations are implemented in `local_tools/_windows_files.py`; code still executes in constrained, offline Docker containers. No host workspace is mounted into the code container. Downloads use task-scoped paths. The model client and key are not included in saved run records.

Each team has a separate `runs/team-<id>/` directory containing private agent files, SQLite artifacts/memory, team configuration, and `tasks/<task_id>/run.json`. Conversation and workflow snapshots are now saved in session.json. Select a saved conversation in the sidebar after reopening. Restoration is paused; pending approvals are re-confirmed, uncertain interrupted operations become unknown and require reconciliation rather than automatic replay. Revision checks and an OS lock prevent stale pages from overwriting or concurrently advancing the same session. Older run.json-only records cannot reconstruct a full conversation.

## Verification and limits

The suggested task above asks a developer agent to write, test and execute a summation script after asking the human to confirm input 5. Verify actual successful tool records and download the output containing 15. A second task reads the first task's artifact without rerunning the script. Model output varies; inspect actual evidence.

D supports explicit `artifact_exists`, `artifact_equals`, `artifact_contains` and `tool_succeeded` criteria. Use complete artifact names. A completed workflow is not automatically a quality pass.

Persistent Python HTTP applications and local service URLs are enabled with nlp-c-app:local. Git uses nlp-c-git:local; pushes additionally require trusted repository configuration and exact user approval. Code containers have only the Python standard library and no network. Generic testing requires `test_file`; generic execution uses `mode=cli` with input/output arguments. HTML preview/download is supported. Search depends on live sources and may fall back to Wikipedia, which is not comprehensive current-news coverage.

The test commands above run module and UI checks. UI tests use a deterministic decision source only within tests while exercising real A/C. `python -X utf8 -m tests.live_runtime_check` explicitly invokes paid real DeepSeek and Docker. `NLP_C_DOCKER_TESTS=1` enables C's real Docker checks. Unsupported POSIX/Git tests are skipped on Windows and are not validated capabilities.

The legacy demo remains under `demo/streamlit_app.py`; production does not import it.

Production UI: compact text attachments, internal context hidden from chat, delivery files anchored to their original messages, top download buttons, and separate preview/source/info tabs. Team-internal ordinary artifact copies are automatically allowed by backend policy; unknown or private-source artifacts require confirmation and invalid recipients remain denied. No semantic privacy guarantee is implied. Use run_app.py for browser startup; NLP_PROJECT_PYTHON can select a local interpreter.


## 网络与保存故障处理

DeepSeek响应接收不完整（包括IncompleteRead）会转换为可控网络错误，丢弃残缺内容，并由原有决策服务最多重试一次。不会执行半截响应中的动作。

会话仍使用JSON。Windows替换失败时，仅对winerror 5/32/33做50、100、200毫秒的短暂重试。写入失败不覆盖旧快照，也不增加版本号。工具操作前后的关键保存保留；只读操作省去执行前保存；界面进度刷新不再反复保存完整快照，普通决策按批保存。

若仍保存失败，页面暂停并保留内存状态，请勿关闭。点击“重试保存”仅保存，不调用模型或工具；保存成功后仍暂停，可再点击“继续执行”。执行前保存失败的原请求会保留，继续时复核工具定义；执行后保存失败保留已记录结果，不重复执行。运行记录导出暂时失败会提示，核心会话快照独立保存。

Network response truncation is discarded and converted to a controlled LLM error, using the existing bounded retry. JSON snapshot replacement retries only Windows errors 5/32/33 with 50/100/200ms delays. UI-only updates no longer save redundant snapshots. Failed saves retain memory and the previous disk snapshot; Retry Save performs no model or tool calls. Continue remains a separate action. Pre/post-tool failures do not mark the task failed or replay a completed tool. Read-only actions skip the pre-execution snapshot.

## v2 applications, publication and metrics

Build nlp-c-app:local and nlp-c-git:local with the commands above, then use the existing run_app.py. Apps listen on PORT and persist business records under DATA_DIR. Stop before exporting; reuse app_id for retained data. URLs are local to this Docker host. Agent workspaces, browser preview and application business storage are separate.

Set NLP_GIT_REPOSITORY_URL, NLP_GIT_USERNAME and NLP_GIT_TOKEN only in ignored local configuration to enable approved pushes. The internal HTTPS test does not publish to GitHub. Search uses the existing DeepSeek implementation first (DEEPSEEK_API_KEY), then SerpAPI, ddgs and Wikipedia. Missing-key providers are skipped, and the first nonempty result stops fallback. SerpAPI is optional: add SERPAPI_API_KEY to the project-root .env and restart the service. Existing process variables take precedence, then agents/.env, then root .env for missing values.

Finished tasks show the program-check pass rate and elapsed time, with executed and unverified counts listed separately. Subtasks that failed, or that ran a check tool without a conclusive result, count in the rate. Only subtasks that never ran a check tool stay unverified and are listed separately instead of lowering it; a task with no such check anywhere shows “无程序核查”. The exported metrics.json is unchanged (unverified items stay in its denominator), so its rate can differ from the panel. Goal acceptance uses recorded criteria and evidence; unresolved functional checks remain unverified automatically, without manual confirmation controls. No model review runs by default: clicking “评估质量” runs D's quality review once and stores it in tasks/<task_id>/quality.json for display only, outside the program-check rate and goal acceptance. Per-task metrics.json and same-conversation summary metrics.json are saved automatically. Acceptance settings survive session restoration. Legacy metadata is backed up before migration; old code must not directly open upgraded active databases.

## Browser acceptance

Playwright is installed in the current project environment and uses a fresh headless Edge context. Other machines should run `python -m pip install -r requirements.txt`; without Edge/Chrome, run `python -m playwright install chromium`. NLP_BROWSER_EXECUTABLE can select a trusted local executable. Missing browser support is reported as unverified.

Use the existing run_app.py. Agents observe controls and execute declarative assertions with test_browser on independent purpose=test instances. Production receives only navigation/loading checks, never automated booking/cancellation. Checks have a 40-second limit, normally take a few seconds, and are not repeated by metric rendering. No additional model reviewer is enabled.

The UI distinguishes page readiness, actual interaction evidence, execution completion and acceptance. Metrics use local checks without manual verdict controls. Old human flags cannot convert incomplete evidence to a pass. Script testing, browser assertions, production deployment and explicit file rules are checked separately for each subtask. Run `python -m unittest tests.test_web_acceptance tests.test_web_boundaries -q`; enable NLP_C_APP_TESTS=1 for isolated Docker browser/publication/data-isolation integration. Existing user runs and business data are not modified.

### Local-only automatic metrics

The displayed rate is locally checked subtasks / all delegated subtasks. Failed and unverified items remain in the denominator; zero subtasks is not applicable. Per-step checks show the exact scope: script tests, browser assertions, registered production startup/readiness, or explicit file path/text rules. A file existing does not certify its content quality.

Collection reads existing evidence only. It adds no DeepSeek requests, browser launches or tool execution, and preserves the timing definition. Historical human acceptance flags are ignored without deleting them. Clarification and critical-action approvals remain unchanged. Regression: `python -m unittest tests.test_local_metric_rules tests.test_web_metrics_ui -q`.

Negative browser tests must assert both the page outcome and the exact response, for example `{"action":"assert_response","path":"/api/bookings","method":"POST","status":409}`. The runner waits for click-triggered requests, records expected responses separately, and never ignores unknown HTTP errors. Empty-group first registration can recover intake mode=none without weakening existing application/data protections. Regression: `python -m unittest tests.test_registration_http -q`.

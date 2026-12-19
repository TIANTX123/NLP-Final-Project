# 演示验证说明

## 启动

在 PowerShell 中执行，打开终端显示的本地地址。验证记忆时，请在同一个浏览器会话中连续运行两次清洗任务。首次清洗前保持「模拟推送失败」未勾选。

```powershell
Set-Location -LiteralPath 'xxx'
$python = 'xxx'
& $python -m streamlit run .\demo\streamlit_app.py
```

## 逐项验证

三条任务可以在群聊中输入，也可以从「示例任务」直接发送。

| 对应要求 | 操作 | 通过标准 |
| --- | --- | --- |
| **§2.1 群聊与私聊** | 在「项目群聊」发送「大家好」，再到「私聊 · 检索」发送另一条消息。 | 群聊有三个Agent回复，私聊只有检索Agent回复。切回群聊或其他私聊，看不到检索私聊的消息。 |
| **§2.1 分工、协商、再委派和澄清** | 在群聊发送「比较两个项目的安装要求，生成Markdown摘要」。点击提示进入检索Agent的私聊，在底部回复 Linux。也可以先回复 macOS。 | 群聊显示委派、调整和再委派。回复 macOS 后会再次询问。回复 Linux 后切回群聊，可看到 `comparison.md`，其中 Alpha 为 Python 3.11，Beta 为 Python 3.12。 |
| **§2.2 私有空间、§2.3 搜索和文件操作** | 展开对比摘要下的「查看模块执行记录」，再查看下一项清洗任务中的工具记录。 | 对比任务中，search 返回固定来源，主来源 download 失败后改用备选，`share_artifact` 将指定文件的副本交给写作Agent。清洗任务中，两个Agent各用自己的 `input.txt`，检索Agent对其执行创建、读取、修改和删除。 |
| **§2.1 授权、§2.3 脚本与Git** | 在群聊发送「清洗文本，测试脚本并申请推送」，查看等待状态的执行记录，再点击询问消息下的「批准」。 | 首次清洗的脚本模拟测试失败，修改后通过。批准前只有模拟提交，批准后执行一次 `git_push`。可下载 `clean.py` 和 `cleaned.txt`，清洗结果为 alpha 和 beta 两行。 |
| **§2.2 经验复用、§2.1 拒绝授权** | 完成首次清洗后，在同一会话发送「清洗另一份文本，测试脚本并申请推送」，点击「拒绝」。 | 记录显示取回「先检查输入格式」的经验，`inspect_input` 在测试前执行，测试一次通过。任务显示「部分完成」，推送为 `denied`，beta 和 gamma 两行仍可下载。 |
| **§2.3 工具失败处理** | 在左侧「联调工具」勾选「模拟推送失败」，再运行清洗任务并批准。 | 推送返回「模拟远端不可用」，任务显示「部分完成」，仍可下载脚本和清洗结果。 |
| **§2.4–2.6 文档、界面与模型** | 在群聊中预览和下载 `comparison.md`、`cleaned.txt`，在对应会话中完成澄清和批准。 | 文档产物为 Markdown 和纯文本，所有交互都能在聊天界面完成。当前使用固定Agent决策，DeepSeek 或 HKGAI 的实际调用需在接入后验证。 |
| **§3 自动评测** | 在交付消息下展开「查看模块执行记录」，查看「D · 模拟评测」。再到左侧「联调工具」点击「运行批量评测」。 | 单次结果显示总体目标、子任务和耗时。批量评测独立运行三个固定用例，汇总总体目标和子任务完成率。 |

## 自动复验

在项目目录另开一个 PowerShell 窗口。第一条检查后端流程和异常分支，第二条检查聊天界面交互。

```powershell
$python = 'xxx'
& $python -m demo.checks
& $python -m demo.ui_checks
```

模型决策、沙箱、脚本执行、联网和Git均使用模拟服务。正式验收需接入真实模块并用课程测试集评测。

---

# Demo Verification Guide

## Start the demo

Run the commands below in PowerShell and open the local address printed in the terminal. For the memory check, run both cleanup tasks in the same browser session. Leave **Simulate push failure (模拟推送失败)** unchecked for the first run.

```powershell
Set-Location -LiteralPath 'xxx'
$python = 'xxx'
& $python -m streamlit run .\demo\streamlit_app.py
```

## Check each feature

Enter the three tasks in the group chat or send them from **Example tasks (示例任务)**.

| Course requirement | What to do | Expected result |
| --- | --- | --- |
| **§2.1 Group and private chats** | Send “Hello” in **Project group chat (项目群聊)**, then send a different message in **Private chat · Research (私聊 · 检索)**. | Three agents reply in the group. Only the research agent replies in the private chat. Its messages stay out of the group and other private chats. |
| **§2.1 Task assignment, negotiation, further delegation, and clarification** | Send “比较两个项目的安装要求，生成Markdown摘要” (compare installation requirements and write a Markdown summary). Follow the prompt to the research agent’s private chat and reply Linux. You can try macOS first. | The group shows assignments, requested changes, and further delegation. A macOS reply prompts another question. After replying Linux, return to the group to find `comparison.md` with Python 3.11 for Alpha and Python 3.12 for Beta. |
| **§2.2 Private workspaces, §2.3 Search and file operations** | Expand **View module execution records (查看模块执行记录)** under the comparison summary. Also inspect the tool records after running the cleanup task below. | In the comparison, search returns fixed sources. The first download fails, the backup succeeds, and `share_artifact` copies the selected file to the writing agent. In cleanup, the agents use separate copies of `input.txt`. The research agent creates, reads, updates, and deletes its own file. |
| **§2.1 Approval, §2.3 Scripts and Git** | Send “清洗文本，测试脚本并申请推送” (clean text, test the script, and request a push). Inspect the records while the task waits, then click **Approve (批准)** below the request. | On the first cleanup run, the simulated test fails, then passes after a fix. The simulated commit exists before approval, and `git_push` runs once after approval. Download `clean.py` and `cleaned.txt`. The output contains alpha and beta on separate lines. |
| **§2.2 Memory reuse, §2.1 Rejecting approval** | After the first cleanup, send “清洗另一份文本，测试脚本并申请推送” (clean another sample, test the script, and request a push) in the same session and click **Reject (拒绝)**. | The agent recalls the lesson to inspect the input format first. `inspect_input` runs before the script test, which passes on its first attempt. The task is partially complete, the push shows `denied`, and the output with beta and gamma is still available. |
| **§2.3 Tool failure handling** | Under **Demo tools (联调工具)**, select **Simulate push failure (模拟推送失败)**. Start another cleanup task and approve the push. | The push reports that the simulated remote is unavailable. The task is partially complete, and the script and cleaned output remain available. |
| **§2.4–2.6 Documents, UI, and model** | Preview and download `comparison.md` and `cleaned.txt` in the group chat. Answer clarification and approval requests in their respective chats. | Document output is Markdown and plain text. All interactions work in the chat UI. Agents use scripted decisions. Actual DeepSeek or HKGAI calls need verification after integration. |
| **§3 Automated evaluation** | Expand **View module execution records (查看模块执行记录)** under a delivery and find **D · Simulated evaluation (D · 模拟评测)**. Then click **Run batch evaluation (运行批量评测)** under **Demo tools (联调工具)**. | A single run shows the overall goal, subtasks, and elapsed time. Batch evaluation runs three fixed cases separately and reports goal and subtask completion rates. |

## Run the automated checks

Open another PowerShell window in the project directory. The first command checks the workflow and failure paths. The second checks interactions in the chat UI.

```powershell
$python = 'xxx'
& $python -m demo.checks
& $python -m demo.ui_checks
```

Model decisions, sandboxing, script execution, web access, and Git use simulated services. Formal evaluation requires the real modules and the course test set.

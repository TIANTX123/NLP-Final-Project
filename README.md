# NLP 期末项目 · 可进化的多智能体协作系统

本项目让多个 AI 智能体（Agent）一起完成用户交代的任务。它们可以分工、使用工具、遇到问题时向用户确认，并在后续任务中用上以往的经验。

**当前状态**：首轮骨架基于一个影评相关提示词输入搭建，输入内容："统计样例里的英文影评，生成 Markdown 报告，并在我批准后推送分析脚本"。第一版用 Python 命令行接收任务，用预设的 Agent 回复串起分工，由程序实际生成报告，再暂停等待推送确认，功能实现均由程序模拟，尚未接入API，后续架构搭建需要适应多种任务。

## 从这里开始

用 Python 3.10 或更高版本，在项目根目录运行 `python main.py`。四位同学先用同一份样例和约定好的输入输出，各自开发，再合起来跑一次。

**第一个共同目标**：在命令行输入“统计 `samples/reviews.txt` 中的影评并生成报告”，得到一份 Markdown 报告，内容为**正面 2 条、负面 1 条、合计 3 条**。终端显示报告位置后，输入「批准」会继续执行模拟推送，输入「拒绝」会保留报告并结束。

## 仓库分工

| 计划位置 | 分工                                                                                | 同学 |
| --- |-----------------------------------------------------------------------------------| --- |
| `main.py`、`workflow/` | 接收任务、调用工具、记录进度和结果。处理暂停与恢复，后续接入群聊和私聊。                                              | A |
| `agents/` | 用预设回复模拟任务分工。后续接入 DeepSeek 或 HKGAI，建立多 Agent 系统，让 Agent 自主分工并积累各自的经验。              | B |
| `samples/`、`local_tools/` | 准备样例影评，统计正负条数并写报告。后续为每个 Agent 提供独立工作空间和脚本运行工具，使得B接入的 Agent 能够良好调用工具处理任务。 | C |
| `evaluation/`、`external_tools/` | 检查报告结果并统计耗时。提供模拟推送，后续接入联网搜索、数据获取和真实 Git 操作，并补齐完成率统计。                              | D |

---

# NLP Final Project · Evolutionary Multi-Agent Collaboration System

This project lets AI agents work together on tasks from a user. They can divide the work, use tools, ask the user when they need input, and apply lessons from earlier tasks.

**Current status** — The first working skeleton is ready. It takes requests through a Python command-line interface, uses scripted agent replies to assign work, writes the report, and then pauses for push approval.

## Start here

With Python 3.10 or later, run `python main.py` from the project folder. Use the same sample and agree on what each module receives and returns. Build the four parts in parallel, then run them together.

**First shared goal** — Enter “Count the reviews in `samples/reviews.txt` and generate a report.” The Markdown report should show **2 positive reviews, 1 negative review, and 3 reviews total**. After the terminal shows the report path, enter `批准` to run a simulated push or `拒绝` to keep the report and end the task.

## Repository responsibilities

| Planned location | Work | Member |
| --- | --- | --- |
| `main.py`, `workflow/` | Accept tasks, call tools, and record progress and results. Handle pause and resume, then add group chat and private chat. | A |
| `agents/` | Use scripted replies to simulate delegation. Then connect DeepSeek or HKGAI so agents can divide work on their own and learn from past tasks. | B |
| `samples/`, `local_tools/` | Prepare the sample reviews, count each label, and write the report. Then give each agent a private workspace and tools to run scripts. | C |
| `evaluation/`, `external_tools/` | Check the report and measure elapsed time. Provide the simulated push, then add completion-rate tracking, web search, data retrieval, and real Git operations. | D |

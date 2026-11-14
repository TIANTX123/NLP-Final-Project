# NLP 期末项目 · 可进化的多智能体协作系统

多个 AI 智能体（Agent）可以按任务分工，调用工具，向用户确认，并积累各自的经验。

**当前状态**：通用接口骨架 v1。请从 [接口约定](Interfaces.md) 查看模块之间传什么，再到对应的 Python 文件看注释。

| 位置 | 分工 | 同学 |
| --- | --- | --- |
| `main.py`、`workflow/` | 群聊、私聊、任务调度、确认与恢复。 | A |
| `agents/` | 接入 DeepSeek 或 HKGAI，负责 Agent 决策、协商和自主委派。 | B |
| `local_tools/` | 私有沙箱、文件与代码工具、产物交接、独立记忆与进化。 | C |
| `external_tools/`、`evaluation/` | 搜索、数据获取、Git 操作和自动评测。 | D |

---

# NLP Final Project · Evolutionary Multi-Agent Collaboration System

AI agents divide work, use tools, ask the user when needed, and learn from their own experience.

**Current status** — General interface skeleton v1. Start with the [interface agreement](Interfaces.md), then see the comments beside each Python interface.

| Location | Work | Member |
| --- | --- | --- |
| `main.py`, `workflow/` | Group and direct chat, task orchestration, approval and resume. | A |
| `agents/` | DeepSeek or HKGAI integration, agent decisions, negotiation, and autonomous delegation. | B |
| `local_tools/` | Private sandboxes, file and code tools, artifact handoff, and separate memory and learning. | C |
| `external_tools/`, `evaluation/` | Search, data retrieval, Git operations, and automated evaluation. | D |

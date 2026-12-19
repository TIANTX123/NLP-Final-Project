# NLP 期末项目 · 可进化的多智能体协作系统

多个 AI 智能体（Agent）可以按任务分工，调用工具，向用户确认，并积累各自的经验。

**当前状态**：保留v1接口，已整合B/C/D并接入真实DeepSeek与Streamlit。请从[接口约定](Interfaces.md)查看模块之间传什么；运行步骤见[运行说明](RUNNING.md)。

使用项目Python运行`run_app.py`可启动并打开浏览器。会话自动保存，重新打开后可从侧栏恢复。

正式入口为`streamlit_app.py`：支持聊天内上传文件、自动识别角色、群聊与私聊、任务委派、人工回复与授权、真实文件、Docker脚本执行、记忆和规则评估。v2已接通C的持续应用、持久业务数据和受控Git工具；Docker镜像就绪后开放，远端推送需配置仓库及凭据。每项任务结束固定显示完成情况和执行时间，验收证据不足时标为待验证。`demo/`保留旧演示，正式入口不依赖它。

| 位置 | 分工 | 同学 |
| --- | --- | --- |
| `main.py`、`workflow/` | 群聊、私聊、任务调度、确认与恢复。 | A |
| `agents/` | 接入 DeepSeek 或 HKGAI，负责 Agent 决策、协商和自主委派。 | B |
| `local_tools/` | 私有沙箱、文件与代码工具、产物交接、独立记忆与进化。 | C |
| `external_tools/`、`evaluation/` | 搜索、数据获取、Git 操作和自动评测。 | D |

---

# NLP Final Project · Evolutionary Multi-Agent Collaboration System

AI agents divide work, use tools, ask the user when needed, and learn from their own experience.

**Current status** — B/C/D are integrated with real DeepSeek and Streamlit while preserving the v1 interfaces. See the [interface agreement](Interfaces.md) and [running guide](RUNNING.md).

Run `run_app.py` with the project Python to start and open the browser. Saved conversations can be reopened from the sidebar.

The production entry is `streamlit_app.py`: chat-based role creation, text-file uploads, group/direct chat, delegation, clarification/approval, real files, Docker execution, memory and rule-based evaluation. v2 connects persistent generated applications and controlled Git tools when Docker images are available. Remote publishing requires configured repository credentials. Every finished task shows completion counters and elapsed time; insufficient acceptance evidence remains unverified. The production entry does not depend on the legacy `demo/`.

| Location | Work | Member |
| --- | --- | --- |
| `main.py`, `workflow/` | Group and direct chat, task orchestration, approval and resume. | A |
| `agents/` | DeepSeek or HKGAI integration, agent decisions, negotiation, and autonomous delegation. | B |
| `local_tools/` | Private sandboxes, file and code tools, artifact handoff, and separate memory and learning. | C |
| `external_tools/`, `evaluation/` | Search, data retrieval, Git operations, and automated evaluation. | D |

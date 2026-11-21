"""真实项目页面：只调用A的Workflow及组装入口，不依赖demo模块。"""

from dataclasses import asdict
from html import escape
import json
from pathlib import PurePosixPath

import streamlit as st

from contracts import HumanReply
from evaluation.service import Criterion, EvaluationCase
from workflow.bootstrap import USER, build_runtime, update_team
from workflow.intake import message_text, interpret_message
from workflow.records import save_run, run_json
from workflow.runtime import FINISHED_TASKS


STATES = {"running": "进行中", "waiting_for_user": "等待用户回复", "completed": "已结束",
          "partial": "部分完成", "failed": "失败", "cancelled": "已取消"}


def initialize_state():
    for key, value in {"active_task": None, "chat": "group", "auto_run": False,
                       "completed": set(), "evaluations": {}, "intake_messages": []}.items():
        if key not in st.session_state:
            st.session_state[key] = value


def accept_message(payload):
    """文字和附件统一交给接入助手；任务及角色更新继续使用已有后端。"""
    text, names = message_text(payload)
    runtime = st.session_state.get("runtime")
    if runtime is None:
        st.session_state.intake_messages.append(("user", text))
    else:
        workflow = runtime.workflow
        chat = st.session_state.chat
        chat_id = runtime.group_id if chat == "group" else workflow.direct_conversation(USER, chat).conversation_id
        update = st.session_state.active_task
        questions = [q for q in (update.pending_requests if update else ())
                     if q.conversation_id == chat_id and q.kind == "clarification"]
        if len(questions) == 1:
            reply(runtime, questions[0], "answer", text)
            return
        if chat != "group":
            workflow.send_message(chat_id, USER, text)
            workflow.advance_chat(chat_id, USER)
            return
        if update and update.status not in FINISHED_TASKS:
            workflow.send_message(chat_id, USER, text, update.task_id)
            workflow.send_message(chat_id, runtime.pack.coordinator_id,
                "已记录补充信息。请处理待回复问题，或继续当前任务。", update.task_id)
            return
    intent, pack, task, answer = interpret_message(text, runtime)
    if intent == "configure":
        if runtime is None:
            runtime = build_runtime(pack)
            st.session_state.runtime = runtime
            for role, content in st.session_state.intake_messages:
                runtime.workflow.send_message(runtime.group_id,
                    USER if role == "user" else pack.coordinator_id, content)
            st.session_state.intake_messages = []
        else:
            runtime = update_team(runtime, pack)
            runtime.workflow.send_message(runtime.group_id, USER, text)
        members = "\n".join(f"- **{r.role}**（{r.agent_id}）：{r.prompt}" for r in pack.roles)
        runtime.workflow.send_message(runtime.group_id, pack.coordinator_id,
            "团队已就绪，成员职责如下：\n\n" + members + "\n\n可以直接发送任务或继续调整成员职责。")
        if task.strip():
            receive_update(runtime, runtime.workflow.start_task(runtime.group_id, USER, task, pack.coordinator_id))
            st.session_state.auto_run = True
    elif runtime is None:
        st.session_state.intake_messages.append(("assistant", answer or "请说明需要完成的工作及成员职责。"))
    elif intent == "task":
        # 已有团队的任务保留用户本次发送的完整原文与附件，避免提取时遗漏约束。
        receive_update(runtime, runtime.workflow.start_task(runtime.group_id, USER, text, runtime.pack.coordinator_id))
        st.session_state.auto_run = True
    else:
        runtime.workflow.send_message(runtime.group_id, USER, text)
        runtime.workflow.advance_chat(runtime.group_id, USER)


def composer():
    payload = st.chat_input("发送消息，或添加.md/.txt文件", key="message",
        accept_file="multiple", file_type=["md", "txt"], max_upload_size=1,
        disabled=st.session_state.auto_run)
    if payload is not None:
        try:
            with st.spinner("正在处理消息…"):
                accept_message(payload)
            st.rerun()
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
            st.error(f"本次消息未能处理：{error}。可以修改后重新发送。")


def receive_update(runtime, update):
    """接收workflow/engine.py返回的update，保存run并更新页面状态。"""
    st.session_state.active_task = update
    run = runtime.workflow.get_run(update.task_id)
    save_run(runtime.root, run)
    if update.status in FINISHED_TASKS:
        st.session_state.auto_run = False
        if update.task_id not in st.session_state.completed:
            runtime.workflow.send_message(runtime.group_id, runtime.pack.coordinator_id,
                f"{STATES[run.status]}：{run.summary or run.error or '请查看执行记录。'}", run.task_id)
            st.session_state.completed.add(update.task_id)
            save_run(runtime.root, runtime.workflow.get_run(update.task_id))
    elif update.status == "waiting_for_user":
        st.session_state.auto_run = False


def reply(runtime, question, kind, text=None):
    """将用户回复交给workflow/engine.py:submit_reply，再由原Agent继续处理。"""
    update = runtime.workflow.submit_reply(HumanReply(question.task_id, question.request_id,
        question.conversation_id, USER, kind, text))
    if kind != "answer":
        runtime.workflow.send_message(question.conversation_id, USER,
            {"approve": "批准本次操作", "reject": "拒绝本次操作", "cancel": "取消本次询问"}[kind], question.task_id)
    receive_update(runtime, update)
    st.session_state.auto_run = update.status == "running"


def pending_requests(runtime, chat_id):
    update = st.session_state.active_task
    if not update:
        return
    for question in update.pending_requests:
        if question.conversation_id != chat_id:
            chat = runtime.workflow.conversations[question.conversation_id]
            agent = next((p.participant_id for p in chat.participants if p.kind == "agent"), None)
            target = "group" if chat.kind == "group" else agent
            st.info("其他会话中有待处理的问题。")
            st.button("前往待回复会话", key="goto-" + question.request_id,
                      on_click=lambda value=target: st.session_state.update(chat=value))
            continue
        st.info(question.prompt)
        if question.kind == "approval":
            columns = st.columns(2)
            for column, label, kind in zip(columns, ("批准", "拒绝"), ("approve", "reject")):
                if column.button(label, key=kind + question.request_id):
                    reply(runtime, question, kind)
                    st.rerun()
        else:
            with st.form("answer-" + question.request_id):
                answer = st.text_area("回复内容", key="answer-text-" + question.request_id)
                columns = st.columns(2)
                submit = columns[0].form_submit_button("提交回复")
                cancel = columns[1].form_submit_button("取消本次询问")
            if cancel:
                reply(runtime, question, "cancel")
                st.rerun()
            if submit:
                if not answer.strip():
                    st.warning("请填写回复内容。")
                else:
                    reply(runtime, question, "answer", answer)
                    st.rerun()


def show_artifacts(runtime, run):
    for ref in run.artifacts:
        with st.expander(f"产物：{ref.owner_agent_id} / {ref.name}"):
            try:
                content = runtime.services.local_tools.read_evidence(run.task_id, ref.artifact_id)
                text = content.decode("utf-8")
                if ref.media_type == "text/markdown":
                    st.markdown(text)
                elif ref.media_type == "text/html":
                    # 只把可信外壳交给Streamlit；模型HTML位于无same-origin权限的内层iframe。
                    frame = ('<iframe sandbox="allow-scripts" referrerpolicy="no-referrer" '
                             'style="width:100%;height:460px;border:0" srcdoc="'
                             + escape(text, quote=True) + '"></iframe>')
                    st.iframe(frame, height=480)
                    st.code(text, language="html")
                else:
                    st.code(text, language="python" if ref.name.endswith(".py") else "text")
                st.download_button("下载", content, file_name=PurePosixPath(ref.name).name,
                    mime=ref.media_type, key=f"artifact-{run.task_id}-{ref.artifact_id}")
            except (OSError, ValueError, KeyError, UnicodeError) as error:
                st.error(f"产物读取失败：{error}")


def show_run(runtime, task_id):
    run = runtime.workflow.get_run(task_id)
    st.caption(f"任务：{task_id} · {STATES[run.status]}")
    if run.error:
        st.error(run.error)
    if run.status in FINISHED_TASKS:
        show_artifacts(runtime, run)
    with st.expander("查看模块执行记录"):
        st.write("子任务")
        st.dataframe([dict(编号=item.subtask_id, 委派者=item.delegator_id, 执行者=item.assignee_id,
            状态=item.status, 目标=item.goal, 结果=item.summary or item.negotiation_note or "")
            for item in run.subtasks], hide_index=True)
        st.write("工具调用记录")
        for record in run.tool_records:
            st.json(asdict(record.request), expanded=False)
            st.json(asdict(record.result), expanded=False)
        st.write("记忆更新")
        for update in run.memory_updates:
            st.write(f"{update.agent_id}：{update.summary}")
            for entry in runtime.services.memory.read_entries(update.agent_id, update.changed_memory_ids):
                st.caption(entry.lesson)
        for error in run.memory_errors:
            st.warning(error)
        elapsed = (run.final_output_at - run.assigned_at).total_seconds() if run.final_output_at else None
        st.write({"执行总耗时（秒，含人工等待）": elapsed, "人工等待（秒）": run.human_wait_seconds})
        st.download_button("下载运行记录", run_json(run), file_name=f"{task_id}.json",
                           mime="application/json", key="run-" + task_id)
    if run.status in FINISHED_TASKS:
        with st.expander("按验收条件检查"):
            st.caption("任务结束状态不等于质量合格。填写明确条件后，才会计算本任务的规则检查结果。")
            with st.form("evaluate-" + task_id):
                raw = st.text_area("验收条件JSON数组", "[]", key="criteria-" + task_id,
                    help='示例：[{"criterion_id":"file","description":"报告存在","scope":"goal",'
                         '"rule":"artifact_exists","expected":"tasks/本任务编号/report.md"}]')
                submitted = st.form_submit_button("检查本任务")
            if submitted:
                try:
                    criteria = tuple(Criterion(**item) for item in json.loads(raw))
                    if not criteria:
                        raise ValueError("请先填写验收条件。")
                    case = EvaluationCase(task_id, run.goal, criteria)
                    st.session_state.evaluations[task_id] = runtime.evaluator.evaluate_case(
                        case, run, runtime.services.local_tools.read_evidence)
                except (ValueError, TypeError, KeyError, OSError) as error:
                    st.error(f"条件或检查有误：{error}")
            if task_id in st.session_state.evaluations:
                st.json(asdict(st.session_state.evaluations[task_id]))


def main():
    st.set_page_config(page_title="多Agent协作平台", layout="wide")
    initialize_state()
    if "runtime" not in st.session_state:
        st.title("多Agent协作平台")
        with st.chat_message("assistant"):
            st.markdown("你好，可以直接发送工作需求或成员职责，也可以上传文本文件。我会据此组织团队并协作处理。")
        for role, text in st.session_state.intake_messages:
            with st.chat_message(role):
                st.markdown(text)
        composer()
        return
    runtime = st.session_state.runtime
    workflow = runtime.workflow
    names = {USER: "你", **{item.agent_id: item.role for item in runtime.pack.roles}}
    with st.sidebar:
        st.header(runtime.pack.title)
        chat = st.radio("会话", ["group", *[item.agent_id for item in runtime.pack.roles]],
            format_func=lambda value: "项目群聊" if value == "group" else "私聊 · " + names[value], key="chat")
        st.caption(f"输出目录：{runtime.root}")
        with st.expander("当前能力与限制", expanded=False):
            for name, value in runtime.capabilities.items():
                st.write(f"**{name}**：{value}")
            st.caption("对话和任务暂停状态保存在当前页面会话中；重启服务后不会自动恢复。文件、记忆和运行记录保存在磁盘。")
        if st.button("新建团队"):
            for key in list(st.session_state):
                del st.session_state[key]
            st.rerun()
    chat_id = runtime.group_id if chat == "group" else workflow.direct_conversation(USER, chat).conversation_id
    st.title("项目群聊" if chat == "group" else f"与{names[chat]}私聊")
    for message in workflow.read_messages(chat_id, USER):
        with st.chat_message("user" if message.sender_id == USER else "assistant"):
            st.caption(names.get(message.sender_id, message.sender_id))
            st.markdown(message.text)
    update = st.session_state.active_task
    if update:
        st.write(f"当前任务：{STATES[update.status]}")
        if update.status == "running":
            columns = st.columns(2)
            if columns[0].button("继续执行", disabled=st.session_state.auto_run):
                st.session_state.auto_run = True
            if columns[1].button("暂停自动推进", disabled=not st.session_state.auto_run):
                st.session_state.auto_run = False
        pending_requests(runtime, chat_id)
    composer()
    if chat == "group":
        for task_id in reversed(tuple(workflow.runs)):
            if workflow.runs[task_id].group_id == runtime.group_id:
                show_run(runtime, task_id)
    if st.session_state.auto_run and st.session_state.active_task:
        task_id = st.session_state.active_task.task_id
        with st.status("后端正在执行…", expanded=True) as status:
            def progress(run):
                save_run(runtime.root, run)
                if run.tool_records:
                    latest = run.tool_records[-1]
                    status.update(label=f"{latest.request.agent_id} · {latest.request.tool_name} · {latest.result.status}")
            workflow.on_update = progress
            try:
                receive_update(runtime, workflow.run_until_blocked(task_id, USER))
            except (OSError, RuntimeError, ValueError, KeyError) as error:
                st.session_state.auto_run = False
                st.error(f"推进失败：{error}")
            finally:
                workflow.on_update = None
        st.rerun()


if __name__ == "__main__":
    main()

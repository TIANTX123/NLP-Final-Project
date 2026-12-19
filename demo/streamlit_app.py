"""通过群聊和私聊操作v1接口的模拟实现。"""

import streamlit as st

from contracts import HumanReply
from demo.evaluate import DemoEvaluator
from demo.scenarios import (
    AGENTS, COMPARE, SCENARIOS, USER, build_demo, make_case, open_group, publish_run,
)
from demo.workflow import FINISHED_TASKS


GROUP = "group"
CHAT_NAMES = {GROUP: "项目群聊", **{agent.agent_id: f"私聊 · {agent.role}" for agent in AGENTS}}
SPEAKERS = {USER: "你", **{agent.agent_id: f"{agent.role} Agent" for agent in AGENTS}}
STATES = {
    "running": "进行中", "waiting_for_user": "等待回复", "completed": "已完成",
    "partial": "部分完成", "failed": "失败", "cancelled": "已取消",
}


def conversation_id(workflow, chat):
    if chat == GROUP:
        return st.session_state.group_id
    return workflow.direct_conversation(USER, chat).conversation_id


def task_goal(text):
    def normalize(value):
        return "".join(value.casefold().split()).rstrip("。.!！")
    return next((goal for goal in SCENARIOS if normalize(text) == normalize(goal)), None)


def current_request(update, chat_id, kind):
    if update is None:
        return None
    return next((question for question in update.pending_requests
                 if question.conversation_id == chat_id and question.kind == kind), None)


def receive_update(workflow, update):
    st.session_state.active_task = update
    if update.status not in FINISHED_TASKS:
        return
    # 只在任务结束时发送一次交付消息，后续重绘从聊天记录读取。
    run = publish_run(workflow, update.task_id)
    message = workflow.send_message(
        st.session_state.group_id, "coordinator",
        f"{STATES[run.status]} · {run.summary or run.error or '任务已结束。'}", run.task_id,
    )
    st.session_state.deliveries[message.message_id] = run


def send_reply(workflow, question, kind, text=None):
    workflow.submit_reply(HumanReply(
        question.task_id, question.request_id, question.conversation_id, USER, kind, text,
    ))
    if question.kind == "approval":
        workflow.send_message(
            question.conversation_id, USER, {"approve": "批准模拟推送", "reject": "拒绝模拟推送"}[kind],
            question.task_id,
        )
    elif kind == "cancel":
        workflow.send_message(question.conversation_id, USER, "取消范围确认", question.task_id)
    elif text.strip().lower() in {"windows", "linux"}:
        st.session_state.platforms[question.task_id] = text.strip().lower()
    receive_update(workflow, workflow.run_until_blocked(question.task_id, USER))


def send_text(workflow, chat, chat_id, text):
    update = st.session_state.active_task
    clarification = current_request(update, chat_id, "clarification")
    if clarification:
        send_reply(workflow, clarification, "answer", text)
        return True
    goal = task_goal(text)
    if chat == GROUP and goal:
        if update and update.status not in FINISHED_TASKS:
            st.warning("请先处理当前任务的待答问题。")
            return False
        workflow.agents.push_failure = st.session_state.push_failure
        update = workflow.start_task(chat_id, USER, goal, "coordinator")
        receive_update(workflow, workflow.run_until_blocked(update.task_id, USER))
    else:
        workflow.send_message(chat_id, USER, text)
        workflow.advance_chat(chat_id, USER)
    return True


def show_artifacts(workflow, run):
    for ref in run.artifacts:
        content = workflow.local.read_evidence(run.task_id, ref.artifact_id)
        with st.expander(ref.name):
            if ref.media_type == "text/markdown":
                st.markdown(content.decode())
            else:
                st.code(content.decode(), language="python" if ref.name.endswith(".py") else None)
            st.download_button("下载文件", content, file_name=ref.name, mime=ref.media_type, key=ref.artifact_id)


def show_inspection(workflow, run, final=False):
    with st.expander("查看模块执行记录"):
        st.markdown("**A / B · 子任务与委派**")
        for step in run.subtasks:
            st.text(f"{step.delegator_id} → {step.assignee_id} · {step.goal} · {step.status}")
            if step.negotiation_note:
                st.caption(step.negotiation_note)
        st.markdown("**C / D · 工具调用**")
        if not run.tool_records:
            st.caption("暂无工具调用。")
        for row in run.tool_records:
            request, result = row.request, row.result
            _, service = workflow.tools.get(request.tool_name, (None, None))
            owner = "C" if service is workflow.local else "D"
            st.text(f"{owner} · {request.agent_id} · {request.tool_name} · {result.status}")
            st.json({
                "操作编号": request.action_id, "输入": request.arguments, "结果": result.data,
                "产物": [ref.name for ref in result.artifacts], "错误": result.error,
            }, expanded=False)
        if final:
            st.markdown("**C · 记忆**")
            st.write(f"取回经验数：{len(run.recalled_memory_ids)}")
            for entry in workflow.memory.entries.values():
                if entry.memory_id in run.recalled_memory_ids:
                    st.text(f"{entry.agent_id} · {entry.lesson}")
            for update in run.memory_updates:
                if update.changed_memory_ids:
                    st.text(f"{update.agent_id} · {update.summary}")
            st.markdown("**D · 模拟评测**")
            result = DemoEvaluator().evaluate_case(
                make_case(run.goal, st.session_state.platforms.get(run.task_id, "windows")),
                run, workflow.local.read_evidence,
            )
            st.write(f"总体目标：{'通过' if result.goal_passed else '未达成'}")
            st.write(f"子任务：{result.subtasks_passed}/{result.subtasks_total}")
            if result.elapsed_seconds is not None:
                st.write(f"执行时间：{result.elapsed_seconds:.3f}秒（含人工等待{result.human_wait_seconds:.3f}秒）")
            for check in result.checks:
                st.text(f"{'通过' if check.passed else '未通过'} · {check.evidence}")


def show_batch():
    with st.sidebar.expander("联调工具"):
        st.checkbox("模拟推送失败", key="push_failure")
        if st.button("运行批量评测"):
            batch = build_demo()

            def answer(question):
                clarification = question.kind == "clarification"
                return HumanReply(
                    question.task_id, question.request_id, question.conversation_id, USER,
                    "answer" if clarification else "approve", "Windows" if clarification else None,
                )

            st.session_state.batch_result = DemoEvaluator().run_suite(
                tuple(make_case(goal) for goal in SCENARIOS), batch, batch.local.read_evidence, answer,
            )
        result = st.session_state.get("batch_result")
        if result is not None:
            st.write(f"总体目标完成率：{result.goal_completion_rate:.0%}")
            st.write(f"子任务完成率：{result.subtask_completion_rate:.0%}")
            for goal, case in zip(SCENARIOS, result.cases):
                st.caption(f"{goal} · {'通过' if case.goal_passed else '未通过'} · {case.elapsed_seconds or 0:.3f}秒")


def select_chat(chat):
    st.session_state.chat = chat


def show_conversation(workflow, chat, chat_id):
    update = st.session_state.active_task
    approval = current_request(update, chat_id, "approval")
    clarification = current_request(update, chat_id, "clarification")
    messages = workflow.read_messages(chat_id, USER)

    # 等待中的请求由Workflow投递到会话，按钮只挂在对应的那一条消息下。
    pending = approval or clarification
    prompt_id = next((message.message_id for message in reversed(messages)
                      if pending and message.task_id == pending.task_id
                      and message.sender_id != USER and message.text == pending.prompt), None)
    for message in messages:
        with st.chat_message("user" if message.sender_id == USER else "assistant"):
            st.caption(SPEAKERS.get(message.sender_id, message.sender_id))
            st.text(message.text)
            run = st.session_state.deliveries.get(message.message_id)
            if run is not None:
                show_artifacts(workflow, run)
                show_inspection(workflow, run, final=True)
            if message.message_id == prompt_id:
                if approval:
                    approve, reject = st.columns(2)
                    for column, label, kind in ((approve, "批准", "approve"), (reject, "拒绝", "reject")):
                        if column.button(label, key=f"{approval.request_id}-{kind}"):
                            send_reply(workflow, approval, kind)
                            st.rerun()
                elif st.button("取消确认", key=f"cancel-{clarification.request_id}"):
                    send_reply(workflow, clarification, "cancel")
                    st.rerun()

    if chat == GROUP and update and update.status not in FINISHED_TASKS:
        for question in update.pending_requests:
            if question.conversation_id != chat_id:
                direct = workflow.conversations[question.conversation_id]
                agent_id = next(member.participant_id for member in direct.participants if member.kind == "agent")
                st.button(f"前往{SPEAKERS[agent_id]}的私聊回复", key=f"open-{question.request_id}",
                          on_click=select_chat, args=(agent_id,))
        show_inspection(workflow, workflow.get_run(update.task_id))

    if chat == GROUP and not messages:
        st.caption("发送一条群消息，或试试下面的演示任务。")
    if chat == GROUP and (not update or update.status in FINISHED_TASKS):
        with st.expander("示例任务", expanded=not messages):
            for goal in SCENARIOS:
                if st.button(goal):
                    send_text(workflow, chat, chat_id, goal)
                    st.rerun()

    text = st.chat_input(
        "回复澄清问题" if clarification else "发送消息",
        key=f"composer-{chat}-{'reply' if clarification else 'message'}",
    )
    if text and text.strip() and send_text(workflow, chat, chat_id, text.strip()):
        st.rerun()


st.set_page_config(page_title="多Agent协作")
st.title("多Agent协作")
st.caption("本地模拟 · 固定任务、内存工作空间与模拟外部工具")
if "workflow" not in st.session_state:
    st.session_state.workflow = build_demo()
    st.session_state.group_id = open_group(st.session_state.workflow).conversation_id
    st.session_state.active_task = None
    st.session_state.deliveries = {}
    st.session_state.platforms = {}

st.sidebar.radio("会话", tuple(CHAT_NAMES), format_func=CHAT_NAMES.__getitem__, key="chat")
show_batch()
workflow = st.session_state.workflow
chat = st.session_state.chat
st.subheader(CHAT_NAMES[chat])
show_conversation(workflow, chat, conversation_id(workflow, chat))

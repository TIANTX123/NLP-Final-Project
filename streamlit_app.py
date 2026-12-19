"""真实项目页面：只调用A的Workflow及组装入口，不依赖demo模块。"""

from dataclasses import asdict
from html import escape
import json
import re
import hashlib
from pathlib import PurePosixPath, Path

import streamlit as st

from contracts import HumanReply, ToolRequest
from uuid import uuid4
from evaluation.metrics import collect_metrics, save_metrics
from evaluation.panel import program_check_summary
from evaluation.quality import evaluate_quality, load_quality, quality_status_html
from evaluation.service import Criterion, EvaluationCase
from workflow.bootstrap import USER, build_runtime, update_team
from workflow.intake import message_text, interpret_message
from workflow.records import save_run, run_json
from workflow.runtime import FINISHED_TASKS
from workflow.sessions import save_session, load_session, list_sessions, session_guard
from workflow.errors import SessionSaveError


STATES = {"running": "进行中", "waiting_for_user": "等待用户回复", "completed": "已结束",
          "partial": "部分完成", "failed": "失败", "cancelled": "已取消"}


def initialize_state():
    for key, value in {"active_task": None, "chat": "group", "auto_run": False,
                       "completed": set(), "evaluations": {}, "intake_messages": [], "deliveries": {}}.items():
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
            return True
        if chat != "group":
            workflow.send_message(chat_id, USER, text)
            workflow.advance_chat(chat_id, USER)
            return
        if update and update.status not in FINISHED_TASKS:
            workflow.send_message(chat_id, USER, text, update.task_id)
            workflow.send_message(chat_id, runtime.pack.coordinator_id,
                "已记录补充信息。请处理待回复问题，或继续当前任务。", update.task_id)
            return
    intake = interpret_message(text, runtime)
    intent, pack, task, answer = intake
    selection = getattr(intake, 'application', {})
    if selection.get('mode') == 'clarify':
        raise ValueError(answer or '请明确本次要修改的应用名称。')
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
            from workflow.applications import validate_selection
            selection = validate_selection(runtime.workflow, runtime.group_id, selection)
            update = runtime.workflow.start_task(runtime.group_id, USER, task, pack.coordinator_id)
            from workflow.applications import bind
            bind(runtime.workflow, update.task_id, selection)
            receive_update(runtime, update)
            st.session_state.auto_run = True
    elif runtime is None:
        st.session_state.intake_messages.append(("assistant", answer or "请说明需要完成的工作及成员职责。"))
    elif intent == "task":
        # 已有团队的任务保留用户本次发送的完整原文与附件，避免提取时遗漏约束。
        from workflow.applications import validate_selection
        selection = validate_selection(runtime.workflow, runtime.group_id, selection)
        update = runtime.workflow.start_task(runtime.group_id, USER, text, runtime.pack.coordinator_id)
        from workflow.applications import bind
        bind(runtime.workflow, update.task_id, selection)
        runtime.workflow.acceptance[update.task_id] = getattr(intake, 'acceptance', ())
        receive_update(runtime, update)
        st.session_state.auto_run = True
    else:
        runtime.workflow.send_message(runtime.group_id, USER, text)
        runtime.workflow.advance_chat(runtime.group_id, USER)


def composer():
    payload = st.chat_input("发送消息，或添加.md/.txt文件", key="message",
        accept_file="multiple", file_type=["md", "txt"], max_upload_size=1,
        disabled=st.session_state.auto_run or bool(st.session_state.get("save_error")))
    if payload is not None:
        try:
            with st.spinner("正在处理消息…"):
                runtime = st.session_state.get("runtime")
                if runtime is None:
                    accept_message(payload)
                    if "runtime" in st.session_state:
                        persist(st.session_state.runtime)
                else:
                    with session_guard(runtime):
                        saved = accept_message(payload)
                        if not saved:
                            persist(runtime)
            st.rerun()
        except SessionSaveError as error:
            pause_for_save(error)
            st.rerun()
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
            st.error(f"本次消息未能处理：{error}。可以修改后重新发送。")


def receive_update(runtime, update):
    """接收workflow/engine.py返回的update，保存run并更新页面状态。"""
    st.session_state.active_task = update
    run = runtime.workflow.get_run(update.task_id)
    if update.status in FINISHED_TASKS:
        st.session_state.auto_run = False
        if update.task_id not in st.session_state.completed:
            delivery = runtime.workflow.send_message(runtime.group_id, runtime.pack.coordinator_id,
                f"{STATES[run.status]}：{run.summary or run.error or '请查看执行记录。'}", run.task_id)
            st.session_state.deliveries[delivery.message_id] = run.task_id
            st.session_state.completed.add(update.task_id)
            try:
                save_metrics(runtime, update.task_id)
            except (OSError, ValueError, TypeError) as error:
                st.session_state.record_warning = f"指标导出暂未更新：{error}；任务成果已保留。"

    elif update.status == "waiting_for_user":
        st.session_state.auto_run = False
    try:
        save_run(runtime.root, runtime.workflow.get_run(update.task_id))
    except OSError:
        st.session_state.record_warning = "运行记录导出暂未更新；会话仍由独立快照保存。"


def reply(runtime, question, kind, text=None):
    """将用户回复交给workflow/engine.py:submit_reply，再由原Agent继续处理。"""
    try:
        with session_guard(runtime):
            update = runtime.workflow.submit_reply(HumanReply(question.task_id, question.request_id,
                question.conversation_id, USER, kind, text))
            if kind != "answer":
                runtime.workflow.send_message(question.conversation_id, USER,
                    {"approve": "批准本次操作", "reject": "拒绝本次操作", "cancel": "取消本次询问"}[kind], question.task_id)
            receive_update(runtime, update)
            persist(runtime)
        st.session_state.auto_run = update.status == "running"
    except SessionSaveError as error:
        pause_for_save(error)


def pause_for_save(error):
    st.session_state.auto_run = False
    st.session_state.save_error = str(error)
    runtime = st.session_state.get("runtime")
    if runtime and runtime.workflow.runs:
        st.session_state.active_task = runtime.workflow._update(next(reversed(runtime.workflow.runs)), USER)


def retry_save_only():
    """只保存当前内存，不调用模型、工具或推进任务。"""
    runtime = st.session_state.runtime
    with session_guard(runtime):
        update = st.session_state.active_task
        if update and runtime.workflow.runs[update.task_id].status in FINISHED_TASKS:
            receive_update(runtime, runtime.workflow._update(update.task_id, USER))
        persist(runtime)
    st.session_state.pop("save_error", None)
    st.session_state.auto_run = False


def pending_requests(runtime, chat_id):
    if st.session_state.get("save_error"):
        return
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
        if question.kind == "approval":
            run = runtime.workflow.runs[question.task_id]
            pending = run.waiting[question.request_id]
            action = pending.action
            actor = runtime.workflow.directory[run.steps[question.subtask_id].assignee_id].role
            if action and action.tool_name != "share_artifact":
                labels = {"create_file": "创建文件", "update_file": "修改文件", "delete_file": "删除文件",
                          "git_push": "发布到远端仓库", "run_script": "运行程序", "test_script": "运行测试"}
                st.info(f"{actor}请求{labels.get(action.tool_name, '执行一项操作')}，请确认。")
                with st.expander("查看本次操作详情"):
                    st.text(question.prompt)
                    st.json(action.arguments)
            else:
                st.info(question.prompt)
        else:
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


def persist(runtime):
    save_session(runtime, st.session_state.deliveries)


def render_text(text, names):
    if "附件：" in text:
        chunks = re.split(r"(?m)^附件：([^\n]+)\n---\n", text)
        if chunks[0].strip():
            st.markdown(chunks[0])
        for i in range(1, len(chunks), 2):
            with st.expander("📄 " + chunks[i], expanded=False):
                with st.container(height=240):
                    st.text(chunks[i + 1].rsplit("\n---", 1)[0])
        return
    display = text
    for key, name in names.items():
        if key != USER:
            display = re.sub(r"(?<![\w/.-])" + re.escape(key) + r"(?![\w/.-])", lambda _: name, display)
    if any(token in display for token in ("share_artifact", "artifact_id", "handoffs/", "工具：")):
        st.markdown("成员更新了交接或执行进展，详情已保留。")
        with st.expander("查看详细消息"):
            st.text(display)
    else:
        st.markdown(display)


def show_artifacts(runtime, run):
    grouped = {}
    for ref in run.artifacts:
        try:
            content = runtime.services.local_tools.read_evidence(run.task_id, ref.artifact_id)
            key = (PurePosixPath(ref.name).name, hashlib.sha256(content).hexdigest())
            if key in grouped:
                grouped[key][2].append(ref)
            else:
                grouped[key] = (ref, content, [ref])
        except (OSError, ValueError, KeyError) as error:
            st.error(f"产物读取失败：{error}")
    counts = {}
    versions = {}
    for ref, _, _ in grouped.values():
        name = PurePosixPath(ref.name).name
        counts[name] = counts.get(name, 0) + 1
    for ref, content, copies in grouped.values():
        name = PurePosixPath(ref.name).name
        versions[name] = versions.get(name, 0) + 1
        label = name + (f" · 交付版本{versions[name]}" if counts[name] > 1 else "")
        with st.expander("文件：" + label):
            st.download_button("下载文件", content, file_name=PurePosixPath(ref.name).name,
                mime=ref.media_type, key=f"artifact-{run.task_id}-{ref.artifact_id}")
            preview, source, info = st.tabs(["预览", "源码", "文件信息"])
            text = content.decode("utf-8")
            with preview:
                if ref.media_type == "text/html":
                    frame = ('<iframe sandbox="allow-scripts" referrerpolicy="no-referrer" '
                        'style="width:100%;height:460px;border:0" srcdoc="' + escape(text, quote=True) + '"></iframe>')
                    st.iframe(frame, height=480)
                else:
                    with st.container(height=320):
                        if ref.media_type == "text/markdown":
                            st.markdown(text)
                        else:
                            st.text(text)
            with source:
                with st.container(height=320):
                    st.code(text, language="html" if ref.media_type == "text/html" else "python" if ref.name.endswith(".py") else "text")
            with info:
                st.caption(f"{len(content)}字节 · {len(copies)}个相同内容的交付副本")
                for copy in copies:
                    st.text(f"{runtime.workflow.directory.get(copy.owner_agent_id).role if copy.owner_agent_id in runtime.workflow.directory else copy.owner_agent_id}：{copy.name}")


def show_metrics(runtime, run):
    report = collect_metrics(runtime, run.task_id)
    left, right = st.columns(2)
    left.markdown(f"**程序核查通过率**：{program_check_summary(report, run)['value']}")
    text, action = left.columns([2, 1])
    quality = load_quality(runtime, run.task_id)
    if quality is None:
        text.markdown("**质量评估（LLM）**")
    else:
        text.markdown(f"**质量评估（LLM）**：{quality_status_html(quality)}", unsafe_allow_html=True)
    if action.button("评估质量" if quality is None else "重新评估", key="quality-" + run.task_id):
        try:
            with st.spinner("正在评估质量…"):
                evaluate_quality(runtime, run.task_id)
        except (OSError, ValueError, TypeError, KeyError) as error:
            st.session_state.record_warning = f"质量评估暂未保存：{error}；任务成果已保留。"
        st.rerun()
    left.caption(f"执行结束{report['subtasks_executed']}项，待验证{report['subtasks_unverified']}项；总体目标：" + {'passed':'验收通过','failed':'未通过','unverified':'待验证'}[report['goal_status']])
    seconds = report['elapsed_seconds']
    right.metric("执行时间", f"{seconds:.1f}秒" if seconds is not None else "未生成最终输出")
    right.caption(f"含人工等待{report['human_wait_seconds']:.1f}秒" +
                  (f"；实际运行{report['observed_seconds']:.1f}秒" if seconds is None and report['observed_seconds'] is not None else ""))
    group = runtime.workflow.runs[run.task_id].group_id
    reports = [collect_metrics(runtime, key) for key, item in runtime.workflow.runs.items()
               if item.group_id == group and item.status in FINISHED_TASKS]
    done = sum(item['goal_status'] == 'passed' for item in reports)
    waiting = sum(item['goal_status'] == 'unverified' for item in reports)
    st.caption(f"本会话总体目标验收：{done}/{len(reports)} 通过" + (f"，其中{waiting}项待验证。" if waiting else "。"))
    with st.expander("查看验收依据"):
        if quality is not None:
            st.markdown(f"**质量评估（LLM）**：{quality_status_html(quality)}", unsafe_allow_html=True)
            st.caption(quality['evidence'])
        st.caption("仅用本地程序核对已有证据，不新增模型调用，也不重新运行工具。程序检查通过只说明所列规则满足；内容质量和未覆盖功能不据此推断。证据不足自动记为未验证，不需要逐项人工确认。从未运行核查且未验证的子任务不计入通过率，单独注明；运行过核查但没有得出结论的仍计入。")
        if report['subtask_checks']:st.dataframe(report['subtask_checks'],hide_index=True)
        if report['checks']:st.dataframe(report['checks'],hide_index=True)
        else:st.write("尚无明确的总体目标判定规则；不推断整体质量通过。")
        st.caption("下载文件为导出口径：未验证项仍在分母，比例可能与面板不同。")
        st.download_button("下载任务指标", json.dumps(report, ensure_ascii=False, indent=2),
            file_name=f"{run.task_id}-metrics.json", mime="application/json", key='metrics-' + run.task_id)


def show_applications(runtime, run):
    from workflow.applications import catalog
    binding = runtime.workflow.application_tasks.get(run.task_id, {})
    application_id = binding.get('application_id')
    formal = next((a for a in catalog(runtime.workflow, runtime.workflow.runs[run.task_id].group_id)
                   if a['application_id'] == application_id), None)
    seen = {}
    if formal:
        st.caption('正式应用：' + formal['name'] + '；当前任务绑定该应用，升级沿用其原数据。')
        seen[(formal['publisher_id'],formal['runtime_app_id'])] = None
    else:
        legacy = any(r.request.tool_name == 'start_app' for r in run.tool_records)
        if legacy:
            st.caption('此任务只有未登记的旧实例或测试实例，不作为正式应用交付；请明确接管哪一个旧实例。')
    tests = [(r.request.agent_id,r.request.arguments['app_id']) for r in run.tool_records
             if r.request.tool_name == 'start_app' and
             (not formal or (r.request.agent_id,r.request.arguments['app_id']) not in seen)]
    if tests:
        with st.expander('测试/旧实例记录（独立数据，不是正式交付）'):
            for owner, name in dict.fromkeys(tests):st.text(f'{owner}: {name}')
    for (owner, app_id), result in seen.items():
        with st.container(border=True):
            st.write(f"应用：{app_id} · {runtime.display_names.get(owner, owner) if hasattr(runtime, 'display_names') else owner}")
            if formal and formal.get('web_check'):
                status_text={'passed':'页面加载和脚本检查通过；不等于全部业务交互验收通过','failed':'页面检查未通过，请查看执行记录并修复','unverified':'浏览器检查未完成，不能认定页面可用','not_applicable':'首页非HTML，请按API业务测试验收'}
                st.caption(status_text.get(formal['web_check']['status'],'页面检查状态未知'))
            key = (str(runtime.root), owner, app_id)
            cache = st.session_state.setdefault('app_status_cache', {})
            if key not in cache or st.button("刷新应用状态", key=f"app-refresh-{run.task_id}-{owner}-{app_id}"):
                query = ToolRequest(run.task_id, 'ui-status', uuid4().hex, owner, 'app_status', {'app_id':app_id})
                cache[key] = runtime.services.local_tools.execute(query)
            current = cache[key]
            if current.status == 'succeeded':
                st.caption(f"状态：{current.data.get('state')}；业务数据保留：{current.data.get('data_retained')}")
                if current.data.get('url'):
                    st.link_button("打开应用", current.data['url'])
            else:
                st.warning(current.error or '应用状态未能确认')

def show_run(runtime, task_id):
    run = runtime.workflow.get_run(task_id)
    st.caption(f"任务：{task_id} · {STATES[run.status]}")
    target = runtime.workflow.application_tasks.get(task_id, {}).get('application_id')
    application = runtime.workflow.applications.get(target)
    if application:
        st.caption('本次处理应用：' + application['name'])
    if run.error:
        st.error(run.error)
    if run.status in FINISHED_TASKS:
        show_metrics(runtime, run)
        show_applications(runtime, run)
        show_artifacts(runtime, run)
    with st.expander("查看模块执行记录"):
        st.write("子任务")
        st.dataframe([dict(编号=item.subtask_id, 委派者=runtime.workflow.directory[item.delegator_id].role if item.delegator_id in runtime.workflow.directory else "你", 执行者=runtime.workflow.directory[item.assignee_id].role if item.assignee_id in runtime.workflow.directory else item.assignee_id,
            状态=item.status, 目标=item.goal, 结果=item.summary or item.negotiation_note or "")
            for item in run.subtasks], hide_index=True)
        st.write("工具调用记录")
        for record in run.tool_records:
            st.json(asdict(record.request), expanded=False)
            st.json(asdict(record.result), expanded=False)
        st.write("记忆更新")
        for update in run.memory_updates:
            st.write(f"{getattr(runtime, 'display_names', {}).get(update.agent_id, update.agent_id)}：{update.summary}")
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
            st.caption("任务结束状态不等于质量合格。可填写明确条件做规则检查。")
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
                    with session_guard(runtime):
                        runtime.workflow.acceptance[task_id] = [dict(description=c.description,
                            rule=c.rule if c.rule in {'artifact_exists','artifact_equals','artifact_contains','tool_succeeded'} else 'manual',
                            expected=c.expected) for c in criteria]
                        persist(runtime)
                        save_metrics(runtime, task_id)
                    st.rerun()
                except (ValueError, TypeError, KeyError, OSError) as error:
                    st.error(f"条件或检查有误：{error}")
            if task_id in st.session_state.evaluations:
                st.json(asdict(st.session_state.evaluations[task_id]))


def main():
    st.set_page_config(page_title="多Agent协作平台", layout="wide")
    initialize_state()
    if st.session_state.get("save_error"):
        st.warning(st.session_state.save_error)
        if st.button("重试保存"):
            try:
                retry_save_only()
                st.rerun()
            except (OSError, RuntimeError, ValueError) as error:
                st.error(f"暂时无法保存：{error}")
    if st.session_state.get("record_warning"):
        st.caption(st.session_state.record_warning)
    if st.session_state.get("run_error"):
        st.error(st.session_state.run_error)
    with st.sidebar:
        sessions = list_sessions(Path(__file__).resolve().parent / "runs")
        if sessions:
            selected = st.selectbox("保存的会话", range(len(sessions)),
                format_func=lambda i: sessions[i][1] + " · " + sessions[i][0].name[-8:])
            if st.button("打开会话", disabled=bool(st.session_state.get("save_error"))):
                try:
                    runtime = load_session(sessions[selected][0])
                    st.session_state.runtime = runtime
                    st.session_state.pop("run_error", None)
                    st.session_state.chat = "group"
                    st.session_state.auto_run = False
                    st.session_state.deliveries = runtime.deliveries
                    st.session_state.completed = {key for key, run in runtime.workflow.runs.items() if run.status in FINISHED_TASKS}
                    st.session_state.active_task = runtime.workflow._update(next(reversed(runtime.workflow.runs)), USER) if runtime.workflow.runs else None
                    persist(runtime)
                    st.rerun()
                except SessionSaveError as error:
                    pause_for_save(error)
                    st.rerun()
                except (OSError, ValueError, KeyError, RuntimeError) as error:
                    st.error(f"会话打开失败：{error}")
    if "runtime" not in st.session_state:
        st.title("多Agent协作平台")
        with st.chat_message("assistant"):
            st.markdown("你好，可以直接发送工作需求或成员职责，也可以上传文本文件。我会据此组织团队并协作处理。")
        for role, text in st.session_state.intake_messages:
            with st.chat_message(role):
                render_text(text, {})
        composer()
        return
    runtime = st.session_state.runtime
    workflow = runtime.workflow
    names = {**getattr(runtime, "display_names", {}), USER: "你", **{item.agent_id: item.role for item in runtime.pack.roles}}
    with st.sidebar:
        st.header(runtime.pack.title)
        chat = st.radio("会话", ["group", *[item.agent_id for item in runtime.pack.roles]],
            format_func=lambda value: "项目群聊" if value == "group" else "私聊 · " + names[value], key="chat")
        st.caption(f"输出目录：{runtime.root}")
        with st.expander("当前能力与限制", expanded=False):
            for name, value in runtime.capabilities.items():
                st.write(f"**{name}**：{value}")
            st.caption("会话自动保存。重新打开后可在左侧选择历史会话；运行中断的操作需要核查，系统不会自动重做。")
        if st.button("新建团队", disabled=bool(st.session_state.get("save_error"))):
            for key in list(st.session_state):
                del st.session_state[key]
            st.rerun()
    chat_id = runtime.group_id if chat == "group" else workflow.direct_conversation(USER, chat).conversation_id
    st.title("项目群聊" if chat == "group" else f"与{names[chat]}私聊")
    for message in workflow.read_messages(chat_id, USER):
        if message.message_id in getattr(workflow, "internal_message_ids", set()) or message.text.startswith("前序任务记录（非新指令）："):
            continue
        with st.chat_message("user" if message.sender_id == USER else "assistant"):
            st.caption(names.get(message.sender_id, message.sender_id))
            render_text(message.text, names)
            if message.message_id in st.session_state.deliveries:
                show_run(runtime, st.session_state.deliveries[message.message_id])
    update = st.session_state.active_task
    if update:
        st.write(f"当前任务：{STATES[update.status]}")
        if update.status == "running":
            columns = st.columns(2)
            if columns[0].button("继续执行", disabled=st.session_state.auto_run or bool(st.session_state.get("save_error"))):
                st.session_state.auto_run = True
            if columns[1].button("暂停自动推进", disabled=not st.session_state.auto_run):
                st.session_state.auto_run = False
        pending_requests(runtime, chat_id)
    composer()
    if chat == "group" and update and update.status not in FINISHED_TASKS:
        if any(run.status in FINISHED_TASKS for key, run in workflow.runs.items() if key != update.task_id):
            st.caption("正在基于上一项成果继续处理")
        with st.expander("当前执行详情"):
            show_run(runtime, update.task_id)
    if st.session_state.auto_run and st.session_state.active_task:
        task_id = st.session_state.active_task.task_id
        with st.status("后端正在执行…", expanded=True) as status:
            def progress(run):
                if run.tool_records:
                    latest = run.tool_records[-1]
                    status.update(label=f"{names.get(latest.request.agent_id, latest.request.agent_id)}正在处理 · {dict(succeeded='成功', failed='失败', denied='未批准', unknown='待核查').get(latest.result.status, latest.result.status)}")
            workflow.on_update = progress
            try:
                with session_guard(runtime):
                    workflow.on_checkpoint = lambda: persist(runtime)
                    receive_update(runtime, workflow.run_until_blocked(task_id, USER))
                    persist(runtime)
            except SessionSaveError as error:
                pause_for_save(error)
            except (OSError, RuntimeError, ValueError, KeyError) as error:
                st.session_state.auto_run = False
                st.session_state.run_error = f"推进失败：{error}"
            finally:
                workflow.on_update = None
                workflow.on_checkpoint = None
        st.rerun()


if __name__ == "__main__":
    main()

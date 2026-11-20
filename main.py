"""A的界面入口。界面通过Workflow发送和读取数据。"""

from workflow.engine import Workflow


def run(workflow: Workflow) -> int:
    """接收workflow/engine.py:create_workflow(...)返回的workflow。

    将creator_id、kind、participants发送到workflow/engine.py:Workflow.open_conversation(...)，接收conversation。
    将conversation_id、sender_id、text、task_id（可选）发送到workflow/engine.py:Workflow.send_message(...)，接收message。
    将conversation_id、user_id发送到workflow/engine.py:Workflow.advance_chat(...)，接收新消息messages。
    将conversation_id、viewer_id发送到workflow/engine.py:Workflow.read_messages(...)，接收可见消息messages。
    将conversation_id、user_id、goal、coordinator_id发送到workflow/engine.py:Workflow.start_task(...)，接收update。
    将task_id（来自update.task_id）、user_id发送到workflow/engine.py:Workflow.run_until_blocked(...)，接收update。
    将用户答复组装为reply（HumanReply），发送到workflow/engine.py:Workflow.submit_reply(...)，接收update后继续推进。
    将退出码返回给命令行启动入口。
    """
    from contracts import HumanReply, Participant
    from workflow.runtime import FINISHED_TASKS

    agents = workflow.agents.list_agents()
    coordinator = workflow.agents.get_pack().coordinator_id
    conversation = workflow.open_conversation("user", "group", (
        Participant("user", "human"), *(Participant(item.agent_id, "agent") for item in agents)))
    print("输入任务开始执行；输入/quit退出。推荐使用Streamlit查看完整会话与产物。")
    while True:
        try:
            goal = input("任务> ").strip()
            if goal == "/quit":
                return 0
            if not goal:
                continue
            update = workflow.start_task(conversation.conversation_id, "user", goal, coordinator)
            while update.status not in FINISHED_TASKS:
                update = workflow.run_until_blocked(update.task_id, "user")
                for question in update.pending_requests:
                    print(question.prompt)
                    text = input("批准输入yes，拒绝输入no；澄清请直接回答> ")
                    kind = ("approve" if text.lower() == "yes" else "reject") if question.kind == "approval" else "answer"
                    workflow.submit_reply(HumanReply(question.task_id, question.request_id,
                        question.conversation_id, "user", kind, text if kind == "answer" else None))
            record = workflow.get_run(update.task_id)
            print(record.status, record.summary or record.error)
            for artifact in record.artifacts:
                print("产物：", artifact.owner_agent_id, artifact.name)
        except (EOFError, KeyboardInterrupt):
            return 0
        except (OSError, RuntimeError, ValueError) as error:
            print("执行失败：", error)


if __name__ == "__main__":
    from workflow.bootstrap import build_runtime, pack_from_dict, role_presets
    runtime = build_runtime(pack_from_dict(role_presets()[0]))
    raise SystemExit(run(runtime.workflow))

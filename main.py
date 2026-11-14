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
    raise NotImplementedError("命令行界面待接入。")


if __name__ == "__main__":
    raise SystemExit("接口骨架已就绪，命令行和业务模块待接入。")

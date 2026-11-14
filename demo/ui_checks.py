"""通过真实Streamlit组件检查聊天演示的交互。"""

from pathlib import Path
from streamlit.testing.v1 import AppTest
from demo.scenarios import CLEAN, COMPARE, FOLLOW_UP

app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), default_timeout=15)

def verified():
    assert not app.exception, [error.message for error in app.exception]
    return app

def send(text):
    app.chat_input[0].set_value(text).run()
    verified()

def click(label):
    next(item for item in app.button if item.label == label).click().run()
    verified()

def select(chat):
    app.radio[0].set_value(chat).run()
    verified()

def state():
    return app.session_state.active_task

def texts():
    return [item.value for item in app.text]

def markdown():
    return " ".join(item.value for item in app.markdown)

def check_chat():
    app.run()
    verified()
    assert len(app.chat_input) == 1 and not app.tabs
    send("大家好")
    assert len(app.chat_message) == 4
    select("researcher")
    send("私聊验证")
    assert len(app.chat_message) == 2
    select("writer")
    assert "私聊验证" not in texts()
    select("group")
    assert "私聊验证" not in texts()
    send(COMPARE)
    task_id = state().task_id
    assert state().status == "waiting_for_user"
    assert all("请输入 Windows" not in message for message in texts())
    click("前往检索 Agent的私聊回复")
    assert app.session_state.chat == "researcher"
    assert "请输入 Windows" in " ".join(texts())
    assert app.chat_input[0].placeholder == "回复澄清问题"
    send("macOS")
    assert state().task_id == task_id and state().status == "waiting_for_user"
    send("Linux")
    assert state().task_id == task_id and state().status == "completed"
    assert "Alpha: Python 3.11" not in markdown()
    select("group")
    assert "Alpha: Python 3.11" in markdown()
    assert "Linux" not in texts()
    assert sum("已生成安装要求摘要" in text for text in texts()) == 1

    send(CLEAN)
    assert state().status == "waiting_for_user" and not app.session_state.workflow.external.pushes
    select("writer")
    assert not any(item.label == "批准" for item in app.button)
    select("group")
    click("批准")
    assert state().status == "completed"
    assert len(app.session_state.workflow.external.pushes) == 1
    assert any(item.value.strip() == "alpha\nbeta" for item in app.code)
    assert not any(item.label == "批准" for item in app.button)
    send(FOLLOW_UP)
    click("拒绝")
    assert state().status == "partial"
    assert len(app.session_state.workflow.external.pushes) == 1
    assert any(item.value.strip() == "beta\ngamma" for item in app.code)
    assert any("先检查输入格式" in text for text in texts())
    assert any("未达成" in text for text in (item.value for item in app.markdown))
    app.checkbox[0].check().run()
    verified()
    send(CLEAN)
    click("批准")
    assert state().status == "partial"
    assert any("模拟远端不可用" in text for text in texts())
    click("运行批量评测")
    assert app.session_state.batch_result.goal_completion_rate == 1
    assert app.session_state.batch_result.subtask_completion_rate == 1
    assert len(app.session_state.workflow.external.pushes) == 2
    print("PASS: chat-only routing, private replies, inline approvals, delivered artifacts, memory trace, and isolated batch evaluation")



if __name__ == "__main__":
    check_chat()

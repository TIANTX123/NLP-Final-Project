"""用项目Python运行本文件即可打开Streamlit；可用NLP_PROJECT_PYTHON指定解释器。"""
import os
from pathlib import Path
import subprocess
import sys
import socket
import threading
import time
import urllib.request
import webbrowser


def main():
    root = Path(__file__).resolve().parent
    python = os.environ.get("NLP_PROJECT_PYTHON", sys.executable)
    check = subprocess.run([python, "-c", "import streamlit"], capture_output=True)
    if check.returncode:
        print(f"当前Python未安装Streamlit：{python}\n请用项目Python安装requirements.txt后运行本文件。")
        return 1
    directory = root / "runs"
    directory.mkdir(exist_ok=True)
    with (directory / "launcher.lock").open("a+b") as lock:
        lock.seek(0);lock.write(b"0");lock.flush();lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            address = directory / "launcher.url"
            if address.exists():
                webbrowser.open(address.read_text().strip())
            print("本项目已经由启动器运行。")
            return 0
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0));port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        (directory / "launcher.url").write_text(url)
        process = subprocess.Popen([python, "-m", "streamlit", "run", str(root / "streamlit_app.py"),
            "--server.address", "127.0.0.1", "--server.port", str(port), "--server.headless", "true"], cwd=root)
        def open_when_ready():
            for _ in range(100):
                if process.poll() is not None:
                    return
                try:
                    with urllib.request.urlopen(url + "/_stcore/health", timeout=1):
                        webbrowser.open(url)
                        return
                except OSError:
                    time.sleep(.2)
        threading.Thread(target=open_when_ready, daemon=True).start()
        try:
            return process.wait()
        except KeyboardInterrupt:
            process.terminate();process.wait()
            return 0


if __name__ == "__main__":
    raise SystemExit(main())

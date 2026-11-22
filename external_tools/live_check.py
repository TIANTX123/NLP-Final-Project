"""真实联网冒烟：search 与 download → write_file 链路。

运行（仓库根目录）：
    source ~/.bashrc && conda run -n NLPmultiAgents python -m external_tools.live_check

下载目标固定为稳定文档页，不取搜索首选结果——搜索源返回的 URL 随时间漂移
（如死链 404），直接沿用会让冒烟结果不确定。

密钥经环境变量 DEEPSEEK_API_KEY / SERPAPI_API_KEY 注入，本脚本只检查其是否
存在（输出 present/absent），绝不打印、记录或以任何形式输出明文。
"""

import os
import sys
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from contracts import ArtifactRef, ToolRequest
from external_tools.service import RealExternalTools

DOWNLOAD_URL = "https://docs.python.org/3/whatsnew/3.10.html"


class SmokeWorkspace:
    """冒烟用假沙箱：write_file 只在内存记账，不写真实磁盘。"""

    def __init__(self):
        self.files = {}

    def read_artifact(self, artifact_id):
        return self.files[artifact_id]

    def write_file(self, relative_path, content):
        ref = ArtifactRef(uuid4().hex, "smoke", relative_path, "text/plain")
        self.files[ref.artifact_id] = content
        print(f"  write_file: {relative_path}（{len(content)} 字节）")
        return ref

    def run_command(self, argv, timeout_seconds):
        raise AssertionError("冒烟流程不应执行 git 命令")


def main():
    print(f"DEEPSEEK_API_KEY: {'present' if os.environ.get('DEEPSEEK_API_KEY') else 'absent'}")
    print(f"SERPAPI_API_KEY: {'present' if os.environ.get('SERPAPI_API_KEY') else 'absent'}")
    tools = RealExternalTools()
    workspace = SmokeWorkspace()

    search = tools.execute(
        ToolRequest("smoke", "s1", uuid4().hex, "researcher", "search",
                    {"query": "Python 3.10 release notes"}),
        workspace,
    )
    print(f"search: status={search.status} provider={search.data.get('provider')}")
    if search.status != "succeeded":
        print(f"search error: {search.error}")
        return 1
    print(f"  primary={search.data['primary']}")

    download = tools.execute(
        ToolRequest("smoke", "s2", uuid4().hex, "researcher", "download",
                    {"source": DOWNLOAD_URL, "filename": "smoke.md"}),
        workspace,
    )
    print(f"download: status={download.status} via={download.data.get('via')}")
    if download.status != "succeeded":
        print(f"download error: {download.error}")
        return 1
    print("冒烟通过：search 与 download → write_file 链路可用（下载目标固定，不随搜索结果漂移）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

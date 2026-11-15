"""external_tools 自检：离线验证工具目录、分发、搜索回退、下载落盘与 git 序列。

运行（仓库根目录）：
    conda run -n NLPmultiAgents python -m external_tools.test_service
也兼容 pytest 收集。全部用例离线：搜索来源与下载通道均用注入的假实现，
不发网络请求，不读取明文密钥。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from contracts import ArtifactRef, ToolRequest
from external_tools.service import RealExternalTools
from local_tools.workspace import CommandResult


class FakeWorkspace:
    """记录调用的最小假沙箱：不触碰真实文件系统与进程。"""

    def __init__(self, command_results=()):
        self.written = []    # (relative_path, content)
        self.commands = []   # argv 序列
        self.read_calls = [] # read_artifact 的 artifact_id 序列
        self.artifacts = {}  # artifact_id -> bytes
        self._results = list(command_results)

    def read_artifact(self, artifact_id):
        self.read_calls.append(artifact_id)
        if artifact_id not in self.artifacts:
            raise KeyError(artifact_id)
        return self.artifacts[artifact_id]

    def write_file(self, relative_path, content):
        self.written.append((relative_path, content))
        ref = ArtifactRef(f"artifact-{len(self.written)}", "agent", relative_path, "text/plain")
        self.artifacts[ref.artifact_id] = content
        return ref

    def run_command(self, argv, timeout_seconds):
        self.commands.append(argv)
        if self._results:
            return self._results.pop(0)
        return CommandResult(0, "", "", False)


def make_request(tool_name, **arguments):
    return ToolRequest("task-1", "sub-1", "action-1", "researcher", tool_name, arguments)


def test_tool_catalog():
    tools = RealExternalTools()
    specs = {spec.name: spec for spec in tools.list_tools()}
    assert set(specs) == {"search", "download", "git_commit", "git_push"}
    assert specs["git_push"].requires_approval is True
    for name, spec in specs.items():
        if name != "git_push":
            assert not spec.requires_approval
    for spec in specs.values():
        schema = spec.input_schema
        assert set(schema["required"]) <= set(schema["properties"])
        assert all(field["type"] == "string" for field in schema["properties"].values())


def test_result_ids_always_echoed():
    tools = RealExternalTools(search_providers=())
    result = tools.execute(make_request("nope"), FakeWorkspace())
    assert (result.task_id, result.action_id) == ("task-1", "action-1")
    assert result.status == "failed" and "未知外部工具" in result.error


def test_search_fallback_order():
    calls = []

    def broken(query, count):
        calls.append("deepseek")
        raise OSError("网络不可用")

    def working(query, count):
        calls.append("ddgs")
        return [
            {"title": "一", "url": "https://a/1", "snippet": "s1"},
            {"title": "二", "url": "https://a/2", "snippet": "s2"},
        ]

    tools = RealExternalTools(search_providers=(("deepseek", broken), ("ddgs", working)))
    result = tools.execute(make_request("search", query="Python"), FakeWorkspace())
    assert calls == ["deepseek", "ddgs"]
    assert result.status == "succeeded"
    assert result.data["provider"] == "ddgs"
    assert result.data["primary"] == "https://a/1"
    assert result.data["backup"] == "https://a/2"
    assert result.data["attempts"] == [{"provider": "deepseek", "error": "网络不可用"}]


def test_search_all_fail():
    def empty(query, count):
        return []

    def broken(query, count):
        raise ValueError("解析失败")

    tools = RealExternalTools(search_providers=(("a", empty), ("b", broken)))
    result = tools.execute(make_request("search", query="q"), FakeWorkspace())
    assert result.status == "failed"
    assert "a: 无结果" in result.error and "b: 解析失败" in result.error


def test_search_blank_query():
    tools = RealExternalTools(search_providers=())
    result = tools.execute(make_request("search", query="   "), FakeWorkspace())
    assert result.status == "failed" and "搜索词" in result.error


def test_download_via_fetch():
    tools = RealExternalTools(fetcher=lambda url: ("标题", "# 内容\n"))
    workspace = FakeWorkspace()
    result = tools.execute(make_request("download", source="https://example.com/guide/page"), workspace)
    assert result.status == "succeeded" and result.data["via"] == "deepseek_fetch"
    assert result.data["source"] == "https://example.com/guide/page"
    assert result.data["bytes"] == len("# 内容\n".encode("utf-8"))
    assert len(workspace.written) == 1
    name, content = workspace.written[0]
    assert name == "page.md" and content.decode("utf-8") == "# 内容\n"
    assert result.artifacts[0].artifact_id in workspace.artifacts


def test_download_falls_back_to_direct_get():
    def broken_fetch(url):
        raise OSError("fetch 不可用")

    tools = RealExternalTools(fetcher=broken_fetch, http_get=lambda url: b"raw bytes")
    workspace = FakeWorkspace()
    result = tools.execute(make_request("download", source="https://example.com/data.bin"), workspace)
    assert result.status == "succeeded" and result.data["via"] == "direct_get"
    name, content = workspace.written[0]
    assert name == "data.txt" and content == b"raw bytes"
    assert result.data["attempts"][0]["via"] == "deepseek_fetch"


def test_download_backup_url():
    def broken_fetch(url):
        raise OSError("fetch 不可用")

    def flaky_get(url):
        if "slow" in url:
            raise OSError("直连超时")
        return b"ok"

    tools = RealExternalTools(fetcher=broken_fetch, http_get=flaky_get)
    result = tools.execute(
        make_request("download", source="https://h/slow", backup_url="https://h/fast"), FakeWorkspace(),
    )
    assert result.status == "succeeded" and result.data["source"] == "https://h/fast"


def test_download_respects_filename():
    tools = RealExternalTools(fetcher=lambda url: ("t", "正文"), http_get=lambda url: b"x")
    result = tools.execute(
        make_request("download", source="https://example.com/a", filename="my report.md"), FakeWorkspace(),
    )
    assert result.status == "succeeded" and result.artifacts[0].name == "my_report.md"
    result = tools.execute(
        make_request("download", source="https://example.com/a", filename="notes.md"), FakeWorkspace(),
    )
    assert result.artifacts[0].name == "notes.md"


def test_git_commit_sequence():
    workspace = FakeWorkspace(command_results=(
        CommandResult(0, "", "", False),
        CommandResult(0, "", "", False),
        CommandResult(0, "abc123def456\n", "", False),
    ))
    workspace.artifacts["artifact-9"] = b"data"
    result = RealExternalTools().execute(
        make_request("git_commit", artifact_id="artifact-9", message="Add report"), workspace,
    )
    assert result.status == "succeeded" and result.data["commit_id"] == "abc123def456"
    assert workspace.read_calls == ["artifact-9"]
    assert workspace.commands == [
        ("git", "add", "-A"),
        ("git", "commit", "-m", "Add report"),
        ("git", "rev-parse", "HEAD"),
    ]


def test_git_commit_with_path():
    workspace = FakeWorkspace(command_results=(CommandResult(0, "", "", False),) * 3)
    workspace.artifacts["a"] = b"x"
    result = RealExternalTools().execute(
        make_request("git_commit", artifact_id="a", message="m", path="docs/a.md"), workspace,
    )
    assert result.status == "succeeded"
    assert workspace.commands[0] == ("git", "add", "--", "docs/a.md")


def test_git_commit_failure_and_timeout():
    workspace = FakeWorkspace(command_results=(
        CommandResult(0, "", "", False),
        CommandResult(1, "", "nothing to commit", False),
    ))
    workspace.artifacts["a"] = b"x"
    result = RealExternalTools().execute(
        make_request("git_commit", artifact_id="a", message="m"), workspace,
    )
    assert result.status == "failed" and result.error == "nothing to commit"

    workspace = FakeWorkspace(command_results=(CommandResult(None, "", "", True),))
    workspace.artifacts["a"] = b"x"
    result = RealExternalTools().execute(
        make_request("git_commit", artifact_id="a", message="m"), workspace,
    )
    assert result.status == "failed" and "超时" in result.error


def test_git_commit_unreadable_artifact():
    result = RealExternalTools().execute(
        make_request("git_commit", artifact_id="missing", message="m"), FakeWorkspace(),
    )
    assert result.status == "failed" and "产物不可读" in result.error


def test_git_push():
    workspace = FakeWorkspace(command_results=(CommandResult(0, "To github.com\n", "", False),))
    result = RealExternalTools().execute(
        make_request("git_push", target="origin/main", commit_id="abc123"), workspace,
    )
    assert result.status == "succeeded"
    assert result.data["remote"] == "origin/main"
    assert result.data["commit_id"] == "abc123"
    assert result.data["confirmed"] is True
    assert workspace.commands == [("git", "push", "origin/main", "abc123")]

    workspace = FakeWorkspace(command_results=(CommandResult(1, "", "rejected", False),))
    result = RealExternalTools().execute(
        make_request("git_push", target="origin/main", commit_id="abc123"), workspace,
    )
    assert result.status == "failed" and result.error == "rejected"


def main():
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"external_tools 自检全部通过：{len(tests)} 项")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

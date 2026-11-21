"""external_tools 自检：离线验证工具目录、分发、搜索回退与下载落盘。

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


class FakeWorkspace:
    """记录调用的最小假沙箱：不触碰真实文件系统与进程。"""

    def __init__(self):
        self.written = []    # (relative_path, content)
        self.artifacts = {}  # artifact_id -> bytes

    def read_artifact(self, artifact_id):
        if artifact_id not in self.artifacts:
            raise KeyError(artifact_id)
        return self.artifacts[artifact_id]

    def write_file(self, relative_path, content):
        self.written.append((relative_path, content))
        ref = ArtifactRef(f"artifact-{len(self.written)}", "agent", relative_path, "text/plain")
        self.artifacts[ref.artifact_id] = content
        return ref

    def run_command(self, argv, timeout_seconds):
        # D 不再实现 Git 工具，正常流程不应出现任何命令调用。
        raise AssertionError(f"外部工具不应调用 run_command：{argv}")


def make_request(tool_name, **arguments):
    return ToolRequest("task-1", "sub-1", "action-1", "researcher", tool_name, arguments)


def test_tool_catalog():
    tools = RealExternalTools()
    specs = {spec.name: spec for spec in tools.list_tools()}
    assert set(specs) == {"search", "download"}
    for spec in specs.values():
        assert not spec.requires_approval
        schema = spec.input_schema
        assert set(schema["required"]) <= set(schema["properties"])
        assert all(field["type"] == "string" for field in schema["properties"].values())


def test_git_tools_not_declared():
    # Git 全部以 C 为准：D 不声明、不实现任何 git_* 工具，请求直接被拒。
    tools = RealExternalTools()
    for name, arguments in (
        ("git_commit", {"artifact_id": "a", "message": "m"}),
        ("git_push", {"target": "origin", "commit_id": "abc"}),
    ):
        result = tools.execute(make_request(name, **arguments), FakeWorkspace())
        assert result.status == "failed" and "未知外部工具" in result.error
        assert (result.task_id, result.action_id) == ("task-1", "action-1")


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


def main():
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"external_tools 自检全部通过：{len(tests)} 项")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

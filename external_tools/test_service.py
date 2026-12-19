"""external_tools 自检：离线验证工具目录、分发、搜索回退与下载落盘。

运行（仓库根目录）：
    conda run -n NLPmultiAgents python -m external_tools.test_service
也兼容 pytest 收集。全部用例离线：搜索来源与下载通道均用注入的假实现，
不发网络请求，不读取明文密钥。
"""

import json
import os
import socket
import sys
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from contracts import ArtifactRef, ToolRequest
from external_tools.service import (
    RealExternalTools, _SafeRedirectHandler, _fetch_deepseek, _search_serpapi, _validate_url,
)
import external_tools.service as service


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


# 下载测试用：把所有主机名解析为固定公网 IP，保证离线可跑、不发真实 DNS。
_PUBLIC_DNS = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]


def public_dns():
    return mock.patch.object(service.socket, "getaddrinfo", return_value=_PUBLIC_DNS)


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


def test_search_chain_order_deepseek_first():
    calls = []

    def make(name, rows=None):
        def provider(query, count):
            calls.append(name)
            if rows is None:
                raise OSError(f"{name} 不可用")
            return rows
        return provider

    chain = (
        ("deepseek", make("deepseek")),
        ("serpapi", make("serpapi")),
        ("ddgs", make("ddgs")),
        ("wikipedia", make("wikipedia", [{"title": "w", "url": "https://w/1", "snippet": "sw"}])),
    )
    result = RealExternalTools(search_providers=chain).execute(
        make_request("search", query="q"), FakeWorkspace(),
    )
    assert calls == ["deepseek", "serpapi", "ddgs", "wikipedia"]
    assert result.status == "succeeded" and result.data["provider"] == "wikipedia"
    assert result.data["attempts"] == [
        {"provider": name, "error": f"{name} 不可用"} for name in ("deepseek", "serpapi", "ddgs")
    ]


def test_search_serpapi_success_short_circuits():
    def later(query, count):
        raise AssertionError("不应回退到后续来源")

    rows = [
        {"title": "t", "url": "https://s/1", "snippet": "x"},
        {"title": "u", "url": "https://s/2", "snippet": "y"},
    ]
    result = RealExternalTools(search_providers=(("serpapi", lambda q, c: rows), ("deepseek", later))).execute(
        make_request("search", query="q"), FakeWorkspace(),
    )
    assert result.status == "succeeded" and result.data["provider"] == "serpapi"
    assert result.data["primary"] == "https://s/1" and result.data["backup"] == "https://s/2"


def test_search_serpapi_requires_key():
    saved = os.environ.pop("SERPAPI_API_KEY", None)
    try:
        try:
            _search_serpapi("q", 5)
        except RuntimeError as error:
            assert "SERPAPI_API_KEY" in str(error)
        else:
            raise AssertionError("缺少 SERPAPI_API_KEY 应直接报错")
    finally:
        if saved is not None:
            os.environ["SERPAPI_API_KEY"] = saved


def test_search_serpapi_parses_results():
    payload = json.dumps({"organic_results": [
        {"title": "一", "link": "https://a/1", "snippet": "s1"},
        {"title": "二", "link": "https://a/2", "snippet": "s2"},
        {"title": "无链接", "link": ""},
    ]}).encode("utf-8")
    response = mock.MagicMock()
    response.__enter__.return_value = response
    response.read.return_value = payload
    with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "test-fake-key"}), \
            mock.patch.object(service.urllib.request, "urlopen", return_value=response):
        rows = _search_serpapi("q", 5)
    assert rows == [
        {"title": "一", "url": "https://a/1", "snippet": "s1"},
        {"title": "二", "url": "https://a/2", "snippet": "s2"},
    ]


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
    with public_dns():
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
    with public_dns():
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
    with public_dns():
        result = tools.execute(
            make_request("download", source="https://h/slow", backup_url="https://h/fast"), FakeWorkspace(),
        )
    assert result.status == "succeeded" and result.data["source"] == "https://h/fast"


def test_download_respects_filename():
    tools = RealExternalTools(fetcher=lambda url: ("t", "正文"), http_get=lambda url: b"x")
    with public_dns():
        result = tools.execute(
            make_request("download", source="https://example.com/a", filename="my report.md"), FakeWorkspace(),
        )
    assert result.status == "succeeded" and result.artifacts[0].name == "my_report.md"
    with public_dns():
        result = tools.execute(
            make_request("download", source="https://example.com/a", filename="notes.md"), FakeWorkspace(),
        )
    assert result.artifacts[0].name == "notes.md"


def test_validate_url_rejections():
    # 字面 IP 与 localhost 不需要 DNS，可离线验证拒绝行为。
    for url in (
        "file:///etc/passwd",
        "ftp://example.com/x",
        "http:///no-host",
        "http://127.0.0.1/x",
        "http://0.0.0.0/x",
        "http://10.0.0.1/x",
        "http://172.16.0.1/x",
        "http://192.168.1.1/x",
        "http://169.254.1.1/x",
        "http://[::1]/x",
        "http://[fe80::1]/x",
        "https://localhost/x",
        "https://a.localhost/x",
    ):
        try:
            _validate_url(url)
        except ValueError:
            continue
        raise AssertionError(f"应拒绝下载地址：{url}")


def test_validate_url_resolution():
    fake_infos = [(socket.AF_INET, None, None, "", ("93.184.216.34", 0))]
    with mock.patch.object(service.socket, "getaddrinfo", return_value=fake_infos):
        _validate_url("https://example.com/page")  # 公网 IP：通过
    private_infos = [(socket.AF_INET, None, None, "", ("10.1.2.3", 0))]
    with mock.patch.object(service.socket, "getaddrinfo", return_value=private_infos):
        try:
            _validate_url("https://example.com/page")
        except ValueError:
            pass
        else:
            raise AssertionError("解析为私网地址的主机应被拒绝")
    with mock.patch.object(service.socket, "getaddrinfo", side_effect=socket.gaierror(8, "fail")):
        try:
            _validate_url("https://example.com/page")
        except ValueError:
            pass
        else:
            raise AssertionError("解析失败应 fail-closed")


def test_safe_redirect_handler():
    handler = _SafeRedirectHandler()
    request = urllib.request.Request("https://example.com/start")
    try:
        handler.redirect_request(request, None, 302, "Found", {}, "http://127.0.0.1/x")
    except ValueError:
        pass
    else:
        raise AssertionError("重定向到私网地址应被拒绝")
    fake_infos = [(socket.AF_INET, None, None, "", ("93.184.216.34", 0))]
    with mock.patch.object(service.socket, "getaddrinfo", return_value=fake_infos):
        moved = handler.redirect_request(request, None, 302, "Found", {}, "https://example.com/moved")
    assert moved is not None  # 合法公网重定向：放行


def test_fetch_deepseek_validates_url():
    try:
        _fetch_deepseek("file:///etc/passwd")
    except ValueError:
        pass
    else:
        raise AssertionError("Fetch 通道应拒绝 file:// 地址")


def test_download_rejects_unsafe_urls():
    calls = []

    def spy_fetch(url):
        calls.append(("fetch", url))
        return ("t", "x")

    def spy_get(url):
        calls.append(("get", url))
        return b"x"

    tools = RealExternalTools(fetcher=spy_fetch, http_get=spy_get)
    workspace = FakeWorkspace()
    result = tools.execute(
        make_request("download", source="file:///etc/passwd", backup_url="http://192.168.0.1/x"), workspace,
    )
    assert result.status == "failed" and calls == [] and workspace.written == []
    assert [row["via"] for row in result.data["attempts"]] == ["blocked", "blocked"]

    # 主来源解析为私网被拒时，回退仍按顺序尝试合法备选。
    def selective_dns(host, *args, **kwargs):
        if host == "bad.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.9.8.7", 0))]
        return _PUBLIC_DNS

    with mock.patch.object(service.socket, "getaddrinfo", side_effect=selective_dns):
        result = tools.execute(
            make_request("download", source="http://bad.example/x", backup_url="https://h/ok"), workspace,
        )
    assert result.status == "succeeded" and result.data["source"] == "https://h/ok"
    assert calls == [("fetch", "https://h/ok")]


def main():
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"external_tools 自检全部通过：{len(tests)} 项")
    return 0




if __name__ == "__main__":
    raise SystemExit(main())
